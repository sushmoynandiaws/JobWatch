"""Proactive AI Companion: application pipeline memory, auto-reminders, and smart briefings."""

import logging
import os
from datetime import date, datetime, time, timedelta

from pydantic import BaseModel, Field
from sqlalchemy import select, update

from . import gateway, messaging
from .db import (
    Notice,
    Plan,
    Reminder,
    Saved,
    Session,
    User,
    UserBriefing,
    effective,
    now,
)
from .matching import assess, should_notify
from .sources import DH, today

VALID_STATUSES = (
    "saved",
    "preparing",
    "applied",
    "exam",
    "interview",
    "offer",
    "dismissed",
)
SAVED_STATUSES = VALID_STATUSES
MAX_AUTO_TRACKED_NON_SAVED = 5
log = logging.getLogger("jobwatch.companion")


def auto_nudge_times(job) -> list[tuple[str, int, int]]:
    """Return future Dhaka-time (stage, days_before, epoch) nudges for a job."""
    if (getattr(job, "info", "") or "").startswith("Rolling ATS opening"):
        return []
    try:
        d = datetime.fromisoformat(job.deadline).date()
    except (TypeError, ValueError):
        return []
    ts_now = now()
    stages = [
        ("3d", 3, int(datetime.combine(d - timedelta(days=3), time(9, 0), DH).timestamp())),
        ("1d", 1, int(datetime.combine(d - timedelta(days=1), time(9, 0), DH).timestamp())),
        ("0d", 0, int(datetime.combine(d, time(8, 30), DH).timestamp())),
    ]
    valid = []
    for stage, days_before, due in stages:
        if due <= ts_now:
            continue
        if job.closes and due >= job.closes:
            continue
        valid.append((stage, days_before, due))
    return valid


def arm_auto_reminders(db, user, job, *, force_opt_in: bool = False) -> int:
    """Schedule up to 3 Dhaka-time auto reminders (3d, 1d, 0d) when allowed by plan & profile."""
    if not user or not user.active or not job:
        return 0
    plan = db.get(Plan, effective(user))
    if not plan or not plan.auto_reminders:
        return 0
    profile = user.profile or {}
    if not force_opt_in and not profile.get("auto_remind"):
        return 0
    if job.deadline < today() or (job.closes and job.closes <= now()):
        return 0

    saved = db.get(Saved, (user.id, job.id))
    if saved and saved.status in ("applied", "exam", "interview", "offer", "dismissed"):
        return 0

    existing_dues = set(
        db.scalars(
            select(Reminder.due).where(
                Reminder.user_id == user.id, Reminder.job_id == job.id
            )
        )
    )
    pending_count = (
        len(
            list(
                db.scalars(
                    select(Reminder.id).where(
                        Reminder.user_id == user.id, Reminder.status == "pending"
                    )
                )
            )
        )
        if plan.reminder_limit
        else 0
    )

    armed = 0
    for stage, days_before, due in auto_nudge_times(job):
        if due in existing_dues:
            continue
        if plan.reminder_limit and pending_count >= plan.reminder_limit:
            break
        db.add(
            Reminder(
                user_id=user.id,
                job_id=job.id,
                due=due,
                days_before=days_before,
                status="pending",
                origin="auto",
                nudge_stage=stage,
            )
        )
        existing_dues.add(due)
        pending_count += 1
        armed += 1
    if armed:
        db.flush()
    return armed


def cancel_auto_reminders(db, user_id: int, job_id: str) -> int:
    """Cancel pending companion auto-reminders for a job without touching manual reminders."""
    res = db.execute(
        update(Reminder)
        .where(
            Reminder.user_id == user_id,
            Reminder.job_id == job_id,
            Reminder.status == "pending",
            Reminder.origin == "auto",
        )
        .values(status="cancelled")
    )
    return int(res.rowcount or 0)


def cancel_exam_reminders(db, user_id: int, job_id: str) -> int:
    """Cancel pending post-deadline exam reminders for a job."""
    res = db.execute(
        update(Reminder)
        .where(
            Reminder.user_id == user_id,
            Reminder.job_id == job_id,
            Reminder.status == "pending",
            Reminder.origin == "exam",
        )
        .values(status="cancelled")
    )
    return int(res.rowcount or 0)


