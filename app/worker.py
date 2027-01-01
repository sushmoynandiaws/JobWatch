import inspect as _inspect
import logging
import os
import threading
from datetime import date, datetime, time, timedelta

import httpx
from sqlalchemy import delete, or_, select, text

from . import enrichment
from .db import (
    AgentRun,
    Analysis,
    CaptureEvent,
    Job,
    JobVector,
    Notice,
    Reminder,
    Saved,
    SearchCache,
    Session,
    SocialSubmission,
    Source,
    Token,
    User,
    has_pgvector,
    now,
)
from .matching import assess, reasons, should_notify
from .messaging import deliver, notify, telegram_updates
from .sources import (
    DH,
    FEEDS,
    LIVE,
    bdjobs_official,
    bdjobs_textile_rmg,
    normalize,
    today,
)

log = logging.getLogger("jobwatch")
MINUTES = max(15, int(os.getenv("SYNC_MINUTES", "30")))
ULTRA_FAST_NAMES = ("BDJobs.com Official",)
FAST_BUILTIN_NAMES = (
    "BDJobs.com Official",
    "BDJobs · Textile & RMG",
    "BD Govt Job",
    "BITAC · Teletalk",
    "UNJobs Bangladesh",
)
_BROWSER_UA = (
    "Mozilla/5.0 (Windows NT 10.0; Win64; x64) "
    "AppleWebKit/537.36 (KHTML, like Gecko) Chrome/131.0.0.0 Safari/537.36"
)
sync_lock = threading.Lock()
custom_sync_lock = threading.Lock()
run_now = threading.Event()
read_documents = threading.Event()
matching_lock = threading.Lock()
_catalog_bootstrapped = False
_catalog_lock = threading.Lock()
_last_prune_ts = 0
_last_vec_catchup_ts = 0
_vec_catchup_backoff = 60


def prune_stale_data(retention_days: int = 30) -> dict:
    """Prune expired/dead vectors, old unreferenced jobs, and expired transient rows."""
    days = max(7, int(retention_days or 30))
    cur_date = date.fromisoformat(today())
    vec_cutoff = (cur_date - timedelta(days=2)).isoformat()
    job_cutoff = (cur_date - timedelta(days=days)).isoformat()
    cur_ts = now()
    log_cutoff = cur_ts - days * 86400

    pruned_vectors = 0
    pruned_jobs = 0
    pruned_tokens = 0
    pruned_cache = 0
    pruned_captures = 0
    pruned_runs = 0

    with Session.begin() as db:
        # 1. Remove vectors for dead or >2-day expired jobs (never queried by search)
        stale_vec_ids = list(
            db.scalars(
                select(JobVector.job_id)
                .join(Job, Job.id == JobVector.job_id)
                .where(or_(Job.deadline < vec_cutoff, Job.liveness == "dead"))
            )
        )
        for i in range(0, len(stale_vec_ids), 500):
            chunk = stale_vec_ids[i : i + 500]
            res = db.execute(delete(JobVector).where(JobVector.job_id.in_(chunk)))
            pruned_vectors += int(res.rowcount or 0)

        # 2. On pgvector, drop duplicate JSON float copies once binary embedding exists
        if has_pgvector():
            db.execute(
                text(
                    "UPDATE job_vectors SET vec_json = '[]'::json "
                    "WHERE embedding IS NOT NULL "
                    "AND json_typeof(vec_json) = 'array' "
                    "AND json_array_length(vec_json) > 0"
                )
            )

    # 3. Prune 30+ day expired or dead jobs that have ZERO user references
    with Session() as rdb:
        protected = set(rdb.scalars(select(Saved.job_id)))
        protected.update(rdb.scalars(select(Reminder.job_id)))
        protected.update(
            jid for jid in rdb.scalars(select(Notice.job_id)) if jid is not None
        )
        protected.update(rdb.scalars(select(SocialSubmission.job_id)))
        candidate_ids = list(
            rdb.scalars(
                select(Job.id).where(
                    or_(Job.deadline < job_cutoff, Job.liveness == "dead")
                )
            )
        )
    prune_ids = [jid for jid in candidate_ids if jid not in protected]
    for i in range(0, len(prune_ids), 500):
        chunk = prune_ids[i : i + 500]
        with Session.begin() as db:
            db.execute(delete(JobVector).where(JobVector.job_id.in_(chunk)))
            db.execute(delete(Analysis).where(Analysis.job_id.in_(chunk)))
            res = db.execute(delete(Job).where(Job.id.in_(chunk)))
            pruned_jobs += int(res.rowcount or 0)

    # 4. Transient table hygiene
    with Session.begin() as db:
        pruned_tokens = int(
            db.execute(delete(Token).where(Token.expires <= cur_ts)).rowcount or 0
        )
        pruned_cache = int(
            db.execute(
                delete(SearchCache).where(SearchCache.expires_at <= cur_ts)
            ).rowcount
            or 0
        )
        pruned_captures = int(
            db.execute(
                delete(CaptureEvent).where(CaptureEvent.created < log_cutoff)
            ).rowcount
            or 0
        )
        pruned_runs = int(
            db.execute(delete(AgentRun).where(AgentRun.started < log_cutoff)).rowcount
            or 0
        )

    return {
        "jobs": pruned_jobs,
        "vectors": pruned_vectors,
        "tokens": pruned_tokens,
        "search_cache": pruned_cache,
        "capture_events": pruned_captures,
        "agent_runs": pruned_runs,
    }


