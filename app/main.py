import base64
import binascii
import os
import secrets
import threading
from collections import defaultdict, deque
from contextlib import asynccontextmanager
from datetime import datetime
from typing import Literal
from urllib.parse import urlsplit

import httpx
from argon2 import PasswordHasher
from argon2.exceptions import VerificationError
from fastapi import Depends, FastAPI, HTTPException, Request, Response
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, EmailStr, Field
from sqlalchemy import delete, func, select, text, update
from sqlalchemy.exc import IntegrityError

from . import (
    agent_scout,
    companion,
    dynamic_sources,
    enrichment,
    gateway,
    messaging,
    net_guard,
    search_providers,
    social_capture,
    worker,
)
from .db import (
    ROOT,
    AgentRun,
    AgentWatch,
    Audit,
    Delivery,
    Job,
    Notice,
    Plan,
    Reminder,
    Saved,
    Session,
    SocialSubmission,
    Source,
    Token,
    User,
    effective,
    fields,
    init,
    now,
)
from .matching import GROUPS, assess
from .sources import DH, FEEDS, today

PUBLIC = (
    os.getenv("PUBLIC_URL")
    or os.getenv("RENDER_EXTERNAL_URL")
    or "http://127.0.0.1:8765"
).rstrip("/")
SECURE = PUBLIC.startswith("https://")
COOKIE = "__Host-jobwatch" if SECURE else "jobwatch"
hasher = PasswordHasher()
blank = hasher.hash(secrets.token_urlsafe(32))


def bootstrap_admin():
    email = os.getenv("BOOTSTRAP_ADMIN_EMAIL", "").strip().lower()
    if not email:
        return
    with Session.begin() as db:
        user = db.scalar(select(User).where(User.email == email))
        if user and user.active and not user.admin:
            user.admin = True
            db.add(
                Audit(
                    actor="host env bootstrap",
                    action=f"Granted admin to user #{user.id}",
                )
            )


@asynccontextmanager
async def lifespan(app):
    init()
    bootstrap_admin()
    stop = threading.Event()
    if os.getenv("WORKERS", "1") == "1":
        for name in (
            "sync",
            "documents",
            "telegram",
            "notifications",
            "reminders",
            "scout",
            "briefings",
        ):
            threading.Thread(target=worker.loop, args=(stop, name), daemon=True).start()
    yield
    stop.set()
    worker.run_now.set()
    worker.read_documents.set()


app = FastAPI(lifespan=lifespan, docs_url=None, redoc_url=None, openapi_url=None)
limiter = defaultdict(deque)
mutex = threading.Lock()


def limit(key, n, period=60):
    with mutex:
        q = limiter[key]
        while q and q[0] <= now() - period:
            q.popleft()
        if len(q) >= n:
            raise HTTPException(429, "Please wait before trying again.")
        q.append(now())


@app.middleware("http")
async def protect(req: Request, call_next):
    if req.url.path == "/health" and req.method in ("GET", "HEAD"):
        res = await call_next(req)
        res.headers["Cache-Control"] = "no-store"
        res.headers["X-Content-Type-Options"] = "nosniff"
        return res
    origin = req.headers.get("origin")
    allowed = {PUBLIC}
    if not SECURE:
        allowed.update(
            f"http://{h}:{port}"
            for h in ("localhost", "127.0.0.1")
            for port in (8765, 5173)
        )
    if req.headers.get("host") not in {urlsplit(x).netloc for x in allowed}:
        return JSONResponse({"detail": "Unexpected host"}, status_code=400)
    if req.method not in ("HEAD", "GET", "OPTIONS") and (
        (origin and origin not in allowed) or req.headers.get("x-jobwatch") != "1"
    ):
        return JSONResponse({"detail": "Invalid request origin"}, status_code=403)
    res = await call_next(req)
    if req.url.path.startswith("/api"):
        res.headers["Cache-Control"] = "no-store"
    res.headers["Content-Security-Policy"] = (
        "default-src 'self'; style-src 'self' 'unsafe-inline'; frame-ancestors 'none'; base-uri 'none'; object-src 'none'"
    )
    res.headers["Referrer-Policy"] = "no-referrer"
    res.headers["X-Content-Type-Options"] = "nosniff"
    return res


def database():
    with Session() as db:
        yield db


DB = Depends(database)


@app.api_route("/health", methods=["GET", "HEAD"])
def health(db=DB):
    db.execute(text("SELECT 1"))
    return {
        "ok": True,
        "service": "jobwatch-bd",
        "semantic": enrichment.semantic_enabled(),
        "ai_gateway": gateway.provider(),
        "search_provider": search_providers.configured()[1],
    }


def current(req: Request, db=DB):
    t = db.get(Token, messaging.digest(req.cookies.get(COOKIE, "")))
    if t and t.kind == "session" and t.expires > now():
        u = db.get(User, t.user_id)
        if u and u.active:
            return u
    return None


