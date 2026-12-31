import logging
import os
import threading
from datetime import datetime, time, timedelta

import httpx
from sqlalchemy import delete, or_, select

from . import enrichment
from .db import Job, Notice, Reminder, Saved, Session, Source, Token, User, now
from .matching import assess, reasons, should_notify
from .messaging import deliver, notify, telegram_updates
from .sources import DH, FEEDS, LIVE, normalize, today

log = logging.getLogger("jobwatch")
MINUTES = max(15, int(os.getenv("SYNC_MINUTES", "30")))
sync_lock = threading.Lock()
run_now = threading.Event()
read_documents = threading.Event()
matching_lock = threading.Lock()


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
    from . import scam_guard

    fresh = []
    for row in rows:
        data = dict(row)
        if "trust_tier" not in data:
            data["trust_tier"] = scam_guard.trust_tier_for(
                data.get("url", ""),
                source=data.get("source", ""),
                origin_kind=data.get("origin_kind", "feed"),
            )
        j = db.get(Job, data["id"])
        if not j:
            if data["deadline"] < today() or (
                data.get("closes") and data["closes"] <= now()
            ):
                continue
            j = Job(**data)
            db.add(j)
            fresh.append(j)
        else:
            old = (j.deadline, j.closes)
            for k, v in data.items():
                setattr(j, k, v)
            j.last_seen = now()
            if old != (j.deadline, j.closes):
                deadline_changed(db, j, old)
    db.flush()
    return fresh


def sync(stop=None):
    from . import dynamic_sources, net_guard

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
            headers={"User-Agent": "JobWatchBD/0.1 (public job discovery pilot)"},
            timeout=22,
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

        # Admin-managed dynamic custom sources use the pinned SSRF-guarded client
        custom_rows = []
        with Session() as db:
            custom_sources = list(
                db.scalars(
                    select(Source).where(
                        Source.custom.is_(True), Source.enabled.is_(True)
                    )
                )
            )
        if custom_sources:
            with net_guard.new_safe_client(
                timeout=15.0,
                user_agent="JobWatchBD/0.2 (dynamic source sync)",
            ) as safe_client:
                for src in custom_sources:
                    if stop and stop.is_set():
                        return
                    interval_sec = max(15, int(src.interval_min or 60)) * 60
                    if src.checked and now() - src.checked < interval_sec:
                        continue
                    rows, error = [], None
                    cfg_copy = dict(src.config or {})
                    src_payload = {
                        "name": src.name,
                        "kind": src.kind,
                        "url": src.url or "",
                        "sector": src.sector or "private",
                        "config": cfg_copy,
                    }
                    try:
                        fetched, warnings = dynamic_sources.fetch_custom_source(
                            safe_client, src_payload
                        )
                        rows.extend(fetched)
                        if not rows and warnings:
                            error = warnings[0][:180]
                        elif not rows:
                            error = "No readable vacancies"
                    except Exception as exc:  # noqa: BLE001 - isolate each custom source
                        error = type(exc).__name__
                    with Session.begin() as db:
                        row_src = db.get(Source, src.name)
                        if row_src:
                            row_src.checked = now()
                            row_src.error = error
                            row_src.count = len({r["id"] for r in rows})
                            if cfg_copy != (row_src.config or {}):
                                row_src.config = dict(cfg_copy)
                            if not error:
                                row_src.success = now()
                    custom_rows.extend(rows)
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
        from . import dedup as canonical_dedup

        with Session.begin() as db:
            save_rows(db, list(dedup_map.values()))
            for crow in custom_rows:
                canonical_dedup.upsert_canonical_job(db, crow)
            db.execute(delete(Token).where(Token.expires <= now()))
        try:
            enrichment.index_topics()
        except Exception as exc:  # noqa: BLE001 - alerts must work during model outages
            log.warning("Enrichment failed: %s", type(exc).__name__)
        read_documents.set()
        match_all()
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


def loop(stop, task):
    from . import agent_scout, companion, radar

    offset = 0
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
        elif task == "scout":
            stop.wait(60)
        elif task == "radar":
            stop.wait(120)
        elif task == "briefings":
            stop.wait(300)
        else:
            stop.wait(8 if task == "telegram" else 3)