def _maybe_prune_stale() -> None:
    global _last_prune_ts
    cur_ts = now()
    if cur_ts - _last_prune_ts < 6 * 3600:
        return
    _last_prune_ts = cur_ts
    try:
        stats = prune_stale_data()
        if stats["jobs"] or stats["vectors"]:
            log.info(
                "Pruned stale data: jobs=%d vectors=%d cache=%d",
                stats["jobs"],
                stats["vectors"],
                stats["search_cache"],
            )
    except Exception as exc:  # noqa: BLE001 - never crash sync loop on cleanup error
        log.warning("Stale data pruning failed: %s", type(exc).__name__)


def _maybe_kick_vector_backfill() -> None:
    """Trigger bounded non-blocking pgvector catchup when un-embedded open jobs exist."""
    global _last_vec_catchup_ts
    from . import vector_rag

    if not vector_rag.embeddings_url() or vector_rag.backfill_lock.locked():
        return
    cur_ts = now()
    if cur_ts - _last_vec_catchup_ts < _vec_catchup_backoff:
        return
    _last_vec_catchup_ts = cur_ts

    def _run():
        global _vec_catchup_backoff
        try:
            res = vector_rag.backfill_open_jobs(batch_size=25, max_jobs=200)
            _vec_catchup_backoff = 60 if int(res.get("remaining") or 0) > 0 else 600
        except Exception as exc:  # noqa: BLE001 - isolate background catchup
            _vec_catchup_backoff = 600
            log.warning("Background vector catchup failed: %s", type(exc).__name__)

    threading.Thread(target=_run, daemon=True).start()


def bootstrap_live_engine() -> None:
    """Run one-time non-fatal facet backfill and declarative board catalog sync."""
    global _catalog_bootstrapped
    with _catalog_lock:
        if _catalog_bootstrapped:
            return
        _catalog_bootstrapped = True
    from . import dynamic_sources, facets

    try:
        facets.backfill_facets()
    except Exception as exc:  # noqa: BLE001 - non-fatal startup backfill
        log.warning("Facet backfill failed: %s", type(exc).__name__)
    sync_catalog = getattr(dynamic_sources, "sync_board_catalog", None)
    if callable(sync_catalog):
        try:
            with Session.begin() as db:
                sync_catalog(db)
        except Exception as exc:  # noqa: BLE001 - non-fatal catalog sync
            log.warning("Board catalog sync failed: %s", type(exc).__name__)


def open_jobs(db, user_id=None):
    scope_cond = (
        Job.scope == "public"
        if user_id is None
        else or_(Job.scope == "public", Job.owner_id == user_id)
    )
    return list(
        db.scalars(
            select(Job)
            .where(
                scope_cond,
                Job.liveness != "dead",
                Job.deadline >= today(),
                or_(Job.closes.is_(None), Job.closes > now()),
            )
            .order_by(Job.first_seen.desc(), Job.id)
        )
    )