OPTIONAL = Depends(current)


def member(u=OPTIONAL):
    if not u:
        raise HTTPException(401, "Please sign in.")
    return u


AUTH = Depends(member)


def owner(u=AUTH):
    if not u.admin:
        raise HTTPException(403, "Admin only.")
    return u


ADMIN = Depends(owner)


class Credentials(BaseModel):
    email: EmailStr
    password: str = Field(min_length=10, max_length=128)
    name: str = Field(default="", max_length=70)


@app.post("/api/auth/{mode}")
def auth(
    mode: Literal["signup", "login"],
    data: Credentials,
    req: Request,
    res: Response,
    db=DB,
):
    limit(("account", req.client.host), 15)
    address = str(data.email).lower()
    u = db.scalar(select(User).where(User.email == address))
    if mode == "signup":
        if not data.name.strip():
            raise HTTPException(400, "Please enter your name.")
        if u:
            raise HTTPException(409, "Account already registered. Sign in instead.")
        u = User(
            email=address, name=data.name.strip(), password=hasher.hash(data.password)
        )
        db.add(u)
        try:
            db.flush()
        except IntegrityError:
            raise HTTPException(409, "Already registered.")
    else:
        try:
            hasher.verify(u.password if u else blank, data.password)
        except VerificationError:
            raise HTTPException(401, "Incorrect email or password.")
        if not u or not u.active:
            raise HTTPException(403, "Account not available.")
    age = 86400 * 14
    raw = messaging.secret(db, u, "session", age)
    db.commit()
    res.set_cookie(
        COOKIE, raw, max_age=age, httponly=True, secure=SECURE, samesite="lax"
    )
    return {"ok": True}


@app.post("/api/logout")
def logout(req: Request, res: Response, db=DB):
    db.execute(
        delete(Token).where(
            Token.digest == messaging.digest(req.cookies.get(COOKIE, "")),
            Token.kind == "session",
        )
    )
    db.commit()
    res.delete_cookie(COOKIE, secure=SECURE, httponly=True)
    return {"ok": True}


class Profile(BaseModel):
    sector: Literal["all", "govt", "private"]
    subjects: list[str] = Field(default_factory=list, max_length=50)
    grade: int = Field(ge=0, le=20)
    location: str = Field(max_length=80)
    keywords: list[str] = Field(max_length=20)
    alerts: bool
    degree: str = Field(default="", max_length=100)
    cgpa: float | None = Field(default=None, ge=0, le=4)
    experience: int | None = Field(default=None, ge=0, le=80)
    review_alerts: bool = False
    goal_prompt: str = Field(default="", max_length=500)
    auto_remind: bool = False
    briefing_mode: Literal["off", "daily", "weekly"] = "off"
    briefing_hour: int = Field(default=9, ge=0, le=23)


@app.put("/api/profile")
def profile(p: Profile, u=AUTH, db=DB):
    if any(len(s) > 70 or "," in s or not s.strip() for s in p.subjects) or any(
        len(w) > 70 for w in p.keywords
    ):
        raise HTTPException(400, "Invalid subject or keyword.")
    plan = db.get(Plan, effective(u))
    if p.auto_remind and (not plan or not plan.auto_reminders):
        raise HTTPException(403, "Pro plan required for automatic deadline reminders.")
    if p.briefing_mode != "off" and (not plan or not plan.briefings):
        raise HTTPException(403, "Pro plan required for smart briefings.")
    p.subjects = list(dict.fromkeys(s.strip() for s in p.subjects))
    p.keywords = [w.strip() for w in p.keywords if w.strip()]
    p.degree = p.degree.strip()
    p.location = p.location.strip()
    p.goal_prompt = p.goal_prompt.strip()
    u.profile = p.model_dump()
    with worker.matching_lock:
        worker.alert_matches(db, u, worker.open_jobs(db, u.id), initial=True)
        if p.auto_remind:
            companion.sync_user_auto_reminders(db, u)
        db.commit()
    return {"ok": True}


def valid_job(db, jid, user_id=None):
    j = db.get(Job, jid)
    if (
        not j
        or j.deadline < today()
        or (j.closes and j.closes <= now())
        or (j.scope != "public" and j.owner_id != user_id)
    ):
        raise HTTPException(404, "Job is closed or unavailable.")
    return j


@app.post("/api/save/{jid}")
def save(jid: str, u=AUTH, db=DB):
    key = (u.id, jid)
    saved = db.get(Saved, key)
    if saved:
        db.delete(saved)
        companion.cancel_auto_reminders(db, u.id, jid)
    else:
        job = valid_job(db, jid, u.id)
        db.add(Saved(user_id=u.id, job_id=jid, status="saved", note="", updated=now()))
        db.flush()
        companion.arm_auto_reminders(db, u, job)
    db.commit()
    return {"ok": True}


class SavedStatusUpdate(BaseModel):
    status: Literal["saved", "preparing", "applied", "interview", "dismissed"]
    note: str | None = Field(default=None, max_length=500)


