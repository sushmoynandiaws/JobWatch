"""Ghost-job & link liveness detector with strict SSRF safety and zero DB locks during I/O."""

import re
import unicodedata

import httpx
from sqlalchemy import or_, select

from . import net_guard
from .db import Job, Session, now
from .sources import today

_CLOSED_PHRASES_RE = re.compile(
    unicodedata.normalize(
        "NFC",
        r"(?:position\s+has\s+been\s+filled|"
        r"no\s+longer\s+accepting\s+applications|"
        r"this\s+job\s+has\s+expired|"
        r"job\s+is\s+no\s+longer\s+available|"
        r"vacancy\s+(?:is\s+)?closed|"
        r"this\s+position\s+is\s+(?:now\s+)?closed|"
        r"job\s+posting\s+has\s+expired|"
        r"application\s+deadline\s+has\s+passed|"
        r"sorry,?\s+this\s+job\s+is\s+closed|"
        r"আবেদনের\s*সময়\s*শেষ)",
    ),
    re.IGNORECASE,
)

_ALLOWED_TYPES = (
    *net_guard.DEFAULT_ALLOWED_TYPES,
    "application/json",
    "text/plain",
)


def effective_liveness(job, *, current_ts: int | None = None) -> str:
    """Compute effective display liveness: 'dead' | 'fresh' | 'stale' | 'active'."""
    if getattr(job, "liveness", "") == "dead":
        return "dead"
    ts = current_ts if current_ts is not None else now()
    first = int(getattr(job, "first_seen", None) or ts)
    if first >= ts - 24 * 3600:
        return "fresh"
    reposts = int(getattr(job, "repost_count", 0) or 0)
    last_v = getattr(job, "last_verified", None)
    if first < ts - 30 * 86400 and (
        reposts >= 2 or not last_v or (ts - int(last_v)) > 14 * 86400
    ):
        return "stale"
    return "active"


def _body_indicates_closed(body: bytes, ctype: str) -> bool:
    if not body:
        return False
    low_ct = (ctype or "").lower()
    if low_ct.startswith(("application/pdf", "image/")):
        return False
    text = unicodedata.normalize(
        "NFC", body[:180_000].decode("utf-8", errors="replace")
    )
    return bool(_CLOSED_PHRASES_RE.search(text))


def check_open_jobs(max_urls: int = 60) -> dict[str, int]:
    """Probe oldest-unverified open public job URLs outside any DB transaction."""
    cap = max(1, min(200, int(max_urls or 60)))
    cur_today = today()
    ts_start = now()
    cutoff_24h = ts_start - 86400

    # Phase A (short read): fetch candidate (job_id, url) pairs
    with Session() as rdb:
        rows = list(
            rdb.execute(
                select(Job.id, Job.url)
                .where(
                    Job.scope == "public",
                    Job.owner_id.is_(None),
                    Job.deadline >= cur_today,
                    or_(Job.closes.is_(None), Job.closes > ts_start),
                    Job.liveness != "dead",
                    Job.url.is_not(None),
                    Job.url != "",
                    or_(Job.last_verified.is_(None), Job.last_verified < cutoff_24h),
                )
                .order_by(Job.last_verified.asc().nullsfirst(), Job.first_seen.asc())
                .limit(cap)
            )
        )

    candidates = [
        (str(jid), str(url).strip())
        for jid, url in rows
        if url and str(url).strip().startswith("https://")
    ]
    if not candidates:
        return {"checked": 0, "alive": 0, "dead": 0, "stale": 0}

    # Phase B (NO DB lock open): probe URLs with SSRF guard
    outcomes: list[tuple[str, str]] = []  # (job_id, "dead" | "alive" | "skip")
    with net_guard.new_safe_client(
        timeout=10.0,
        user_agent="JobWatchBD/0.3 (liveness check)",
    ) as client:
        for jid, url in candidates:
            try:
                _final, body, ctype = net_guard.safe_fetch(
                    client,
                    url,
                    timeout=10.0,
                    max_bytes=180_000,
                    allowed_types=_ALLOWED_TYPES,
                    host_spacing=0.25,
                )
                if _body_indicates_closed(body, ctype):
                    outcomes.append((jid, "dead"))
                else:
                    outcomes.append((jid, "alive"))
            except httpx.HTTPStatusError as exc:
                code = exc.response.status_code if exc.response is not None else 0
                if code in (404, 410):
                    outcomes.append((jid, "dead"))
                else:
                    # Never mark dead on 403/429 WAF or transient 5xx
                    outcomes.append((jid, "skip"))
            except (httpx.HTTPError, net_guard.UnsafeURL, OSError, ValueError):
                # Never mark dead on transient network timeout or fetch error
                outcomes.append((jid, "skip"))

    # Phase C (short write tx): persist verified results
    checked = len(outcomes)
    alive = 0
    dead = 0
    stale = 0
    ts_done = now()
    with Session.begin() as wdb:
        for jid, status in outcomes:
            job = wdb.get(Job, jid)
            if not job:
                continue
            if status == "dead":
                job.last_verified = ts_done
                job.liveness = "dead"
                dead += 1
            elif status == "alive":
                job.last_verified = ts_done
                eff = effective_liveness(job, current_ts=ts_done)
                job.liveness = eff
                if eff == "stale":
                    stale += 1
                else:
                    alive += 1
            else:
                # Transient error / 403 / 429: preserve non-dead state and avoid NULLS FIRST starvation
                if job.last_verified is None:
                    job.last_verified = ts_done - 15 * 86400
                eff = effective_liveness(job, current_ts=ts_done)
                if eff == "stale":
                    stale += 1
                else:
                    alive += 1

    return {"checked": checked, "alive": alive, "dead": dead, "stale": stale}
