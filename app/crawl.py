"""Shared one-shot and in-process polling. No transaction spans a network call."""

import logging
import time
import uuid
from collections import defaultdict
from concurrent.futures import ThreadPoolExecutor
from urllib.parse import urlsplit

import httpx
from sqlalchemy import case, func, or_, select, update

from . import bandit_poller, dedup, dynamic_sources, net_guard
from .db import Session, Source, now
from .sources import BDJOBS_IT, LIVE, bdjobs_it, bdjobs_official, gov_fetch

log = logging.getLogger("jobwatch.crawl")
LEASE_SECONDS = 900
FAIL_RETIRE_THRESHOLD = 10
BROWSER_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)


def register_builtins(feeds, minutes=30):
    """Insert new feeds without resetting pauses, schedules or in-flight leases."""
    with Session.begin() as tx:
        existing = set(tx.scalars(select(Source.name).where(Source.name.in_(feeds))))
        new = []
        for name, (url, _) in feeds.items():
            if name in existing:
                continue
            govt = "Government" in name or name in (
                "BD Govt Job",
                "University of Dhaka",
                "BITAC · Teletalk",
            )
            new.append(
                {
                    "name": name,
                    "url": url,
                    "kind": "builtin",
                    "custom": False,
                    "sector": "govt" if govt else "private",
                    "interval_min": minutes,
                }
            )
        if new:
            if tx.get_bind().dialect.name == "postgresql":
                from sqlalchemy.dialects.postgresql import insert
            else:
                from sqlalchemy.dialects.sqlite import insert
            tx.execute(
                insert(Source)
                .values(new)
                .on_conflict_do_nothing(index_elements=["name"])
            )


def _claim(name, force):
    token = uuid.uuid4().hex
    ts = now()
    with Session.begin() as tx:
        # Atomic across CLI, app processes and restarts. Recheck the schedule
        # after locking, since the initial shortlist may have gone stale.
        src = tx.scalar(
            update(Source)
            .where(
                Source.name == name,
                Source.enabled.is_(True),
                or_(Source.lease_until.is_(None), Source.lease_until <= ts),
            )
            .values(lease_token=token, lease_until=ts + LEASE_SECONDS)
            .returning(Source)
        )
        if (
            src
            and not force
            and not bandit_poller.is_due(
                src.config, src.interval_min, src.checked, current_ts=ts
            )
        ):
            tx.rollback()
            return None
        return src


def _fetch(src, feeds):
    rows, meta, error = [], {}, None
    cfg = dict(src.config or {})
    try:
        if src.custom:
            payload = {
                "name": src.name,
                "kind": src.kind,
                "url": src.url or "",
                "sector": src.sector,
                "config": cfg,
            }
            with net_guard.new_safe_client(
                timeout=15.0, user_agent="JobWatchBD/0.4"
            ) as client:
                fetched, warnings = dynamic_sources.fetch_custom_source(client, payload)
            rows.extend(fetched)
            meta = cfg.pop("_fetch_meta", {}) or {}
            if warnings and (
                not rows or any(w.startswith("Skipped ") for w in warnings)
            ):
                error = "Incomplete source scan"
        else:
            url, fetch = feeds[src.name]
            with httpx.Client(
                headers={
                    "User-Agent": BROWSER_UA,
                    "Accept": "application/json, text/html;q=0.9,*/*;q=0.8",
                },
                timeout=20,
                follow_redirects=True,
            ) as client:
                if fetch in (bdjobs_official, bdjobs_it, gov_fetch):
                    cursor = dict(cfg.get("_cursor") or {})
                    options = {"pages": 6} if fetch is bdjobs_official else {}
                    rows.extend(fetch(client, url, cursor=cursor, **options))
                    cfg["_cursor"] = cursor
                else:
                    rows.extend(fetch(client, url))
    except Exception as exc:  # noqa: BLE001 - preserve partial pages and retry the same cursor
        error = type(exc).__name__
        if isinstance(exc, httpx.HTTPStatusError):
            error = f"HTTP {exc.response.status_code}"
            retry_after = exc.response.headers.get("Retry-After", "")
            if retry_after.isdigit():
                meta["retry_after"] = min(int(retry_after[:9]), 86400)
    return rows, cfg, meta, error