def before_day(job, days, hour=9, minute=0):
    d = datetime.fromisoformat(job.deadline).date() - timedelta(days=days)
    return int(datetime.combine(d, time(hour, minute), DH).timestamp())


def job_text(j):
    return f"{j.title} · {j.org}\nDeadline {j.deadline} (Dhaka)\n{j.url}"


def alert_matches(db, user, jobs, initial=False):
    if not user.active or not user.profile or not user.profile.get("alerts"):
        return
    previous = set(
        db.scalars(
            select(Notice.job_id).where(
                Notice.user_id == user.id, Notice.kind == "match"
            )
        )
    )
    found = []
    for j in jobs:
        if j.id in previous:
            continue
        result = assess(j, user.profile)
        if should_notify(result, user.profile):
            prefix = "Check requirements · " if result["review"] else ""
            found.append((j, prefix))
    for job, prefix in found:
        notify(
            db,
            user,
            f"match:{job.id}",
            "match",
            prefix + job.title,
            prefix + job_text(job),
            job,
            external=len(found) == 1 and not initial,
        )
    if len(found) > 1 and not initial:
        notify(
            db,
            user,
            f"batch:{found[0][0].id}",
            "digest",
            f"{len(found)} new matches",
            "\n\n".join(prefix + job_text(j) for j, prefix in found[:5])
            + "\nFull list in your inbox.",
        )


def deadline_changed(db, job, old):
    watchers = set(db.scalars(select(Saved.user_id).where(Saved.job_id == job.id)))
    for rem in db.scalars(
        select(Reminder).where(Reminder.job_id == job.id, Reminder.status == "pending")
    ):
        watchers.add(rem.user_id)
        if rem.origin == "exam":
            continue
        if rem.days_before is not None:
            if rem.nudge_stage == "0d":
                new_due = before_day(job, 0, hour=8, minute=30)
            else:
                new_due = before_day(job, rem.days_before)
            duplicate = db.scalar(
                select(Reminder.id).where(
                    Reminder.user_id == rem.user_id,
                    Reminder.job_id == job.id,
                    Reminder.due == new_due,
                    Reminder.id != rem.id,
                )
            )
            if duplicate or new_due <= now() or (job.closes and new_due >= job.closes):
                rem.status = "cancelled"
            else:
                rem.due = new_due
        elif datetime.fromtimestamp(rem.due, DH).date().isoformat() > job.deadline or (
            job.closes and rem.due >= job.closes
        ):
            rem.status = "cancelled"
    if getattr(job, "scope", "public") == "personal":
        users = [db.get(User, job.owner_id)] if job.owner_id else []
    else:
        users = list(db.scalars(select(User).where(User.active.is_(True))))
    for u in users:
        if not u or not u.active:
            continue
        if u.id in watchers or (u.profile.get("alerts") and reasons(job, u.profile)):
            notify(
                db,
                u,
                f"revision:{job.id}:{old}:{job.deadline}:{job.closes}",
                "update",
                "Deadline changed",
                job_text(job),
                job,
            )


def save_rows(db, rows):
    from . import facets, live_bus, scam_guard

    fresh = []
    for row in rows:
        data = dict(row)
        if "trust_tier" not in data:
            data["trust_tier"] = scam_guard.trust_tier_for(
                data.get("url", ""),
                source=data.get("source", ""),
                origin_kind=data.get("origin_kind", "feed"),
            )
        extracted_facets = facets.extract_facets(
            data.get("title") or "",
            info=data.get("info") or "",
            location=data.get("location") or "",
            raw_text=data.get("raw_excerpt") or "",
        )
        j = db.get(Job, data["id"])
        if not j:
            if data["deadline"] < today() or (
                data.get("closes") and data["closes"] <= now()
            ):
                continue
            for fk in ("work_mode", "seniority", "salary_text"):
                if not data.get(fk):
                    data[fk] = extracted_facets.get(fk, "")
            j = Job(**{k: v for k, v in data.items() if hasattr(Job, k)})
            db.add(j)
            fresh.append(j)
        else:
            old = (j.deadline, j.closes)
            old_day = j.deadline
            for k, v in data.items():
                if k in ("work_mode", "seniority", "salary_text") and not v:
                    continue
                if hasattr(Job, k):
                    setattr(j, k, v)
            for fk in ("work_mode", "seniority", "salary_text"):
                val = (data.get(fk) or extracted_facets.get(fk) or "").strip()
                if val:
                    setattr(j, fk, val)
            cur_ts = now()
            if (
                old_day
                and j.deadline
                and j.deadline > old_day
                and j.first_seen
                and (cur_ts - int(j.first_seen)) > 14 * 86400
            ):
                j.repost_count = int(j.repost_count or 0) + 1
            j.last_seen = cur_ts
            if old != (j.deadline, j.closes):
                deadline_changed(db, j, old)
    db.flush()
    for j in fresh:
        live_bus.defer_job(db, j)
    return fresh