def exam_reminder_due(exam_date_iso: str) -> int | None:
    """Compute Dhaka epoch for an exam reminder: 1 day before at 09:00, or exam day at 07:30."""
    try:
        ed = date.fromisoformat(exam_date_iso)
    except (TypeError, ValueError):
        return None
    ts_now = now()
    eve = int(datetime.combine(ed - timedelta(days=1), time(9, 0), DH).timestamp())
    if eve > ts_now:
        return eve
    morning = int(datetime.combine(ed, time(7, 30), DH).timestamp())
    if morning > ts_now:
        return morning
    return None


def set_saved_status(
    db,
    user,
    job,
    status: str,
    note: str | None = None,
    *,
    exam_date: str | None = None,
    roll_no: str | None = None,
) -> dict:
    """Upsert application pipeline status, exam date/roll note, and sync auto + exam reminders."""
    if status not in VALID_STATUSES:
        raise ValueError(f"Invalid saved status: {status}")
    saved = db.get(Saved, (user.id, job.id))
    prev_exam = saved.exam_date if saved else None
    ts = now()
    clean_exam = (
        None
        if exam_date is None
        else (exam_date.strip() or None)
    )
    clean_roll = None if roll_no is None else roll_no.strip()[:80]

    if not saved:
        saved = Saved(
            user_id=user.id,
            job_id=job.id,
            status=status,
            note=(note or "")[:500],
            exam_date=clean_exam,
            roll_no=clean_roll or "",
            updated=ts,
        )
        db.add(saved)
    else:
        saved.status = status
        saved.updated = ts
        if note is not None:
            saved.note = note[:500]
        if exam_date is not None:
            saved.exam_date = clean_exam
        if clean_roll is not None:
            saved.roll_no = clean_roll
    db.flush()

    armed = 0
    cancelled = 0
    if status in ("applied", "exam", "interview", "offer", "dismissed"):
        cancelled = cancel_auto_reminders(db, user.id, job.id)
    elif status in ("saved", "preparing"):
        armed = arm_auto_reminders(db, user, job)

    if status == "dismissed" or (
        exam_date is not None and saved.exam_date != prev_exam
    ):
        cancel_exam_reminders(db, user.id, job.id)

    exam_due: int | None = None
    if saved.exam_date and status != "dismissed":
        existing_exam = db.scalar(
            select(Reminder).where(
                Reminder.user_id == user.id,
                Reminder.job_id == job.id,
                Reminder.origin == "exam",
                Reminder.status == "pending",
            )
        )
        if existing_exam:
            exam_due = existing_exam.due
        else:
            due = exam_reminder_due(saved.exam_date)
            if due:
                collision = db.scalar(
                    select(Reminder).where(
                        Reminder.user_id == user.id,
                        Reminder.job_id == job.id,
                        Reminder.due == due,
                    )
                )
                if collision is not None:
                    if collision.origin == "exam":
                        if collision.status != "pending":
                            collision.status = "pending"
                            collision.nudge_stage = "exam"
                            collision.days_before = None
                            db.flush()
                        exam_due = due
                    elif collision.status == "pending":
                        exam_due = due
                else:
                    db.add(
                        Reminder(
                            user_id=user.id,
                            job_id=job.id,
                            due=due,
                            days_before=None,
                            status="pending",
                            origin="exam",
                            nudge_stage="exam",
                        )
                    )
                    db.flush()
                    exam_due = due

    return {
        "job_id": job.id,
        "status": saved.status,
        "note": saved.note,
        "exam_date": saved.exam_date,
        "roll_no": saved.roll_no,
        "exam_reminder_due": exam_due,
        "updated": saved.updated,
        "auto_reminders_armed": armed,
        "auto_reminders_cancelled": cancelled,
    }


def sync_user_auto_reminders(db, user, *, jobs=None) -> int:
    """Sync auto-reminders for saved/preparing jobs and top strong matches (calm cap = 5)."""
    if not user or not user.active:
        return 0
    plan = db.get(Plan, effective(user))
    if not plan or not plan.auto_reminders:
        return 0
    profile = user.profile or {}
    if not profile.get("auto_remind"):
        return 0

    from . import worker

    if jobs is None:
        jobs = worker.open_jobs(db, user.id, compact=True)
    by_id = {j.id: j for j in jobs}
    saved_rows = list(db.scalars(select(Saved).where(Saved.user_id == user.id)))
    saved_by_id = {s.job_id: s for s in saved_rows}

    total_armed = 0
    # 1. Always arm saved / preparing jobs
    for s in saved_rows:
        if s.status in ("saved", "preparing") and s.job_id in by_id:
            total_armed += arm_auto_reminders(db, user, by_id[s.job_id])

    # 2. Calm cap for non-saved high-confidence matches
    auto_tracked_non_saved = set(
        db.scalars(
            select(Reminder.job_id).where(
                Reminder.user_id == user.id,
                Reminder.origin == "auto",
                Reminder.status == "pending",
            )
        )
    ) - set(saved_by_id.keys())

    slots = max(0, MAX_AUTO_TRACKED_NON_SAVED - len(auto_tracked_non_saved))
    if slots and profile.get("alerts"):
        for j in jobs:
            if slots <= 0:
                break
            if j.id in saved_by_id or j.id in auto_tracked_non_saved:
                continue
            res = assess(j, profile)
            if res["reasons"] and not res["blocked"] and not res["review"]:
                armed = arm_auto_reminders(db, user, j)
                if armed:
                    auto_tracked_non_saved.add(j.id)
                    total_armed += armed
                    slots -= 1
    return total_armed


