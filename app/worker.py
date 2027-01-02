import logging
import os
import threading
from datetime import date, datetime, time, timedelta

from sqlalchemy import delete, or_, select, text
from sqlalchemy.orm import defer, joinedload, lazyload, load_only

from . import enrichment
from .db import (
    AdEvent,
    AgentRun,
    Analysis,
    CaptureEvent,
    Job,
    JobVector,
    Notice,
    PageView,
    Reminder,
    Saved,
    SearchCache,
    Session,
    SocialSubmission,
    Token,
    User,
    has_pgvector,
    now,
)
from .matching import assess, reasons, should_notify
from .messaging import deliver, notify, telegram_updates
from .sources import BDJOBS_IT, DH, FEEDS, today

log = logging.getLogger("jobwatch")
MINUTES = max(15, int(os.getenv("SYNC_MINUTES", "30")))
FAST_BUILTIN_NAMES = (
    BDJOBS_IT,
    "BDJobs.com Official",
    "BDJobs · Textile & RMG",
    "BD Govt Job",
    "BITAC · Teletalk",
    "UNJobs Bangladesh",
)
sync_lock = threading.Lock()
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
        from .traffic import WINDOW

        db.execute(delete(AdEvent).where(AdEvent.created < cur_ts - WINDOW))
        db.execute(delete(PageView).where(PageView.created < cur_ts - WINDOW))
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

    if not vector_rag.vectors_enabled() or vector_rag.backfill_lock.locked():
        return
    cur_ts = now()
    if cur_ts - _last_vec_catchup_ts < _vec_catchup_backoff:
        return
    _last_vec_catchup_ts = cur_ts

    def _run():
        global _vec_catchup_backoff
        try:
            res = vector_rag.backfill_open_jobs(batch_size=25, max_jobs=200)
            _vec_catchup_backoff = 120 if int(res.get("remaining") or 0) > 0 else 1800
        except Exception as exc:  # noqa: BLE001 - isolate background catchup
            _vec_catchup_backoff = 1800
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


def open_jobs(db, user_id=None, *, compact=False):
    scope_cond = (
        Job.scope == "public"
        if user_id is None
        else or_(Job.scope == "public", Job.owner_id == user_id)
    )
    query = (
        select(Job)
        .where(
            scope_cond,
            Job.liveness != "dead",
            Job.deadline >= today(),
            or_(Job.closes.is_(None), Job.closes > now()),
        )
        .order_by(Job.first_seen.desc(), Job.id)
    )
    if compact:
        query = query.options(
            defer(Job.raw_excerpt),
            defer(Job.org_key),
            defer(Job.url_key),
            joinedload(Job.analysis).load_only(Analysis.pdf, Analysis.topics),
        )
    return list(db.scalars(query))


def _matching_jobs(db, owner=None):
    """Only fetch fields used by assess(), notifications and automatic reminders."""
    scope = (
        Job.scope == "public"
        if owner is None
        else ((Job.scope == "personal") & (Job.owner_id == owner))
    )
    return list(
        db.scalars(
            select(Job)
            .where(
                scope,
                Job.liveness != "dead",
                Job.deadline >= today(),
                or_(Job.closes.is_(None), Job.closes > now()),
            )
            .options(
                load_only(
                    Job.id,
                    Job.title,
                    Job.org,
                    Job.info,
                    Job.sector,
                    Job.grade,
                    Job.location,
                    Job.url,
                    Job.first_seen,
                    Job.deadline,
                    Job.closes,
                    Job.source,
                ),
                joinedload(Job.analysis).load_only(Analysis.pdf, Analysis.topics),
            )
            .order_by(Job.first_seen.desc(), Job.id)
        )
    )


def before_day(job, days, hour=9, minute=0):
    d = datetime.fromisoformat(job.deadline).date() - timedelta(days=days)
    return int(datetime.combine(d, time(hour, minute), DH).timestamp())