@app.put("/api/saved/{jid}")
def update_saved(jid: str, data: SavedStatusUpdate, u=AUTH, db=DB):
    job = valid_job(db, jid, u.id)
    res = companion.set_saved_status(db, u, job, data.status, note=data.note)
    db.commit()
    return {"ok": True, **res}


class Schedule(BaseModel):
    job_id: str
    days: int | None = Field(default=None, ge=0, le=90)
    due: int | None = Field(default=None, ge=0, le=4102444800)


@app.post("/api/reminders")
def schedule(data: Schedule, u=AUTH, db=DB):
    job = valid_job(db, data.job_id, u.id)
    due = worker.before_day(job, data.days) if data.days is not None else data.due
    if (
        not due
        or due <= now()
        or datetime.fromtimestamp(due, DH).date().isoformat() > job.deadline
        or (job.closes and due >= job.closes)
    ):
        raise HTTPException(400, "Choose a future time before the deadline (Dhaka).")
    db.execute(update(User).where(User.id == u.id).values(version=User.version + 1))
    plan = db.get(Plan, effective(u))
    count = db.scalar(
        select(func.count(Reminder.id)).where(
            Reminder.user_id == u.id, Reminder.status == "pending"
        )
    )
    if plan.reminder_limit and count >= plan.reminder_limit:
        raise HTTPException(403, "Your plan's active reminder limit has been reached.")
    db.add(Reminder(user_id=u.id, job_id=job.id, due=due, days_before=data.days))
    try:
        db.commit()
    except IntegrityError:
        raise HTTPException(409, "You already have this reminder.")
    return {"ok": True}


@app.delete("/api/reminders/{rid}")
def cancel(rid: int, u=AUTH, db=DB):
    result = db.execute(
        delete(Reminder).where(
            Reminder.id == rid, Reminder.user_id == u.id, Reminder.status == "pending"
        )
    )
    if not result.rowcount:
        raise HTTPException(404, "No pending reminder.")
    db.commit()
    return {"ok": True}


@app.post("/api/read")
def read(u=AUTH, db=DB):
    db.execute(update(Notice).where(Notice.user_id == u.id).values(seen=True))
    db.commit()
    return {"ok": True}


class Toggle(BaseModel):
    enabled: bool


@app.post("/api/channels/{channel}")
def channel_settings(
    channel: Literal["email", "telegram"], data: Toggle, u=AUTH, db=DB
):
    plan = db.get(Plan, effective(u))
    if data.enabled and (
        not messaging.configured()[channel] or not getattr(plan, channel)
    ):
        raise HTTPException(400, "The channel requires server setup and plan access.")
    if not data.enabled:
        if channel == "email":
            u.mail_on = False
        else:
            u.tg_on = False
            u.tg_chat = None
        db.execute(delete(Token).where(Token.user_id == u.id, Token.kind == channel))
    elif channel == "telegram":
        limit(("connect", u.id), 6)
        token = messaging.secret(db, u, channel)
        db.commit()
        return {
            "connect": f"https://t.me/{os.environ['TELEGRAM_BOT_NAME']}?start={token}"
        }
    elif u.verified:
        u.mail_on = True
    else:
        limit(("verify", u.id), 3, 600)
        limit(("verify-global", u.email), 5, 3600)
        code = messaging.secret(db, u, channel)
        try:
            messaging.mail(
                u.email,
                "JobWatch BD · Verify alerts",
                f"Paste this code into your signed-in JobWatch BD account within 15 minutes:\n{code}",
            )
        except (OSError, ValueError, KeyError, RuntimeError):
            raise HTTPException(503, "Could not send verification email.")
        db.commit()
        return {"verify": True}
    db.commit()
    return {"ok": True}


class Code(BaseModel):
    code: str = Field(max_length=100)


@app.post("/api/verify")
def verify(data: Code, u=AUTH, db=DB):
    limit(("check", u.id), 10)
    t = db.get(Token, messaging.digest(data.code.strip()))
    if not t or t.user_id != u.id or t.kind != "email" or t.expires <= now():
        raise HTTPException(400, "Invalid or expired verification code.")
    db.delete(t)
    u.verified = u.mail_on = True
    db.commit()
    return {"ok": True}


@app.post("/api/test")
def test_channel(u=AUTH, db=DB):
    limit(("test", u.id), 3, 600)
    messaging.notify(
        db,
        u,
        "test:" + secrets.token_hex(8),
        "test",
        "Test notification",
        "JobWatch BD · Your notification test was created.",
    )
    db.commit()
    return {"ok": True}


def plan_info(db):
    return [
        fields(
            p,
            "id reminder_limit email telegram agent_runs_per_day ai_watches_limit social_captures_per_day auto_reminders briefings",
        )
        for p in db.scalars(select(Plan).order_by(Plan.id))
    ]