def current_period_key(mode: str, dt: datetime | None = None) -> str:
    dt = dt or datetime.now(DH)
    if mode == "weekly":
        iso = dt.isocalendar()
        return f"weekly:{iso.year}-W{iso.week:02d}"
    return f"daily:{dt.date().isoformat()}"


class _BriefingCopy(BaseModel):
    title: str = Field(min_length=4, max_length=140)
    body: str = Field(min_length=20, max_length=3200)


_BRIEFING_SYSTEM = """You polish a concise bilingual (English + Bangla) job briefing for JobWatch BD.
Never invent any job, date, or URL. Every deadline date and URL present in the input items must appear verbatim in the output body.
Return JSON: {"title": "...", "body": "..."}."""


def build_briefing(db, user) -> tuple[str, str] | None:
    """Compose a factual bilingual briefing covering urgent saved deadlines, fresh matches, and updates."""
    from . import worker

    profile = user.profile or {}
    mode = profile.get("briefing_mode") or "daily"
    lookback_sec = 7 * 86400 if mode == "weekly" else 86400
    cutoff_ts = now() - lookback_sec

    cur_date = datetime.now(DH).date()
    urgent_cutoff = (cur_date + timedelta(days=3)).isoformat()
    today_iso = cur_date.isoformat()

    jobs = worker.open_jobs(db, user.id, compact=True)
    by_id = {j.id: j for j in jobs}

    # 1. Urgent saved/preparing deadlines within 72h not yet marked applied/dismissed
    urgent = []
    for s in db.scalars(
        select(Saved).where(
            Saved.user_id == user.id, Saved.status.in_(("saved", "preparing"))
        )
    ):
        j = by_id.get(s.job_id)
        if j and today_iso <= j.deadline <= urgent_cutoff:
            days_left = (datetime.fromisoformat(j.deadline).date() - cur_date).days
            urgent.append((days_left, j, s.status))
    urgent.sort(key=lambda item: (item[0], item[1].deadline))

    # 2. Recent matches and AI Web Scout finds
    fresh_matches = []
    for j in jobs:
        if (j.first_seen or 0) < cutoff_ts:
            continue
        matched = bool(profile and should_notify(assess(j, profile), profile))
        if matched or j.origin_kind == "agent_search":
            fresh_matches.append(j)
    fresh_matches = fresh_matches[:5]

    # 3. Deadline revisions
    updates = list(
        db.scalars(
            select(Notice)
            .where(
                Notice.user_id == user.id,
                Notice.kind == "update",
                Notice.created >= cutoff_ts,
            )
            .order_by(Notice.id.desc())
            .limit(5)
        )
    )

    if not urgent and not fresh_matches and not updates:
        return None

    sections = []
    required_tokens = []
    if urgent:
        lines = ["Action needed (closing within 72h · জরুরি শেষ তারিখ):"]
        for days_left, j, st in urgent[:5]:
            day_lbl = "Today" if days_left == 0 else f"{days_left}d left"
            line = f"• {j.title} · {j.org} [{st}] — {j.deadline} ({day_lbl})"
            if j.url:
                line += f" · {j.url}"
                required_tokens.append(j.url)
            required_tokens.append(j.deadline)
            lines.append(line)
        sections.append("\n".join(lines))

    if fresh_matches:
        lines = ["Fresh matches & AI Scout finds (নতুন সুযোগ):"]
        for j in fresh_matches:
            tag = " [AI Scout]" if j.origin_kind == "agent_search" else ""
            line = f"• {j.title} · {j.org}{tag} — Deadline {j.deadline}"
            if j.url:
                line += f" · {j.url}"
                required_tokens.append(j.url)
            required_tokens.append(j.deadline)
            lines.append(line)
        sections.append("\n".join(lines))

    if updates:
        lines = ["Deadline updates (তারিখ পরিবর্তন):"]
        for n in updates:
            first_line = (n.body or "").splitlines()[0] if n.body else n.title
            lines.append(f"• {first_line[:160]}")
        sections.append("\n".join(lines))

    label = "Weekly Briefing" if mode == "weekly" else "Daily Briefing"
    title = f"{label} · {len(urgent)} urgent, {len(fresh_matches)} fresh"
    body = "\n\n".join(sections)

    if os.getenv("BRIEFING_AI_COPY") == "1" and gateway.provider() not in ("off", "local"):
        try:
            polished = gateway.chat_json(
                _BRIEFING_SYSTEM,
                {"title": title, "sections": sections},
                _BriefingCopy,
                max_tokens=700,
                max_input_chars=6000,
            )
            if polished and all(tok in polished.body for tok in required_tokens):
                return polished.title, polished.body
        except Exception as exc:  # noqa: BLE001 - fall back to factual template
            log.debug("Briefing polish fallback: %s", type(exc).__name__)

    return title, body


