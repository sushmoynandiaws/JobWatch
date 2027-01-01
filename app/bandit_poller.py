"""Thompson Sampling (Beta-Bernoulli) adaptive poller tuned to Bangladesh work hours."""

import random
from datetime import datetime

from . import net_guard
from .db import now
from .sources import DH

DECAY = 0.95
DEFAULT_PRIOR = (1.0, 1.0)


def time_bucket(ts: int | None = None) -> str:
    """Bucket timestamp into Bangladesh hiring windows (Sun-Thu work / evening / off-hours)."""
    dt = datetime.fromtimestamp(ts if ts is not None else now(), DH)
    # Python weekday(): Mon=0..Thu=3, Fri=4, Sat=5, Sun=6
    if dt.weekday() in (4, 5) or dt.hour < 9:
        return "bd_off"
    if 9 <= dt.hour < 19:
        return "bd_work"
    return "bd_evening"


def is_fast_source(kind: str, config: dict | None = None) -> bool:
    """Return True for low-latency JSON/ATS/RSS/Telegram sources eligible for a 3-min floor."""
    k = (kind or "").strip().lower()
    if k in ("ats", "telegram_channel", "rss", "json_feed"):
        return True
    return str((config or {}).get("provider") or "").strip().lower() == "json_feed"


def min_interval_for(base_interval_min: int, *, fast: bool = False) -> int:
    """Return minimum polling interval in minutes (3m for fast sources, 5..15m otherwise)."""
    if fast:
        return 3
    base = max(5, int(base_interval_min or 60))
    return max(5, min(15, base // 3))


def is_due(
    config: dict | None,
    base_interval_min: int,
    last_checked: int | None,
    *,
    current_ts: int | None = None,
) -> bool:
    """Check whether a custom source is due using persisted bandit next_due or fallback interval."""
    ts = current_ts if current_ts is not None else now()
    bandit = (config or {}).get("_bandit")
    if isinstance(bandit, dict) and isinstance(bandit.get("next_due"), (int, float)):
        return ts >= int(bandit["next_due"])
    if not last_checked:
        return True
    interval_sec = max(3, int(base_interval_min or 60)) * 60
    return (ts - int(last_checked)) >= interval_sec


def _field(obj, key: str, default=None):
    return obj.get(key, default) if isinstance(obj, dict) else getattr(obj, key, default)


def sort_due_sources(
    sources: list,
    *,
    current_ts: int | None = None,
    limit: int = 4,
) -> list:
    """Filter due sources, sort oldest next_due (or checked/0) first, and cap to [:limit]."""
    ts = current_ts if current_ts is not None else now()
    due: list[tuple[int, int, object]] = []
    for idx, src in enumerate(sources or ()):
        cfg = _field(src, "config") or {}
        interval = int(_field(src, "interval_min", 60) or 60)
        checked = _field(src, "checked")
        if not is_due(cfg, interval, checked, current_ts=ts):
            continue
        bandit = cfg.get("_bandit") if isinstance(cfg, dict) else None
        if isinstance(bandit, dict) and isinstance(bandit.get("next_due"), (int, float)):
            due_key = int(bandit["next_due"])
        elif isinstance(checked, (int, float)):
            due_key = int(checked)
        else:
            due_key = 0
        due.append((due_key, idx, src))
    due.sort(key=lambda item: (item[0], item[1]))
    if limit is None:
        return [item[2] for item in due]
    return [item[2] for item in due[: max(0, int(limit))]]


def record_outcome(
    config: dict | None,
    *,
    new_jobs: int,
    base_interval_min: int,
    etag: str | None = None,
    last_modified: str | None = None,
    not_modified: bool = False,
    current_ts: int | None = None,
    fast: bool = False,
    failed: bool = False,
) -> dict:
    """Update Beta-Bernoulli bandit state and return a fresh config dict (never mutates in-place)."""
    ts = current_ts if current_ts is not None else now()
    new_cfg = dict(config or {})
    old_b = (
        new_cfg.get("_bandit")
        if isinstance(new_cfg.get("_bandit"), dict)
        else {}
    )
    raw_buckets = old_b.get("buckets") or {}
    buckets: dict[str, list[float]] = {
        k: [float(v[0]), float(v[1])]
        for k, v in raw_buckets.items()
        if isinstance(v, (list, tuple)) and len(v) == 2
    }

    bucket = time_bucket(ts)
    alpha, beta = buckets.get(bucket, list(DEFAULT_PRIOR))
    reward = 1.0 if (new_jobs > 0 and not not_modified) else 0.0
    alpha = max(0.5, alpha * DECAY) + reward
    beta = max(0.5, beta * DECAY) + (1.0 - reward)
    buckets[bucket] = [round(alpha, 4), round(beta, 4)]

    base = max(3 if fast else 5, int(base_interval_min or 60))
    min_min = min_interval_for(base, fast=fast)
    max_min = min(180, max(base * 3, 60))

    theta = random.betavariate(alpha, beta)
    if theta >= 0.80:
        interval_min = min_min
    elif theta <= 0.20:
        interval_min = max_min
    else:
        frac = (theta - 0.20) / 0.60
        interval_min = round(max_min - frac * (max_min - min_min))
    interval_min = max(min_min, min(max_min, int(interval_min)))

    clean_etag = (
        net_guard.sanitize_http_header_value(etag)
        if etag is not None
        else net_guard.sanitize_http_header_value(old_b.get("etag"))
    )
    clean_lm = (
        net_guard.sanitize_http_header_value(last_modified)
        if last_modified is not None
        else net_guard.sanitize_http_header_value(old_b.get("last_modified"))
    )
    try:
        prev_streak = int(old_b.get("_fail_streak") or 0)
    except (TypeError, ValueError):
        prev_streak = 0
    fail_streak = (prev_streak + 1) if failed else 0

    new_cfg["_bandit"] = {
        "buckets": buckets,
        "etag": clean_etag,
        "last_modified": clean_lm,
        "next_due": ts + interval_min * 60,
        "last_new": int(new_jobs),
        "interval_min": interval_min,
        "_fail_streak": fail_streak,
    }
    return new_cfg


def bandit_summary(
    config: dict | None, *, current_ts: int | None = None
) -> dict:
    """Return UI-safe summary: next_due epoch and expected discovery rate for current bucket."""
    bandit = (config or {}).get("_bandit")
    if not isinstance(bandit, dict):
        return {"next_due": None, "bandit_rate": None}
    raw_due = bandit.get("next_due")
    next_due = int(raw_due) if isinstance(raw_due, (int, float)) else None
    buckets = bandit.get("buckets") or {}
    cur = buckets.get(time_bucket(current_ts))
    rate = None
    if isinstance(cur, (list, tuple)) and len(cur) == 2:
        total = float(cur[0]) + float(cur[1])
        if total > 0:
            rate = round(float(cur[0]) / total, 2)
    return {"next_due": next_due, "bandit_rate": rate}