def source_dict(s):
    out = fields(
        s,
        "name url count checked success error kind enabled sector interval_min config custom created_by",
    )
    out["config"] = out["config"] or {}
    return out


def sources(db):
    return [source_dict(s) for s in db.scalars(select(Source).order_by(Source.name))]


def watch_dict(w):
    out = fields(
        w,
        "id name prompt queries include_social cadence_hours enabled last_run next_run last_status last_found created",
    )
    out["queries"] = out["queries"] or []
    return out


def run_dict(r):
    return fields(
        r,
        "id watch_id user_id trigger status queries_used pages_read jobs_found error started finished",
    )


def serialize_job(j, u=None):
    return dict(
        **fields(
            j,
            "id title org sector grade info location source deadline closes url first_seen scope origin_kind trust raw_excerpt",
        ),
        pdf=(j.analysis.pdf if j.analysis else {}) or {},
        **assess(j, u.profile if u else {}),
    )


def user_quotas(db, u, watches_count=None):
    plan = db.get(Plan, effective(u))
    if watches_count is None:
        watches_count = (
            db.scalar(
                select(func.count(AgentWatch.id)).where(AgentWatch.user_id == u.id)
            )
            or 0
        )
    return {
        "agent_runs_used": agent_scout.runs_today(db, u.id),
        "agent_runs_limit": plan.agent_runs_per_day if plan else 0,
        "ai_watches_used": int(watches_count),
        "ai_watches_limit": plan.ai_watches_limit if plan else 0,
        "social_captures_used": social_capture.captures_today(db, u.id),
        "social_captures_limit": plan.social_captures_per_day if plan else 0,
        "auto_reminders": bool(plan.auto_reminders) if plan else False,
        "briefings": bool(plan.briefings) if plan else False,
    }


def inbox(db, u):
    notices = list(
        db.scalars(
            select(Notice)
            .where(Notice.user_id == u.id)
            .order_by(Notice.id.desc())
            .limit(250)
        )
    )
    routing = defaultdict(dict)
    if notices:
        for d in db.scalars(
            select(Delivery).where(Delivery.notice_id.in_([n.id for n in notices]))
        ):
            routing[d.notice_id][d.channel] = d.status
    return [
        dict(
            **fields(n, "id kind title body job_id seen created"),
            delivery=routing[n.id],
        )
        for n in notices
    ]


@app.get("/api/state")
def state(u=OPTIONAL, db=DB):
    jobs = worker.open_jobs(db, u.id if u else None)
    search_ok, search_prov = search_providers.configured()
    personal = {}
    if u:
        saved_rows = list(db.scalars(select(Saved).where(Saved.user_id == u.id)))
        watches = list(
            db.scalars(
                select(AgentWatch)
                .where(AgentWatch.user_id == u.id)
                .order_by(AgentWatch.id.desc())
            )
        )
        personal = {
            "user": {
                **fields(
                    u, "id name email admin profile verified mail_on tg_on pro_until"
                ),
                "plan": effective(u),
            },
            "saved": [s.job_id for s in saved_rows],
            "saved_meta": {
                s.job_id: {"status": s.status, "note": s.note, "updated": s.updated}
                for s in saved_rows
            },
            "reminders": [
                dict(
                    **fields(
                        r, "id job_id due days_before status origin nudge_stage"
                    ),
                    title=j.title,
                    org=j.org,
                )
                for r, j in db.execute(
                    select(Reminder, Job)
                    .join(Job)
                    .where(Reminder.user_id == u.id)
                    .order_by(Reminder.due)
                )
            ],
            "notices": inbox(db, u),
            "watches": [watch_dict(w) for w in watches],
            "quotas": user_quotas(db, u, len(watches)),
        }
    return dict(
        **personal,
        config={
            **messaging.configured(),
            "search": search_ok,
            "search_provider": search_prov,
        },
        subjects=list(GROUPS),
        plans=plan_info(db),
        sources=sources(db),
        syncing=worker.sync_lock.locked(),
        minutes=worker.MINUTES,
        ai={
            "gateway": gateway.provider(),
            "indexed": sum(bool(j.analysis and j.analysis.topics) for j in jobs),
        },
        jobs=[serialize_job(j, u) for j in jobs],
    )


class WatchCreate(BaseModel):
    name: str = Field(min_length=2, max_length=80)
    prompt: str = Field(min_length=5, max_length=500)
    queries: list[str] = Field(default_factory=list, max_length=3)
    include_social: bool = True
    cadence_hours: int = Field(default=12, ge=3, le=168)
    enabled: bool = True


class WatchUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=2, max_length=80)
    prompt: str | None = Field(default=None, min_length=5, max_length=500)
    queries: list[str] | None = Field(default=None, max_length=3)
    include_social: bool | None = None
    cadence_hours: int | None = Field(default=None, ge=3, le=168)
    enabled: bool | None = None