def send_briefing(db, user, period_key: str, *, force: bool = False) -> bool:
    """Send a daily/weekly briefing once per (user_id, period_key), or on-demand when force=True."""
    if not user or not user.active:
        return False
    plan = db.get(Plan, effective(user))
    if not plan or not plan.briefings:
        return False

    existing = db.scalar(
        select(UserBriefing).where(
            UserBriefing.user_id == user.id, UserBriefing.period_key == period_key
        )
    )
    if existing and not force:
        return False

    built = build_briefing(db, user)
    if built is None:
        if not force:
            return False
        title = "Job Briefing · সব ঠিক আছে"
        body = (
            "No urgent saved deadlines within the next 72 hours and no new updates since your last check. "
            "Save roles or add an AI Watch to stay ahead."
        )
    else:
        title, body = built

    if not existing:
        db.add(UserBriefing(user_id=user.id, period_key=period_key, sent_at=now()))
        db.flush()
        notice_key = f"briefing:{period_key}"
    else:
        notice_key = f"briefing:{period_key}:{now()}"

    messaging.notify(db, user, notice_key, "briefing", title, body)
    return True


def run_scheduled_briefings(dt: datetime | None = None) -> int:
    """Check active Pro users whose Dhaka briefing hour matches and send idempotent briefings.

    Composes briefings (including optional AI polish) in read-only sessions outside any write
    transaction, then commits each user's briefing in its own short isolated write transaction.
    """
    dt = dt or datetime.now(DH)
    sent = 0
    with Session() as db:
        candidate_ids = list(
            db.scalars(select(User.id).where(User.active.is_(True)))
        )

    for uid in candidate_ids:
        with Session() as rdb:
            u = rdb.get(User, uid)
            if not u or not u.active:
                continue
            plan = rdb.get(Plan, effective(u))
            if not plan or not plan.briefings:
                continue
            profile = u.profile or {}
            mode = profile.get("briefing_mode", "off")
            if mode not in ("daily", "weekly"):
                continue
            try:
                hour = int(profile.get("briefing_hour", 9))
            except (TypeError, ValueError):
                hour = 9
            if dt.hour != hour:
                continue
            if mode == "weekly" and dt.weekday() != 6:  # Sunday start of BD week
                continue
            pkey = current_period_key(mode, dt)
            existing = rdb.scalar(
                select(UserBriefing.id).where(
                    UserBriefing.user_id == uid, UserBriefing.period_key == pkey
                )
            )
            if existing:
                continue
            built = build_briefing(rdb, u)
            if built is None:
                continue
            title, body = built

        with Session.begin() as wdb:
            u = wdb.get(User, uid)
            if not u or not u.active:
                continue
            plan = wdb.get(Plan, effective(u))
            if not plan or not plan.briefings:
                continue
            if wdb.scalar(
                select(UserBriefing.id).where(
                    UserBriefing.user_id == uid, UserBriefing.period_key == pkey
                )
            ):
                continue
            wdb.add(UserBriefing(user_id=uid, period_key=pkey, sent_at=now()))
            wdb.flush()
            messaging.notify(wdb, u, f"briefing:{pkey}", "briefing", title, body)
            sent += 1
    return sent