def job_text(j):
    deadline = (
        "No deadline listed. Check the employer's page."
        if (j.info or "").startswith("Rolling ATS opening")
        else f"Deadline {j.deadline} (Dhaka)"
    )
    return f"{j.title} · {j.org}\n{deadline}\n{j.url}"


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
    """Use the same canonical identity rules for direct imports and crawled rows."""
    from . import dedup

    fresh = []
    for row in rows:
        job, created, _ = dedup.upsert_canonical_job(db, row)
        if created:
            fresh.append(job)
    return fresh


def _process_new(results, *, reconcile=False):
    from . import crawl, vector_rag

    ids = crawl.new_ids(results)
    if ids or reconcile:
        read_documents.set()
        match_all()
    if ids:
        vector_rag.reverse_match_many(ids)
    return ids


def sync_custom_sources(stop=None, *, trigger_match=True, max_per_tick=4):
    from . import crawl

    results = crawl.run(custom=True, stop=stop, limit=max_per_tick)
    return _process_new(results) if trigger_match else crawl.new_ids(results)


def sync_fast_builtins(stop=None, *, names=None, include_sectors=False):
    from . import crawl

    targets = set(names or FAST_BUILTIN_NAMES)
    if include_sectors:
        targets.add("BDJobs · Sectors")
    return _process_new(crawl.run(feeds=FEEDS, names=targets, stop=stop))


def sync(stop=None, *, force=False):
    from . import crawl

    bootstrap_live_engine()
    if not sync_lock.acquire(blocking=False):
        return
    try:
        results = crawl.run(feeds=FEEDS, custom=True, stop=stop, force=force)
        if stop and stop.is_set():
            return
        with Session.begin() as db:
            db.execute(delete(Token).where(Token.expires <= now()))
        try:
            enrichment.index_topics()
        except Exception as exc:  # noqa: BLE001 - keep alerts available if the model fails
            log.warning("Enrichment failed: %s", type(exc).__name__)
        _process_new(results, reconcile=True)
        _maybe_kick_vector_backfill()
        _maybe_prune_stale()
    finally:
        sync_lock.release()


def lock_match_delivery(db):
    """Prevent two app/CLI processes from racing on the same match notice."""
    if db.get_bind().dialect.name == "postgresql":
        db.execute(text("SELECT pg_advisory_xact_lock(74820194)"))


def match_all():
    from . import companion

    with matching_lock, Session.begin() as db:
        lock_match_delivery(db)
        users = [
            u
            for u in db.scalars(select(User).where(User.active.is_(True)))
            if u.profile and (u.profile.get("alerts") or u.profile.get("auto_remind"))
        ]
        if not users:
            return
        public_jobs = _matching_jobs(db)
        for user in users:
            personal_jobs = _matching_jobs(db, user.id)
            jobs = personal_jobs + public_jobs
            alert_matches(db, user, jobs)
            if user.profile.get("auto_remind"):
                # Preserve the global order used to select the top automatic reminders.
                jobs.sort(key=lambda j: (-j.first_seen, j.id))
                companion.sync_user_auto_reminders(db, user, jobs=jobs)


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
                .options(
                    lazyload(Job.analysis),
                    load_only(
                        Job.id,
                        Job.scope,
                        Job.title,
                        Job.org,
                        Job.source,
                        Job.sector,
                        Job.location,
                        Job.first_seen,
                    ),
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
                force = run_now.is_set()
                run_now.clear()
                sync(stop, force=force)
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
                from . import crawl

                if not sync_lock.locked():
                    results = crawl.run(feeds=FEEDS, custom=True, stop=stop, limit=8)
                    _process_new(results)
                custom_tick += 1
                if custom_tick % 9 == 4 and not stop.is_set():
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
        elif task in ("custom_sources", "scout"):
            stop.wait(60)
        elif task == "radar":
            stop.wait(120)
        elif task == "briefings":
            stop.wait(300)
        else:
            stop.wait(15)