def _is_fast_source(bandit_poller, src) -> bool:
    fn = getattr(bandit_poller, "is_fast_source", None)
    if callable(fn):
        return bool(fn(src.kind, src.config))
    return src.kind in ("ats", "rss", "telegram_channel")


def _select_due_sources(
    bandit_poller, due_candidates: list, max_per_tick: int | None
) -> list:
    if not due_candidates:
        return []
    sort_fn = getattr(bandit_poller, "sort_due_sources", None)
    if callable(sort_fn):
        lim = len(due_candidates) if max_per_tick is None else max(1, int(max_per_tick))
        return list(sort_fn(due_candidates, limit=lim))

    def _due_key(s):
        b = (s.config or {}).get("_bandit") if isinstance(s.config, dict) else None
        if isinstance(b, dict) and isinstance(b.get("next_due"), (int, float)):
            return int(b["next_due"])
        return int(s.checked or 0)

    ordered = sorted(due_candidates, key=_due_key)
    if max_per_tick is None:
        return ordered
    return ordered[: max(1, int(max_per_tick))]


def sync_custom_sources(
    stop=None, *, trigger_match: bool = True, max_per_tick: int | None = 4
) -> list[str]:
    """Poll a rolling micro-batch of due custom sources with ML bandit & ETag/304 support."""
    from . import bandit_poller, dynamic_sources, net_guard, vector_rag
    from . import dedup as canonical_dedup

    if not custom_sync_lock.acquire(blocking=False):
        return []
    all_new_ids: list[str] = []
    try:
        with Session() as db:
            custom_sources = list(
                db.scalars(
                    select(Source).where(
                        Source.custom.is_(True), Source.enabled.is_(True)
                    )
                )
            )
        if not custom_sources:
            return []
        due_candidates = []
        for src in custom_sources:
            is_fast = _is_fast_source(bandit_poller, src)
            base_interval = max(3 if is_fast else 15, int(src.interval_min or 60))
            if bandit_poller.is_due(src.config, base_interval, src.checked):
                due_candidates.append(src)
        selected = _select_due_sources(bandit_poller, due_candidates, max_per_tick)
        if not selected:
            return []

        rec_params = _inspect.signature(bandit_poller.record_outcome).parameters
        supports_fast = "fast" in rec_params
        supports_failed = "failed" in rec_params
        with net_guard.new_safe_client(
            timeout=15.0,
            user_agent="JobWatchBD/0.3 (dynamic source sync)",
        ) as safe_client:
            for src in selected:
                if stop and stop.is_set():
                    return all_new_ids
                is_fast = _is_fast_source(bandit_poller, src)
                base_interval = max(3 if is_fast else 15, int(src.interval_min or 60))
                rows, error, failed = [], None, False
                cfg_copy = dict(src.config or {})
                src_payload = {
                    "name": src.name,
                    "kind": src.kind,
                    "url": src.url or "",
                    "sector": src.sector or "private",
                    "config": cfg_copy,
                }
                not_modified = False
                fetch_meta: dict = {}
                try:
                    fetched, warnings = dynamic_sources.fetch_custom_source(
                        safe_client, src_payload
                    )
                    fetch_meta = cfg_copy.pop("_fetch_meta", {}) or {}
                    not_modified = bool(fetch_meta.get("not_modified"))
                    rows.extend(fetched)
                    if not_modified:
                        error = None
                    elif not rows and warnings:
                        error = warnings[0][:180]
                    elif not rows:
                        error = "No readable vacancies"
                except Exception as exc:  # noqa: BLE001 - isolate each custom source
                    cfg_copy.pop("_fetch_meta", None)
                    error = type(exc).__name__
                    failed = True

                src_new_ids: list[str] = []
                with Session.begin() as db:
                    for crow in rows:
                        job, is_new, _merged = canonical_dedup.upsert_canonical_job(
                            db, crow
                        )
                        if job and is_new:
                            src_new_ids.append(job.id)
                    row_src = db.get(Source, src.name)
                    if row_src:
                        ts = now()
                        row_src.checked = ts
                        row_src.error = error
                        if not not_modified and (not error or rows):
                            row_src.count = len({r["id"] for r in rows})
                        if not error:
                            row_src.success = ts
                        rec_kwargs = {
                            "new_jobs": len(src_new_ids),
                            "base_interval_min": base_interval,
                            "etag": fetch_meta.get("etag"),
                            "last_modified": fetch_meta.get("last_modified"),
                            "not_modified": not_modified,
                            "current_ts": ts,
                        }
                        if supports_fast:
                            rec_kwargs["fast"] = is_fast
                        if supports_failed:
                            rec_kwargs["failed"] = failed
                        new_cfg = bandit_poller.record_outcome(
                            cfg_copy, **rec_kwargs
                        )
                        row_src.config = new_cfg
                        if int((new_cfg.get("_bandit") or {}).get("_fail_streak") or 0) >= 10:
                            row_src.enabled = False
                all_new_ids.extend(src_new_ids)
        if all_new_ids and trigger_match:
            match_all()
            vector_rag.reverse_match_many(all_new_ids)
        return all_new_ids
    finally:
        custom_sync_lock.release()