@app.get("/api/watches")
def list_watches(u=AUTH, db=DB):
    watches = list(
        db.scalars(
            select(AgentWatch)
            .where(AgentWatch.user_id == u.id)
            .order_by(AgentWatch.id.desc())
        )
    )
    runs = list(
        db.scalars(
            select(AgentRun)
            .where(AgentRun.user_id == u.id)
            .order_by(AgentRun.id.desc())
            .limit(20)
        )
    )
    search_ok, search_prov = search_providers.configured()
    return {
        "watches": [watch_dict(w) for w in watches],
        "runs": [run_dict(r) for r in runs],
        "quotas": user_quotas(db, u, len(watches)),
        "search_configured": search_ok,
        "search_provider": search_prov,
    }


@app.post("/api/watches")
def create_watch(data: WatchCreate, u=AUTH, db=DB):
    clean_name = data.name.strip()
    clean_prompt = data.prompt.strip()
    if len(clean_name) < 2 or len(clean_prompt) < 5:
        raise HTTPException(
            400, "Watch name (min 2 chars) and career goal prompt (min 5 chars) are required."
        )
    plan = db.get(Plan, effective(u))
    if not plan or plan.ai_watches_limit <= 0:
        raise HTTPException(403, "Pro plan required for AI Job Watches.")
    current_count = (
        db.scalar(select(func.count(AgentWatch.id)).where(AgentWatch.user_id == u.id))
        or 0
    )
    if current_count >= plan.ai_watches_limit:
        raise HTTPException(403, "Your plan's AI watch limit has been reached.")
    clean_queries = [" ".join(q.split())[:180] for q in data.queries if q.strip()][:3]
    w = AgentWatch(
        user_id=u.id,
        name=clean_name,
        prompt=clean_prompt,
        queries=clean_queries,
        include_social=data.include_social,
        cadence_hours=data.cadence_hours,
        enabled=data.enabled,
        next_run=now(),
    )
    db.add(w)
    db.commit()
    return {"ok": True, "watch": watch_dict(w)}


@app.put("/api/watches/{wid}")
def update_watch(wid: int, data: WatchUpdate, u=AUTH, db=DB):
    w = db.get(AgentWatch, wid)
    if not w or w.user_id != u.id:
        raise HTTPException(404, "AI watch not found.")
    if data.name is not None:
        clean_name = data.name.strip()
        if len(clean_name) < 2:
            raise HTTPException(400, "Watch name must be at least 2 characters.")
        w.name = clean_name
    if data.prompt is not None:
        clean_prompt = data.prompt.strip()
        if len(clean_prompt) < 5:
            raise HTTPException(400, "Watch goal prompt must be at least 5 characters.")
        w.prompt = clean_prompt
    if data.queries is not None:
        w.queries = [" ".join(q.split())[:180] for q in data.queries if q.strip()][:3]
    if data.include_social is not None:
        w.include_social = data.include_social
    if data.cadence_hours is not None:
        w.cadence_hours = data.cadence_hours
    if data.enabled is not None:
        w.enabled = data.enabled
    db.commit()
    return {"ok": True, "watch": watch_dict(w)}


@app.delete("/api/watches/{wid}")
def delete_watch(wid: int, u=AUTH, db=DB):
    w = db.get(AgentWatch, wid)
    if not w or w.user_id != u.id:
        raise HTTPException(404, "AI watch not found.")
    db.execute(
        update(AgentRun).where(AgentRun.watch_id == wid).values(watch_id=None)
    )
    db.delete(w)
    db.commit()
    return {"ok": True}


@app.post("/api/watches/{wid}/run")
def run_watch_now(wid: int, u=AUTH):
    limit(("watch-run", u.id), 4, 60)
    with Session() as rdb:
        w = rdb.get(AgentWatch, wid)
        if not w or w.user_id != u.id:
            raise HTTPException(404, "AI watch not found.")
    try:
        run, watch = agent_scout.run_watch(wid, trigger="manual")
    except LookupError:
        raise HTTPException(404, "AI watch not found.")
    except agent_scout.QuotaExceeded as exc:
        raise HTTPException(403, str(exc))
    except search_providers.SearchNotConfigured as exc:
        raise HTTPException(400, str(exc))
    except search_providers.BudgetExceeded as exc:
        raise HTTPException(429, str(exc))
    return {"ok": True, "run": run_dict(run), "watch": watch_dict(watch)}


class CaptureInput(BaseModel):
    text: str = Field(default="", max_length=12000)
    url: str = Field(default="", max_length=2000)
    image_base64: str | None = Field(default=None, max_length=9_500_000)
    title: str | None = Field(default=None, max_length=240)
    org: str | None = Field(default=None, max_length=240)
    sector: Literal["govt", "private"] | None = None
    deadline: str | None = Field(default=None, max_length=20)
    location: str | None = Field(default=None, max_length=140)
    auto_remind: bool = False
    submit_public: bool = False


