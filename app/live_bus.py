"""Thread-safe in-process pub/sub event bus for FastAPI SSE (/api/stream)."""

import asyncio
import threading
import time
from collections import deque
from collections.abc import Callable
from contextlib import asynccontextmanager
from dataclasses import dataclass

MAX_GLOBAL_SUBS = 100
MAX_PER_KEY_SUBS = 3
QUEUE_MAXSIZE = 32


class TooManySubscribers(Exception):
    """Raised when global or per-client SSE connection limits are reached."""


@dataclass(eq=False)
class _Subscriber:
    loop: asyncio.AbstractEventLoop
    queue: asyncio.Queue
    user_id: int | None
    client_key: str


_lock = threading.Lock()
_subs: list[_Subscriber] = []
_recent_job_ids: deque[str] = deque(maxlen=300)


def _field(obj, key: str, default=None):
    if isinstance(obj, dict):
        return obj.get(key, default)
    return getattr(obj, key, default)


def _enqueue(queue: asyncio.Queue, item: tuple[str, dict]) -> None:
    if queue.full():
        try:
            queue.get_nowait()
        except asyncio.QueueEmpty:
            pass
    try:
        queue.put_nowait(item)
    except asyncio.QueueFull:
        pass


def _dispatch(sub: _Subscriber, item: tuple[str, dict]) -> None:
    try:
        sub.loop.call_soon_threadsafe(_enqueue, sub.queue, item)
    except RuntimeError:
        # Event loop already closed; prune dead subscriber safely.
        with _lock:
            if sub in _subs:
                _subs.remove(sub)


def register(
    user_id: int | None, client_key: str
) -> tuple[asyncio.Queue, Callable[[], None]]:
    """Register an SSE subscriber on the current asyncio event loop."""
    loop = asyncio.get_running_loop()
    queue: asyncio.Queue = asyncio.Queue(maxsize=QUEUE_MAXSIZE)
    sub = _Subscriber(loop=loop, queue=queue, user_id=user_id, client_key=client_key)
    with _lock:
        if len(_subs) >= MAX_GLOBAL_SUBS:
            raise TooManySubscribers("Too many active live streams.")
        per_key = sum(1 for s in _subs if s.client_key == client_key)
        if per_key >= MAX_PER_KEY_SUBS:
            raise TooManySubscribers("Too many live streams for this client.")
        _subs.append(sub)

    def unsubscribe() -> None:
        with _lock:
            if sub in _subs:
                _subs.remove(sub)

    return queue, unsubscribe


@asynccontextmanager
async def subscribe(user_id: int | None, client_key: str):
    """Async context manager yielding (queue, unsubscribe) with guaranteed cleanup."""
    queue, unsubscribe = register(user_id, client_key)
    try:
        yield queue, unsubscribe
    finally:
        unsubscribe()


def job_payload(job_or_dict) -> dict | None:
    """Snapshot a public job into a detached dict payload. Returns None for personal jobs."""
    scope = _field(job_or_dict, "scope", "public")
    if scope != "public":
        return None
    jid = str(_field(job_or_dict, "id", "") or "")
    if not jid:
        return None
    raw_seen = _field(job_or_dict, "first_seen", None)
    first_seen = int(raw_seen) if isinstance(raw_seen, (int, float)) and raw_seen > 0 else int(time.time())
    return {
        "id": jid,
        "title": str(_field(job_or_dict, "title", "") or ""),
        "org": str(_field(job_or_dict, "org", "") or ""),
        "source": str(_field(job_or_dict, "source", "") or ""),
        "sector": str(_field(job_or_dict, "sector", "") or ""),
        "location": str(_field(job_or_dict, "location", "") or "")[:80],
        "first_seen": first_seen,
    }


def notice_payload(notice_or_dict) -> dict:
    """Snapshot a notice into a detached dict payload."""
    return {
        "id": _field(notice_or_dict, "id"),
        "kind": str(_field(notice_or_dict, "kind", "") or ""),
        "title": str(_field(notice_or_dict, "title", "") or ""),
        "job_id": _field(notice_or_dict, "job_id"),
    }


def defer_job(db, job_or_dict) -> None:
    """Queue a public job event on the SQLAlchemy session to publish only after commit."""
    payload = job_payload(job_or_dict)
    if payload:
        db.info.setdefault("_live_events", []).append(("job", None, payload))


def defer_notice(db, user_id: int, notice_or_dict) -> None:
    """Queue a user notice event on the SQLAlchemy session to publish only after commit."""
    if user_id is None:
        return
    db.info.setdefault("_live_events", []).append(
        ("notice", int(user_id), notice_payload(notice_or_dict))
    )


def publish_job(job_or_dict, *, dedupe: bool = False) -> int:
    """Broadcast a new public job arrival to all live SSE subscribers. Skips personal jobs."""
    payload = job_payload(job_or_dict)
    if not payload:
        return 0
    jid = payload["id"]
    with _lock:
        if dedupe and jid in _recent_job_ids:
            return 0
        if jid not in _recent_job_ids:
            _recent_job_ids.append(jid)
        targets = list(_subs)
    for sub in targets:
        _dispatch(sub, ("job", payload))
    return len(targets)


def publish_notice(user_id: int, notice_or_dict) -> int:
    """Push a personal notice event strictly to subscribers owned by user_id."""
    if user_id is None:
        return 0
    payload = notice_payload(notice_or_dict)
    with _lock:
        targets = [s for s in _subs if s.user_id == user_id]
    for sub in targets:
        _dispatch(sub, ("notice", payload))
    return len(targets)


def publish_event(ev: tuple[str, int | None, dict]) -> int:
    """Dispatch a previously deferred (kind, user_id, payload) event tuple."""
    kind, user_id, payload = ev
    if kind == "job":
        return publish_job({**payload, "scope": "public"})
    if kind == "notice" and user_id is not None:
        return publish_notice(user_id, payload)
    return 0


def subscriber_count() -> int:
    with _lock:
        return len(_subs)


def clear() -> None:
    with _lock:
        _subs.clear()
        _recent_job_ids.clear()