def sync_fast_builtins(
    stop=None, *, names=None, include_sectors: bool = False
) -> list[str]:
    """Refresh fast high-velocity built-in BD feeds without blocking full 30-min sync."""
    from . import vector_rag

    if not sync_lock.acquire(blocking=False):
        return []
    try:
        if names:
            target_names = tuple(names)
        elif include_sectors:
            target_names = (*FAST_BUILTIN_NAMES, "BDJobs · Sectors")
        else:
            target_names = FAST_BUILTIN_NAMES
        with Session() as db:
            disabled_builtin = set(
                db.scalars(
                    select(Source.name).where(
                        Source.custom.is_(False), Source.enabled.is_(False)
                    )
                )
            )
        gathered: dict[str, dict] = {}
        with httpx.Client(
            headers={
                "User-Agent": _BROWSER_UA,
                "Accept": "application/json, text/html;q=0.9,*/*;q=0.8",
            },
            timeout=15,
            follow_redirects=True,
        ) as client:
            for name in target_names:
                if stop and stop.is_set():
                    return []
                if name in disabled_builtin or name not in FEEDS:
                    continue
                url, fetch = FEEDS[name]
                rows, error = [], None
                try:
                    if name == "BDJobs.com Official":
                        rows.extend(bdjobs_official(client, url, pages=1))
                    elif name == "BDJobs · Textile & RMG":
                        rows.extend(bdjobs_textile_rmg(client, url, pages_per_kw=1))
                    else:
                        rows.extend(fetch(client, url))
                    if not rows:
                        error = "No readable vacancies"
                except Exception as exc:  # noqa: BLE001 - isolate fast-lane failures
                    error = (
                        f"HTTP {exc.response.status_code}"
                        if isinstance(exc, httpx.HTTPStatusError)
                        else type(exc).__name__
                    )
                fast_sector = (
                    "govt"
                    if name in ("BD Govt Job", "BITAC · Teletalk")
                    else "private"
                )
                with Session.begin() as db:
                    source = db.get(Source, name) or Source(
                        name=name,
                        url=url,
                        kind="builtin",
                        custom=False,
                        sector=fast_sector,
                    )
                    source.sector = fast_sector
                    source.checked, source.error = now(), error
                    if not error or rows:
                        source.count = len({r["id"] for r in rows})
                    if not error:
                        source.success = now()
                    db.add(source)
                for row in rows:
                    gathered[row["id"]] = row

        if not gathered:
            return []
        with Session.begin() as db:
            fresh = save_rows(db, list(gathered.values()))
            fresh_ids = [j.id for j in fresh]
        if fresh_ids:
            match_all()
            vector_rag.reverse_match_many(fresh_ids)
        return fresh_ids
    finally:
        sync_lock.release()