@app.post("/api/capture")
def capture_post(data: CaptureInput, u=AUTH, db=DB):
    limit(("capture", u.id), 10, 60)
    img_bytes = None
    if data.image_base64:
        raw_b64 = data.image_base64.strip()
        if "," in raw_b64 and raw_b64[:40].lower().startswith("data:"):
            raw_b64 = raw_b64.split(",", 1)[1]
        if len(raw_b64) > 9 * 1024 * 1024:
            raise HTTPException(400, "Image exceeds 6 MiB limit.")
        try:
            img_bytes = base64.b64decode(raw_b64, validate=True)
        except (binascii.Error, ValueError):
            raise HTTPException(400, "Invalid base64 image payload.")
    overrides = {
        k: v
        for k, v in {
            "title": data.title,
            "org": data.org,
            "sector": data.sector,
            "deadline": data.deadline,
            "location": data.location,
        }.items()
        if v is not None
    }
    try:
        res = social_capture.capture(
            db,
            u,
            text=data.text,
            url=data.url,
            image_bytes=img_bytes,
            overrides=overrides,
            auto_remind=data.auto_remind,
            submit_public=data.submit_public,
        )
    except social_capture.QuotaExceeded as exc:
        raise HTTPException(403, str(exc))
    except social_capture.LoginWallError as exc:
        raise HTTPException(422, str(exc))
    except (net_guard.UnsafeURL, ValueError) as exc:
        raise HTTPException(400, str(exc))
    db.commit()
    return {
        "ok": True,
        "job": serialize_job(res["job"], u),
        "warnings": res["warnings"],
        "auto_reminders_armed": res["auto_reminders_armed"],
        "submission_id": res["submission_id"],
    }


@app.delete("/api/jobs/{jid}")
def delete_personal_job(jid: str, u=AUTH, db=DB):
    j = db.get(Job, jid)
    if not j or j.scope != "personal" or j.owner_id != u.id:
        raise HTTPException(404, "Personal job not found.")
    db.execute(update(Notice).where(Notice.job_id == jid).values(job_id=None))
    db.execute(delete(Reminder).where(Reminder.job_id == jid))
    db.execute(delete(Saved).where(Saved.job_id == jid))
    db.execute(delete(SocialSubmission).where(SocialSubmission.job_id == jid))
    db.delete(j)
    db.commit()
    return {"ok": True}


@app.post("/api/briefing/now")
def briefing_now(u=AUTH, db=DB):
    plan = db.get(Plan, effective(u))
    if not plan or not plan.briefings:
        raise HTTPException(403, "Pro plan required for smart briefings.")
    limit(("briefing", u.id), 3, 300)
    pkey = companion.current_period_key("daily")
    sent = companion.send_briefing(db, u, pkey, force=True)
    db.commit()
    return {"ok": True, "sent": sent}


@app.get("/api/admin")
def control(u=ADMIN, db=DB):
    users = [
        dict(
            **fields(v, "id email name created admin active pro_until"),
            plan=effective(v),
        )
        for v in db.scalars(select(User).order_by(User.id.desc()))
    ]
    sub_rows = list(
        db.execute(
            select(SocialSubmission, Job, User)
            .join(Job, SocialSubmission.job_id == Job.id)
            .join(User, SocialSubmission.user_id == User.id)
            .order_by(SocialSubmission.id.desc())
            .limit(50)
        )
    )
    submissions = [
        {
            **fields(sub, "id user_id job_id status reviewed_by reviewed_at created"),
            "user_email": usr.email,
            "title": job.title,
            "org": job.org,
            "sector": job.sector,
            "deadline": job.deadline,
            "url": job.url,
            "location": job.location,
            "info": job.info,
            "raw_excerpt": job.raw_excerpt,
        }
        for sub, job, usr in sub_rows
    ]
    search_ok, search_prov = search_providers.configured()
    active_watches = (
        db.scalar(select(func.count(AgentWatch.id)).where(AgentWatch.enabled.is_(True)))
        or 0
    )
    runs_today_total = (
        db.scalar(
            select(func.count(AgentRun.id)).where(
                AgentRun.started >= search_providers.dhaka_day_start(),
                AgentRun.status != "blocked",
            )
        )
        or 0
    )
    recent_runs = [
        run_dict(r)
        for r in db.scalars(select(AgentRun).order_by(AgentRun.id.desc()).limit(20))
    ]
    return {
        "users": users,
        "audit": [
            fields(a, "actor action created")
            for a in db.scalars(select(Audit).order_by(Audit.id.desc()).limit(30))
        ],
        "delivery": [
            {"channel": ch, "status": st, "count": n}
            for ch, st, n in db.execute(
                select(Delivery.channel, Delivery.status, func.count()).group_by(
                    Delivery.channel, Delivery.status
                )
            )
        ],
        "submissions": submissions,
        "scout_stats": {
            "provider": search_prov,
            "configured": search_ok,
            "queries_today": search_providers.queries_today(db),
            "runs_today": int(runs_today_total),
            "daily_budget": search_providers.daily_budget(),
            "active_watches": int(active_watches),
            "recent_runs": recent_runs,
        },
    }