def _finish(src, rows, cfg, meta, error):
    with Session.begin() as tx:
        # Fence stale workers. An admin edit or another worker reclaiming the
        # lease must invalidate even an otherwise successful response.
        current = tx.scalar(
            update(Source)
            .where(
                Source.name == src.name,
                Source.lease_token == src.lease_token,
                Source.enabled.is_(True),
                Source.lease_until > now(),
            )
            .values(lease_token=None, lease_until=None)
            .returning(Source)
        )
        if current is None:
            return None
        fresh, merged = dedup.upsert_batch(tx, rows)
        ts = now()
        current.checked = ts
        current.error = error
        unchanged = bool(meta.get("not_modified"))
        if not unchanged and (rows or not error):
            current.count = len({r["id"] for r in rows})
        if not error:
            current.success = ts
        fast = bandit_poller.is_fast_source(src.kind, cfg)
        cfg = bandit_poller.record_outcome(
            src.config if error else cfg,
            new_jobs=len(fresh),
            base_interval_min=src.interval_min,
            current_ts=ts,
            etag=None if error else meta.get("etag"),
            last_modified=None if error else meta.get("last_modified"),
            not_modified=unchanged,
            failed=bool(error),
            fast=fast,
        )
        b = cfg["_bandit"]
        if error:
            # Never cache a partial fetch as HTTP 304. After repeated failures,
            # quarantine temporarily, keeping manual pauses completely separate.
            b["etag"] = b["last_modified"] = None
            delay = max(
                60 * 2 ** min(6, b["_fail_streak"] - 1), meta.get("retry_after", 0)
            )
            if b["_fail_streak"] >= FAIL_RETIRE_THRESHOLD:
                current.enabled = False
                current.resume_at = ts + max(6 * 3600, delay)
            b["next_due"] = current.resume_at or ts + delay
        elif not src.custom:
            minutes = src.interval_min
            if src.name == "BDJobs.com Official":
                minutes = min(3, minutes)
            elif src.name in (
                "UNJobs Bangladesh",
                "BITAC · Teletalk",
                "BD Govt Job",
                "BDJobs · Textile & RMG",
                BDJOBS_IT,
            ):
                minutes = min(5, minutes)
            b["next_due"] = ts + 60 * minutes
        b["interval_min"] = (b["next_due"] - ts + 59) // 60
        current.config = cfg
        return {
            "name": src.name,
            "new_ids": fresh,
            "merged": merged,
            "error": error,
            "unchanged": unchanged,
            "retired": not current.enabled,
            "custom": src.custom,
        }


def _poll(name, feeds, force):
    src = _claim(name, force)
    if src is None:
        return None
    result = _fetch(src, feeds)
    try:
        return _finish(src, *result)
    except Exception as exc:  # noqa: BLE001 - isolate a board transaction and schedule a retry
        # Failed writes roll back both jobs and cursor. Persist a retry separately.
        log.warning("Crawl write failed for %s (%s)", name, type(exc).__name__)
        return _finish(src, [], {}, {}, "Write: " + type(exc).__name__)


def _eligible_boards(feeds, custom, names, ts, force, limit, careers=False):
    """Filter and prioritize in SQL before transferring source configs and cursors."""
    eligible = (~Source.custom) & Source.name.in_(feeds)
    if custom:
        eligible = eligible | Source.custom
    query = select(Source).where(
        eligible,
        Source.enabled.is_(True),
        or_(Source.lease_until.is_(None), Source.lease_until <= ts),
    )
    if names is not None:
        query = query.where(Source.name.in_(names))
    elif careers:
        query = query.where(Source.kind == "career")
    else:
        # A separate bounded pass keeps thousands of employer pages from delaying BD feeds.
        query = query.where(Source.kind != "career")
    if not force:
        minutes = case(
            (Source.interval_min == 0, 60),
            (Source.interval_min < 3, 3),
            else_=Source.interval_min,
        )
        scheduled = Source.config["_bandit"]["next_due"].as_integer()
        fallback = case((Source.checked > 0, Source.checked + minutes * 60), else_=0)
        query = query.where(func.coalesce(scheduled, fallback) <= ts).order_by(
            func.coalesce(scheduled, Source.checked, 0)
        )
    # A caller-supplied group predicate still runs before applying the cap.
    if limit is not None and not callable(custom):
        query = query.limit(max(0, limit))
    return query.order_by(Source.name)


def run(
    *,
    feeds=None,
    custom=None,
    names=None,
    limit=None,
    workers=6,
    stop=None,
    force=False,
    careers=False,
):
    """Poll oldest due boards first. Each host is serial, independent hosts run concurrently."""
    feeds = feeds or {}
    if feeds:
        from .worker import MINUTES

        register_builtins(feeds, MINUTES)
    ts = now()
    with Session.begin() as tx:
        tx.execute(
            update(Source)
            .where(Source.resume_at <= ts)
            .values(enabled=True, resume_at=None)
        )
        boards = list(tx.scalars(_eligible_boards(feeds, custom, names, ts, force, limit, careers)))
    if callable(custom):
        boards = [s for s in boards if not s.custom or custom(s)]
    due = boards[:limit]
    by_host = defaultdict(list)
    for s in due:
        url = s.url if s.custom else feeds[s.name][0]
        by_host[urlsplit(url or "").hostname or s.name].append(s)

    def poll_host(sources):
        results = []
        for idx, s in enumerate(sources):
            if stop and stop.is_set():
                break
            if idx and (s.url or "").startswith(LIVE):
                time.sleep(1)
            try:
                result = _poll(s.name, feeds, force)
            except Exception as exc:  # noqa: BLE001 - do not stop other boards on a claim failure
                log.warning("Crawl failed for %s (%s)", s.name, type(exc).__name__)
                result = {
                    "name": s.name,
                    "new_ids": [],
                    "merged": 0,
                    "error": type(exc).__name__,
                    "unchanged": False,
                    "retired": False,
                    "custom": s.custom,
                }
            if result:
                results.append(result)
                if result["error"] in ("HTTP 403", "HTTP 429"):
                    break
        return results

    with ThreadPoolExecutor(max_workers=max(1, min(workers, 8))) as pool:
        return [r for group in pool.map(poll_host, by_host.values()) for r in group]


def new_ids(results):
    return [jid for r in results for jid in r["new_ids"]]