def sync(stop=None):
    from . import vector_rag

    bootstrap_live_engine()
    if not sync_lock.acquire(blocking=False):
        return
    try:
        gathered = {}
        with Session() as db:
            disabled_builtin = set(
                db.scalars(
                    select(Source.name).where(
                        Source.custom.is_(False), Source.enabled.is_(False)
                    )
                )
            )
        with httpx.Client(
            headers={
                "User-Agent": _BROWSER_UA,
                "Accept": "application/json, text/html;q=0.9,*/*;q=0.8",
            },
            timeout=22,
            follow_redirects=True,
        ) as client:
            blocked = False
            for name, (url, fetch) in FEEDS.items():
                if stop and stop.is_set():
                    return
                if name in disabled_builtin:
                    continue
                if url.startswith(LIVE):
                    if blocked:
                        continue
                    threading.Event().wait(1)
                rows, error = [], None
                try:
                    rows.extend(fetch(client, url))
                    if not rows:
                        error = "No readable vacancies"
                except Exception as exc:  # noqa: BLE001 - isolate each source, retain partial results
                    if isinstance(exc, httpx.HTTPStatusError):
                        error = f"HTTP {exc.response.status_code}"
                        if exc.response.status_code in (403, 429):
                            blocked |= url.startswith(LIVE)
                    else:
                        error = type(exc).__name__
                builtin_sector = (
                    "govt"
                    if "Government" in name
                    or name
                    in (
                        "BITAC · Teletalk",
                        "BD Govt Job",
                        "University of Dhaka",
                    )
                    else "private"
                )
                with Session.begin() as db:
                    source = db.get(Source, name) or Source(
                        name=name,
                        url=url,
                        kind="builtin",
                        custom=False,
                        sector=builtin_sector,
                    )
                    source.sector = builtin_sector
                    source.checked, source.error = now(), error
                    if not error or rows:
                        source.count = len({r["id"] for r in rows})
                    if not error:
                        source.success = now()
                    db.add(source)
                for row in rows:
                    if row["id"] not in gathered or row["sector"] == "govt":
                        gathered[row["id"]] = row

        dedup_map = {}
        for row in gathered.values():
            key = (
                normalize(row["org"]),
                normalize(row["title"]),
                normalize(row["location"]),
                row["deadline"],
            )
            if (
                "bitac-job-circular" in row["url"]
                and "প্রোগ্রামার" in row["title"]
                and any(
                    r["org"] == "BITAC" and r["deadline"] == row["deadline"]
                    for r in gathered.values()
                )
            ):
                continue
            if key not in dedup_map or row["grade"]:
                dedup_map[key] = row

        with Session.begin() as db:
            fresh_builtin = save_rows(db, list(dedup_map.values()))
            fresh_ids = [j.id for j in fresh_builtin]
            db.execute(delete(Token).where(Token.expires <= now()))

        custom_new_ids = sync_custom_sources(stop, trigger_match=False)
        try:
            enrichment.index_topics()
        except Exception as exc:  # noqa: BLE001 - alerts must work during model outages
            log.warning("Enrichment failed: %s", type(exc).__name__)
        read_documents.set()
        match_all()
        all_new = fresh_ids + custom_new_ids
        if all_new:
            vector_rag.reverse_match_many(all_new)
        if vector_rag.embeddings_url():
            try:
                vector_rag.backfill_open_jobs(batch_size=25, max_jobs=400)
            except Exception as exc:  # noqa: BLE001 - isolate vector backfill errors
                log.warning("Vector backfill failed: %s", type(exc).__name__)
        _maybe_prune_stale()
    finally:
        sync_lock.release()


def match_all():
    from . import companion

    with matching_lock, Session.begin() as db:
        public_jobs = open_jobs(db)
        for user in db.scalars(select(User).where(User.active.is_(True))):
            personal_jobs = list(
                db.scalars(
                    select(Job)
                    .where(
                        Job.scope == "personal",
                        Job.owner_id == user.id,
                        Job.liveness != "dead",
                        Job.deadline >= today(),
                        or_(Job.closes.is_(None), Job.closes > now()),
                    )
                    .order_by(Job.first_seen.desc(), Job.id)
                )
            )
            alert_matches(db, user, personal_jobs + public_jobs)
            companion.sync_user_auto_reminders(db, user)