class SourceCreate(BaseModel):
    name: str = Field(min_length=2, max_length=100)
    kind: Literal["rss", "sitemap", "ai_page", "search_query"]
    url: str = Field(default="", max_length=2000)
    sector: Literal["govt", "private"] = "private"
    interval_min: int = Field(default=60, ge=15, le=1440)
    enabled: bool = True
    config: dict = Field(default_factory=dict)


class SourceUpdate(BaseModel):
    url: str | None = Field(default=None, max_length=2000)
    kind: Literal["builtin", "rss", "sitemap", "ai_page", "search_query"] | None = None
    sector: Literal["govt", "private"] | None = None
    interval_min: int | None = Field(default=None, ge=15, le=1440)
    enabled: bool | None = None
    config: dict | None = None


class SourceTest(BaseModel):
    name: str = Field(default="Preview Source", max_length=100)
    kind: Literal["rss", "sitemap", "ai_page", "search_query"]
    url: str = Field(default="", max_length=2000)
    sector: Literal["govt", "private"] = "private"
    config: dict = Field(default_factory=dict)


def _validate_source_name(raw_name: str) -> str:
    clean_name = raw_name.strip()
    if len(clean_name) < 2:
        raise HTTPException(400, "Source name must be at least 2 characters.")
    if any(ch in "/\\" or ord(ch) < 32 for ch in clean_name):
        raise HTTPException(
            400, "Source name cannot contain slashes or control characters."
        )
    return clean_name


@app.post("/api/admin/sources/test")
def test_admin_source(data: SourceTest, u=ADMIN, db=DB):
    limit(("source-test", u.id), 10, 60)
    clean_url = data.url.strip()
    if data.kind != "search_query":
        try:
            net_guard.validate_public_url(clean_url)
        except net_guard.UnsafeURL as exc:
            raise HTTPException(400, str(exc))
    else:
        if not (data.config.get("query") or "").strip():
            raise HTTPException(400, "Search query source requires config.query.")
        if clean_url:
            try:
                net_guard.validate_public_url(clean_url)
            except net_guard.UnsafeURL as exc:
                raise HTTPException(400, str(exc))
    try:
        with net_guard.new_safe_client(
            timeout=15.0,
            user_agent="JobWatchBD/0.2 (source preview)",
        ) as client:
            rows, warnings = dynamic_sources.fetch_custom_source(
                client, data.model_dump(), db=db
            )
    except net_guard.UnsafeURL as exc:
        raise HTTPException(400, str(exc))
    except search_providers.SearchNotConfigured as exc:
        raise HTTPException(400, str(exc))
    except search_providers.BudgetExceeded as exc:
        raise HTTPException(429, str(exc))
    except (httpx.HTTPError, ValueError) as exc:
        raise HTTPException(400, f"Preview failed: {exc}")
    if data.kind == "search_query":
        db.commit()
    return {"ok": True, "items": rows[:10], "total": len(rows), "warnings": warnings}


@app.post("/api/admin/sources")
def create_admin_source(data: SourceCreate, u=ADMIN, db=DB):
    clean_name = _validate_source_name(data.name)
    if clean_name in FEEDS or db.get(Source, clean_name):
        raise HTTPException(409, "A source with that name already exists.")
    clean_url = data.url.strip()
    if data.kind == "search_query":
        if not (data.config.get("query") or "").strip():
            raise HTTPException(400, "Search query source requires config.query.")
        if clean_url:
            try:
                clean_url = net_guard.validate_public_url(clean_url)
            except net_guard.UnsafeURL as exc:
                raise HTTPException(400, str(exc))
    else:
        try:
            clean_url = net_guard.validate_public_url(clean_url)
        except net_guard.UnsafeURL as exc:
            raise HTTPException(400, str(exc))
    src = Source(
        name=clean_name,
        url=clean_url,
        kind=data.kind,
        sector=data.sector,
        interval_min=data.interval_min,
        enabled=data.enabled,
        config=data.config or {},
        custom=True,
        created_by=u.email,
    )
    db.add(src)
    db.add(
        Audit(
            actor=u.email,
            action=f"Created source {clean_name} ({data.kind})",
        )
    )
    db.commit()
    return {"ok": True, "source": source_dict(src)}