def tick():
    with Session.begin() as db:
        for r in db.scalars(
            select(Reminder)
            .where(Reminder.due <= now(), Reminder.status == "pending")
            .order_by(Reminder.due)
        ):
            j, u = db.get(Job, r.job_id), db.get(User, r.user_id)
            if r.origin == "exam":
                saved = db.get(Saved, (r.user_id, r.job_id))
                if (
                    not j
                    or not u
                    or not u.active
                    or not saved
                    or saved.status == "dismissed"
                    or r.due < now() - 48 * 3600
                ):
                    r.status = "expired"
                    continue
                lines = [f"{j.title} · {j.org}"]
                if saved.exam_date:
                    lines.append(f"Exam date: {saved.exam_date} (Dhaka)")
                if saved.roll_no:
                    lines.append(f"Roll/Admit: {saved.roll_no}")
                if j.url:
                    lines.append(j.url)
                notify(
                    db,
                    u,
                    f"exam:{r.id}",
                    "exam",
                    "Exam Reminder · " + j.title,
                    "\n".join(lines),
                    j,
                )
                r.status = "sent"
                continue
            if (
                not j
                or not u
                or not u.active
                or j.deadline < today()
                or (j.closes and j.closes <= now())
            ):
                r.status = "expired"
                continue
            notify(
                db,
                u,
                f"reminder:{r.id}",
                "reminder",
                "Reminder · " + j.title,
                job_text(j),
                j,
            )
            r.status = "sent"


def tail_recent_jobs(since_ts: int) -> int:
    """Bridge cross-process DB writes (e.g. GitHub Actions swarm) onto live_bus SSE."""
    from . import live_bus

    if live_bus.subscriber_count() <= 0:
        return max(since_ts, now())
    with Session() as db:
        rows = list(
            db.scalars(
                select(Job)
                .where(
                    Job.scope == "public",
                    Job.owner_id.is_(None),
                    Job.liveness != "dead",
                    Job.deadline >= today(),
                    Job.first_seen > since_ts,
                )
                .order_by(Job.first_seen.asc(), Job.id.asc())
                .limit(25)
            )
        )
    max_ts = since_ts
    for j in rows:
        if j.first_seen and j.first_seen > max_ts:
            max_ts = int(j.first_seen)
        live_bus.publish_job(j, dedupe=True)
    return max_ts


def loop(stop, task):
    from . import agent_scout, companion, radar

    offset = 0
    custom_tick = 0
    live_tail_ts = now()
    while not stop.is_set():
        try:
            if task == "sync":
                run_now.clear()
                sync(stop)
            elif task == "documents":
                read_documents.wait()
                if stop.is_set():
                    return
                read_documents.clear()
                enrichment.documents(stop, on_batch=match_all)
            elif task == "telegram":
                offset = telegram_updates(offset)
            elif task == "notifications":
                deliver()
            elif task == "custom_sources":
                live_tail_ts = tail_recent_jobs(live_tail_ts)
                sync_custom_sources(stop, max_per_tick=1)
                custom_tick += 1
                if custom_tick % 15 == 0 and not stop.is_set():
                    sync_fast_builtins(stop)
                elif custom_tick % 6 == 0 and not stop.is_set():
                    sync_fast_builtins(stop, names=ULTRA_FAST_NAMES)
                elif custom_tick % 9 == 4 and not stop.is_set():
                    _maybe_kick_vector_backfill()
            elif task == "scout":
                agent_scout.run_due_watches(stop)
            elif task == "radar":
                radar.run_due_topics(stop)
            elif task == "briefings":
                companion.run_scheduled_briefings()
            else:
                tick()
        except Exception as exc:  # noqa: BLE001 - keep workers alive, omit sensitive provider payloads
            log.error("%s worker %s", task, type(exc).__name__)
        if task == "sync":
            run_now.wait(MINUTES * 60)
        elif task == "custom_sources":
            stop.wait(20)
        elif task == "scout":
            stop.wait(60)
        elif task == "radar":
            stop.wait(120)
        elif task == "briefings":
            stop.wait(300)
        else:
            stop.wait(8 if task == "telegram" else 3)