@app.put("/api/admin/sources/{name}")
def update_admin_source(name: str, data: SourceUpdate, u=ADMIN, db=DB):
    src = db.get(Source, name)
    if not src and name in FEEDS:
        src = Source(
            name=name,
            url=FEEDS[name][0],
            kind="builtin",
            custom=False,
            enabled=True,
        )
        db.add(src)
        db.flush()
    if not src:
        raise HTTPException(404, "Source not found.")
    if not src.custom:
        if data.url is not None or data.kind is not None:
            raise HTTPException(
                400, "Built-in source URL and kind cannot be changed; pause instead."
            )
    else:
        target_kind = data.kind or src.kind
        if data.kind is not None:
            if data.kind == "builtin":
                raise HTTPException(400, "Custom source cannot become builtin.")
            src.kind = data.kind
        if data.url is not None:
            clean_url = data.url.strip()
            if target_kind != "search_query" or clean_url:
                try:
                    clean_url = net_guard.validate_public_url(clean_url)
                except net_guard.UnsafeURL as exc:
                    raise HTTPException(400, str(exc))
            src.url = clean_url
        if data.sector is not None:
            src.sector = data.sector
        if data.config is not None:
            src.config = data.config
    if data.interval_min is not None:
        src.interval_min = data.interval_min
    if data.enabled is not None:
        src.enabled = data.enabled
    db.add(
        Audit(
            actor=u.email,
            action=f"Updated source {name} (enabled={src.enabled})",
        )
    )
    db.commit()
    return {"ok": True, "source": source_dict(src)}


@app.delete("/api/admin/sources/{name}")
def delete_admin_source(name: str, u=ADMIN, db=DB):
    src = db.get(Source, name)
    if name in FEEDS or (src and not src.custom):
        raise HTTPException(
            400, "Built-in sources cannot be deleted. Pause them instead."
        )
    if not src:
        raise HTTPException(404, "Source not found.")
    db.delete(src)
    db.add(Audit(actor=u.email, action=f"Deleted custom source {name}"))
    db.commit()
    return {"ok": True}


@app.post("/api/admin/submissions/{sid}/{decision}")
def review_submission(
    sid: int, decision: Literal["approve", "reject"], u=ADMIN, db=DB
):
    sub = db.get(SocialSubmission, sid)
    if not sub:
        raise HTTPException(404, "Submission not found.")
    if sub.status != "pending":
        raise HTTPException(409, "Submission has already been reviewed.")
    if decision == "approve":
        try:
            pub = social_capture.approve_submission(db, sub, u.email)
        except ValueError as exc:
            raise HTTPException(404, str(exc))
        db.add(
            Audit(
                actor=u.email,
                action=f"Approved submission #{sid} -> public job {pub.id}",
            )
        )
        db.commit()
        return {"ok": True, "status": "approved", "public_job_id": pub.id}
    sub.status = "rejected"
    sub.reviewed_by = u.email
    sub.reviewed_at = now()
    db.add(Audit(actor=u.email, action=f"Rejected submission #{sid}"))
    db.commit()
    return {"ok": True, "status": "rejected"}


class Access(BaseModel):
    plan: Literal["free", "pro"]
    days: int | None = Field(default=0, ge=0, le=3650)
    active: bool


@app.put("/api/admin/users/{uid}")
def edit_user(uid: int, data: Access, u=ADMIN, db=DB):
    other = db.get(User, uid)
    if not other or other.admin:
        raise HTTPException(403, "Admin accounts cannot be edited here.")
    if data.plan == "free":
        other.pro_until = None
    elif data.days is not None:
        other.pro_until = now() + data.days * 86400 if data.days else None
    elif effective(other) != "pro":
        raise HTTPException(400, "Select the Pro duration.")
    other.active, other.plan = data.active, data.plan
    if not other.active:
        db.execute(delete(Token).where(Token.user_id == uid))
    db.add(
        Audit(
            actor=u.email,
            action=f"User #{uid} · {data.plan}, {data.days}d, active={data.active}",
        )
    )
    db.commit()
    return {"ok": True}


class Options(BaseModel):
    reminder_limit: int = Field(ge=0, le=100000)
    email: bool
    telegram: bool
    agent_runs_per_day: int | None = Field(default=None, ge=0, le=500)
    ai_watches_limit: int | None = Field(default=None, ge=0, le=100)
    social_captures_per_day: int | None = Field(default=None, ge=0, le=500)
    auto_reminders: bool | None = None
    briefings: bool | None = None


@app.put("/api/admin/plans/{pid}")
def edit_plan(pid: Literal["free", "pro"], data: Options, u=ADMIN, db=DB):
    plan = db.get(Plan, pid)
    for k, v in data.model_dump().items():
        if v is not None:
            setattr(plan, k, v)
    db.add(Audit(actor=u.email, action=f"Updated {pid} · {data}"))
    db.commit()
    return {"ok": True}


@app.post("/api/admin/sync")
def sync(u=ADMIN, db=DB):
    limit(("sync", u.id), 1, 60)
    if worker.sync_lock.locked():
        raise HTTPException(409, "A scan is already running.")
    db.add(Audit(actor=u.email, action="Requested sync"))
    db.commit()
    worker.run_now.set()
    return {"ok": True}


if (ROOT / "web/dist").is_dir():
    app.mount("/", StaticFiles(directory=ROOT / "web/dist", html=True))
