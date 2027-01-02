import asyncio
import base64
import binascii
import hashlib
import hmac
import json
import os
import re
import secrets
import threading
from collections import OrderedDict, defaultdict, deque
from contextlib import asynccontextmanager
from datetime import date, datetime, timedelta
from types import SimpleNamespace
from typing import Literal
from urllib.parse import urlencode, urlsplit

import httpx
from argon2 import PasswordHasher
from argon2.exceptions import VerificationError
from fastapi import BackgroundTasks, Depends, FastAPI, HTTPException, Request, Response
from fastapi.responses import (
    JSONResponse,
    PlainTextResponse,
    RedirectResponse,
    StreamingResponse,
)
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel, EmailStr, Field
from sqlalchemy import delete, func, or_, select, text, update
from sqlalchemy.exc import IntegrityError

from . import (
    agent_scout,
    bandit_poller,
    career_ai,
    companion,
    dedup,
    dynamic_sources,
    enrichment,
    gateway,
    live_bus,
    liveness,
    messaging,
    net_guard,
    public_api,
    push_bridges,
    radar,
    scam_guard,
    search_providers,
    social_capture,
    sponsorship,
    structured_jobs,
    traffic,
    vector_rag,
    worker,
)
from .db import (
    ROOT,
    AgentRun,
    AgentWatch,
    Analysis,
    Audit,
    CaptureEvent,
    Delivery,
    EmployerSubmission,
    ITCompany,
    Job,
    JobVector,
    Notice,
    Plan,
    PushSubscription,
    RadarTopic,
    Reminder,
    Saved,
    Session,
    SocialSubmission,
    Source,
    Token,
    User,
    effective,
    fields,
    has_pgvector,
    init,
    now,
)
from .matching import GROUPS, assess, job_categories
from .sources import DH, FEEDS, record, today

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
    worker.bootstrap_live_engine()
    stop = threading.Event()
    if os.getenv("WORKERS", "1") == "1":
        for name in (
            "sync",
            "custom_sources",
            "documents",
            "telegram",
            "notifications",
            "reminders",
            "scout",
            "radar",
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

    is_public_v1 = req.url.path.startswith("/api/v1/")
    is_public_mcp = req.url.path == "/api/v1/mcp"
    if is_public_v1 and req.method == "OPTIONS":
        return Response(
            status_code=204,
            headers={
                "Access-Control-Allow-Origin": "*",
                "Access-Control-Allow-Methods": "GET, POST, OPTIONS",
                "Access-Control-Allow-Headers": "Content-Type, Accept, Mcp-Session-Id",
            },
        )

    is_ext_capture = bool(
        req.url.path == "/api/capture"
        and origin
        and origin.startswith(("chrome-extension://", "moz-extension://"))
    )
    if is_ext_capture and req.method == "OPTIONS":
        return Response(
            status_code=204,
            headers={
                "Access-Control-Allow-Origin": origin,
                "Access-Control-Allow-Headers": "Content-Type, Authorization, X-JobWatch",
                "Access-Control-Allow-Methods": "POST, OPTIONS",
                "Vary": "Origin",
            },
        )

    is_hmac_webhook = bool(
        req.method == "POST"
        and not origin
        and (
            (
                req.url.path == "/api/webhooks/ingest"
                and bool(
                    req.headers.get("x-jobwatch-signature")
                    or req.headers.get("x-jobwatch-secret")
                )
            )
            or (
                req.url.path == "/api/webhooks/exa"
                and bool(req.headers.get("exa-signature"))
            )
            or (
                req.url.path == "/api/webhooks/websub"
                and bool(
                    req.headers.get("x-hub-signature-256")
                    or req.headers.get("x-hub-signature")
                )
            )
        )
    )
    if (
        req.method not in ("HEAD", "GET", "OPTIONS")
        and not is_hmac_webhook
        and not is_public_mcp
    ):
        if is_ext_capture:
            auth_hdr = (req.headers.get("authorization") or "").strip()
            if req.headers.get("x-jobwatch") != "1" or not auth_hdr.startswith("Bearer "):
                return JSONResponse({"detail": "Invalid extension request"}, status_code=403)
        elif (origin and origin not in allowed) or req.headers.get("x-jobwatch") != "1":
            return JSONResponse({"detail": "Invalid request origin"}, status_code=403)

    res = await call_next(req)
    if is_ext_capture:
        res.headers["Access-Control-Allow-Origin"] = origin
        res.headers["Vary"] = "Origin"
    elif is_public_v1:
        res.headers["Access-Control-Allow-Origin"] = "*"
    if (
        req.url.path.startswith("/api")
        and req.url.path != "/api/stream"
        and not (is_public_v1 and "cache-control" in res.headers)
    ):
        res.headers["Cache-Control"] = "no-store"
    res.headers["Content-Security-Policy"] = (
        "default-src 'self'; img-src 'self' data:; style-src 'self' 'unsafe-inline'; frame-ancestors 'none'; base-uri 'none'; object-src 'none'"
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
        "revision": os.getenv("RENDER_GIT_COMMIT", "")[:12],
        "workers": os.getenv("WORKERS", "1") == "1",
        "channels": messaging.configured(),
        "email_transport": messaging.email_transport(),
        "semantic": enrichment.semantic_enabled(),
        "ai_gateway": gateway.provider(),
        "search_provider": search_providers.configured()[1],
    }


def current(req: Request, db=DB):
    raw = req.cookies.get(COOKIE)
    if not raw:
        return None
    t = db.get(Token, messaging.digest(raw))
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


class ForgotInput(BaseModel):
    email: EmailStr


class ResetInput(BaseModel):
    token: str = Field(min_length=10, max_length=200)
    password: str = Field(min_length=10, max_length=128)


OAUTH_COOKIE = "__Host-jobwatch_oauth" if SECURE else "jobwatch_oauth"


def _google_configured() -> bool:
    return bool(
        (os.getenv("GOOGLE_CLIENT_ID") or "").strip()
        and (os.getenv("GOOGLE_CLIENT_SECRET") or "").strip()
    )


def _oauth_client() -> httpx.Client:
    return httpx.Client(trust_env=False, follow_redirects=False, timeout=15.0)


@app.post("/api/auth/forgot")
def forgot_password(data: ForgotInput, req: Request, db=DB):
    address = str(data.email).lower()
    limit(("forgot-ip", req.client.host), 5, 600)
    limit(("forgot-email", address), 3, 3600)
    u = db.scalar(select(User).where(User.email == address))
    if u and u.active and messaging.configured()["email"]:
        raw = messaging.secret(db, u, "reset", lifetime=1800)
        db.commit()
        reset_link = f"{PUBLIC}/#reset?token={raw}"
        try:
            messaging.mail(
                u.email,
                "JobWatch BD · Password reset",
                f"Reset your JobWatch BD password within 30 minutes:\n{reset_link}\n\n"
                "If you did not request this, you can safely ignore this message.",
            )
        except Exception as exc:  # noqa: BLE001 - never leak account existence or SMTP errors
            worker.log.warning("Password reset mail failed: %s", type(exc).__name__)
    return {"ok": True}


@app.post("/api/auth/reset")
def reset_password(data: ResetInput, req: Request, db=DB):
    limit(("reset-ip", req.client.host), 10, 600)
    tok = db.get(Token, messaging.digest(data.token.strip()))
    if not tok or tok.kind != "reset" or tok.expires <= now():
        raise HTTPException(400, "Invalid or expired password reset token.")
    u = db.get(User, tok.user_id)
    if not u or not u.active:
        raise HTTPException(400, "Account not available.")
    u.password = hasher.hash(data.password)
    db.delete(tok)
    db.execute(
        delete(Token).where(Token.user_id == u.id, Token.kind == "session")
    )
    db.commit()
    return {"ok": True}


@app.get("/api/auth/google")
def google_auth_start(req: Request):
    limit(("oauth-start", req.client.host), 20, 600)
    if not _google_configured():
        raise HTTPException(503, "Google Sign-In is not configured on this server.")
    state_val = secrets.token_urlsafe(24)
    verifier = secrets.token_urlsafe(48)
    challenge = (
        base64.urlsafe_b64encode(hashlib.sha256(verifier.encode("ascii")).digest())
        .rstrip(b"=")
        .decode("ascii")
    )
    params = urlencode(
        {
            "client_id": os.environ["GOOGLE_CLIENT_ID"].strip(),
            "redirect_uri": f"{PUBLIC}/api/auth/google/callback",
            "response_type": "code",
            "scope": "openid email profile",
            "state": state_val,
            "code_challenge": challenge,
            "code_challenge_method": "S256",
            "prompt": "select_account",
        }
    )
    res = RedirectResponse(
        f"https://accounts.google.com/o/oauth2/v2/auth?{params}", status_code=302
    )
    res.set_cookie(
        OAUTH_COOKIE,
        f"{state_val}:{verifier}",
        max_age=600,
        httponly=True,
        secure=SECURE,
        samesite="lax",
    )
    return res


@app.get("/api/auth/google/callback")
def google_auth_callback(
    req: Request,
    code: str | None = None,
    state: str | None = None,
    error: str | None = None,
    db=DB,
):
    limit(("oauth-cb", req.client.host), 20, 600)

    def _fail():
        r = RedirectResponse("/?auth_error=1#explore", status_code=302)
        r.delete_cookie(OAUTH_COOKIE, secure=SECURE, httponly=True)
        return r

    if not _google_configured() or error or not code or not state:
        return _fail()

    raw_cookie = req.cookies.get(OAUTH_COOKIE, "")
    stored_state, sep, verifier = raw_cookie.partition(":")
    if not sep or not stored_state or not verifier or not hmac.compare_digest(
        state, stored_state
    ):
        return _fail()

    try:
        with _oauth_client() as client:
            tok_resp = client.post(
                "https://oauth2.googleapis.com/token",
                data={
                    "client_id": os.environ["GOOGLE_CLIENT_ID"].strip(),
                    "client_secret": os.environ["GOOGLE_CLIENT_SECRET"].strip(),
                    "code": code,
                    "code_verifier": verifier,
                    "grant_type": "authorization_code",
                    "redirect_uri": f"{PUBLIC}/api/auth/google/callback",
                },
            )
            tok_resp.raise_for_status()
            access_token = tok_resp.json().get("access_token")
            if not access_token:
                return _fail()
            info_resp = client.get(
                "https://openidconnect.googleapis.com/v1/userinfo",
                headers={"Authorization": f"Bearer {access_token}"},
            )
            info_resp.raise_for_status()
            info = info_resp.json()
    except Exception:  # noqa: BLE001
        return _fail()

    email = str(info.get("email") or "").strip().lower()
    if not email or info.get("email_verified") is not True:
        return _fail()

    u = db.scalar(select(User).where(User.email == email))
    if u:
        if not u.active:
            return _fail()
        if not u.verified:
            # Neutralize pre-hijacked unverified local account passwords & sessions
            u.password = hasher.hash(secrets.token_urlsafe(32))
            db.execute(
                delete(Token).where(Token.user_id == u.id, Token.kind == "session")
            )
        u.verified = True
    else:
        display_name = (str(info.get("name") or "").strip() or email.split("@")[0])[:70]
        u = User(
            email=email,
            name=display_name,
            password=hasher.hash(secrets.token_urlsafe(32)),
            verified=True,
        )
        db.add(u)
        db.flush()

    age = 86400 * 14
    raw_session = messaging.secret(db, u, "session", age)
    db.commit()
    res = RedirectResponse("/#explore", status_code=302)
    res.set_cookie(
        COOKIE, raw_session, max_age=age, httponly=True, secure=SECURE, samesite="lax"
    )
    res.delete_cookie(OAUTH_COOKIE, secure=SECURE, httponly=True)
    return res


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
    birth_date: str = Field(default="", max_length=10)
    age_quota: Literal[
        "general", "freedom_fighter", "disabled", "departmental"
    ] = "general"
    skills: list[str] = Field(default_factory=list, max_length=30)


@app.put("/api/profile")
def profile(p: Profile, u=AUTH, db=DB):
    if (
        any(len(s) > 70 or "," in s or not s.strip() for s in p.subjects)
        or any(len(w) > 70 for w in p.keywords)
        or any(len(sk) > 50 for sk in p.skills)
    ):
        raise HTTPException(400, "Invalid subject, keyword, or skill.")
    bd = p.birth_date.strip()
    if bd:
        try:
            parsed_bd = date.fromisoformat(bd)
        except ValueError:
            raise HTTPException(400, "Birth date must be YYYY-MM-DD.")
        if parsed_bd < date(1940, 1, 1) or parsed_bd > date.fromisoformat(today()):
            raise HTTPException(400, "Birth date must be between 1940-01-01 and today.")
        bd = parsed_bd.isoformat()
    plan = db.get(Plan, effective(u))
    if p.auto_remind and (not plan or not plan.auto_reminders):
        raise HTTPException(403, "Pro plan required for automatic deadline reminders.")
    if p.briefing_mode != "off" and (not plan or not plan.briefings):
        raise HTTPException(403, "Pro plan required for smart briefings.")
    p.subjects = list(dict.fromkeys(s.strip() for s in p.subjects))
    p.keywords = [w.strip() for w in p.keywords if w.strip()]
    p.skills = list(dict.fromkeys(sk.strip() for sk in p.skills if sk.strip()))
    p.degree = p.degree.strip()
    p.location = p.location.strip()
    p.goal_prompt = p.goal_prompt.strip()
    p.birth_date = bd
    u.profile = p.model_dump()
    with worker.matching_lock:
        jobs = worker.open_jobs(db, u.id, compact=True) if p.alerts or p.auto_remind else []
        worker.alert_matches(db, u, jobs, initial=True)
        if p.auto_remind:
            companion.sync_user_auto_reminders(db, u, jobs=jobs)
        db.commit()
    vector_rag.sync_user_vector_async(u.id)
    return {"ok": True}


class CvUploadInput(BaseModel):
    pdf_base64: str = Field(min_length=16, max_length=6_000_000)


@app.post("/api/profile/parse-cv")
def parse_cv(data: CvUploadInput, u=AUTH):
    limit(("cv-parse", u.id), 5, 3600)
    raw_b64 = data.pdf_base64.strip()
    if "," in raw_b64 and raw_b64[:40].lower().startswith("data:"):
        raw_b64 = raw_b64.split(",", 1)[1]
    try:
        pdf_bytes = base64.b64decode(raw_b64, validate=True)
    except (binascii.Error, ValueError):
        raise HTTPException(400, "Invalid base64 PDF payload.")
    try:
        result = career_ai.parse_cv_pdf(pdf_bytes, user_name=u.name)
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    return {"ok": True, **result}


class CoverLetterInput(BaseModel):
    lang: Literal["bn", "en"] = "en"
    note: str = Field(default="", max_length=250)


@app.post("/api/jobs/{jid}/cover-letter")
def create_cover_letter(jid: str, data: CoverLetterInput, u=AUTH, db=DB):
    plan = db.get(Plan, effective(u))
    if not plan or not plan.briefings:
        raise HTTPException(403, "Pro plan required for AI cover letter drafting.")
    limit(("cover-letter", u.id), 10, 86400)
    job = valid_job(db, jid, u.id)
    draft = career_ai.draft_cover_letter(
        job, u.profile, lang=data.lang, note=data.note
    )
    return {"ok": True, **draft}


_qa_cache_lock = threading.Lock()
_qa_cache: OrderedDict[tuple, tuple[int, dict]] = OrderedDict()
_QA_CACHE_MAX = 256
_QA_CACHE_TTL = 600


class EligibilityQaInput(BaseModel):
    question: str = Field(default="", max_length=240)
    lang: Literal["bn", "en"] = "bn"


@app.post("/api/jobs/{jid}/eligibility-qa")
def job_eligibility_qa(jid: str, data: EligibilityQaInput, req: Request):
    raw_cookie = req.cookies.get(COOKIE, "")
    if not raw_cookie:
        raise HTTPException(401, "Please sign in.")
    with Session() as rdb:
        tok = rdb.get(Token, messaging.digest(raw_cookie))
        if not tok or tok.kind != "session" or tok.expires <= now():
            raise HTTPException(401, "Please sign in.")
        u = rdb.get(User, tok.user_id)
        if not u or not u.active:
            raise HTTPException(401, "Please sign in.")
        uid = u.id
        u_name = u.name or ""
        u_profile = dict(u.profile or {})

        limit(("eligibility-qa", uid), 15, 3600)

        job = rdb.get(Job, jid)
        if not job or (job.scope != "public" and job.owner_id != uid):
            raise HTTPException(404, "Job is unavailable.")
        is_open = job.deadline >= today() and (not job.closes or job.closes > now())
        if not is_open and not rdb.get(Saved, (uid, jid)):
            raise HTTPException(404, "Job is closed or unavailable.")

        analysis = job.analysis
        analysis_checked = int(analysis.checked or 0) if analysis else 0
        analysis_snap = (
            SimpleNamespace(
                pdf=dict(analysis.pdf or {}),
                topics=list(analysis.topics or []),
                checked=analysis_checked,
            )
            if analysis
            else None
        )
        job_snap = SimpleNamespace(
            id=job.id,
            title=job.title,
            org=job.org,
            sector=job.sector,
            grade=job.grade,
            location=job.location,
            deadline=job.deadline,
            closes=job.closes,
            info=job.info,
            raw_excerpt=job.raw_excerpt,
            analysis=analysis_snap,
        )

    profile_fp = hashlib.sha256(
        json.dumps(u_profile, sort_keys=True, ensure_ascii=False).encode("utf-8")
    ).hexdigest()[:16]
    q_norm = " ".join((data.question or "").strip().lower().split())[:240]
    cache_key = (uid, jid, analysis_checked, profile_fp, data.lang, q_norm)

    ts_now = now()
    with _qa_cache_lock:
        hit = _qa_cache.get(cache_key)
        if hit and (ts_now - hit[0]) < _QA_CACHE_TTL:
            _qa_cache.move_to_end(cache_key)
            return {**hit[1], "cached": True}

    result = career_ai.answer_eligibility(
        job_snap, u_profile, question=data.question, lang=data.lang, user_name=u_name
    )
    with _qa_cache_lock:
        _qa_cache[cache_key] = (now(), result)
        _qa_cache.move_to_end(cache_key)
        while len(_qa_cache) > _QA_CACHE_MAX:
            _qa_cache.popitem(last=False)
    return {**result, "cached": False}


class PushKeys(BaseModel):
    p256dh: str = Field(min_length=10, max_length=300)
    auth: str = Field(min_length=6, max_length=200)


class PushSubscribeInput(BaseModel):
    endpoint: str = Field(min_length=12, max_length=2000)
    keys: PushKeys


@app.post("/api/push/subscribe")
def subscribe_push(data: PushSubscribeInput, req: Request, u=AUTH, db=DB):
    limit(("push-sub", u.id), 20, 3600)
    plan = db.get(Plan, effective(u))
    if not messaging.configured()["push"] or not plan or not plan.push:
        raise HTTPException(
            400, "Web Push requires server VAPID setup and plan access."
        )
    try:
        clean_ep = net_guard.validate_public_url(data.endpoint)
    except net_guard.UnsafeURL as exc:
        raise HTTPException(400, str(exc))
    existing = db.scalar(
        select(PushSubscription).where(PushSubscription.endpoint == clean_ep)
    )
    ua = (req.headers.get("user-agent") or "")[:200]
    if existing:
        if existing.user_id != u.id:
            raise HTTPException(409, "Push endpoint belongs to another account.")
        existing.p256dh = data.keys.p256dh.strip()
        existing.auth = data.keys.auth.strip()
        existing.user_agent = ua
    else:
        current_count = (
            db.scalar(
                select(func.count(PushSubscription.id)).where(
                    PushSubscription.user_id == u.id
                )
            )
            or 0
        )
        if current_count >= 10:
            raise HTTPException(
                400,
                "Maximum of 10 push devices reached. Remove an old device first.",
            )
        db.add(
            PushSubscription(
                user_id=u.id,
                endpoint=clean_ep,
                p256dh=data.keys.p256dh.strip(),
                auth=data.keys.auth.strip(),
                user_agent=ua,
            )
        )
    u.push_on = True
    db.flush()
    count = (
        db.scalar(
            select(func.count(PushSubscription.id)).where(
                PushSubscription.user_id == u.id
            )
        )
        or 0
    )
    db.commit()
    return {"ok": True, "push_devices": int(count)}


@app.delete("/api/push/subscribe")
def unsubscribe_push(endpoint: str | None = None, u=AUTH, db=DB):
    if endpoint:
        db.execute(
            delete(PushSubscription).where(
                PushSubscription.user_id == u.id,
                PushSubscription.endpoint == endpoint.strip(),
            )
        )
    else:
        db.execute(
            delete(PushSubscription).where(PushSubscription.user_id == u.id)
        )
    remaining = (
        db.scalar(
            select(func.count(PushSubscription.id)).where(
                PushSubscription.user_id == u.id
            )
        )
        or 0
    )
    u.push_on = remaining > 0
    db.commit()
    return {"ok": True, "push_devices": int(remaining)}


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
        companion.cancel_exam_reminders(db, u.id, jid)
    else:
        job = valid_job(db, jid, u.id)
        db.add(Saved(user_id=u.id, job_id=jid, status="saved", note="", updated=now()))
        db.flush()
        companion.arm_auto_reminders(db, u, job)
    db.commit()
    return {"ok": True}


class SavedStatusUpdate(BaseModel):
    status: Literal[
        "saved", "preparing", "applied", "exam", "interview", "offer", "dismissed"
    ]
    note: str | None = Field(default=None, max_length=500)
    exam_date: str | None = Field(default=None, max_length=10)
    roll_no: str | None = Field(default=None, max_length=80)


@app.put("/api/saved/{jid}")
def update_saved(jid: str, data: SavedStatusUpdate, u=AUTH, db=DB):
    clean_exam: str | None = None
    if data.exam_date is not None:
        raw_ed = data.exam_date.strip()
        if raw_ed == "":
            clean_exam = ""
        else:
            if not re.fullmatch(r"\d{4}-\d{2}-\d{2}", raw_ed):
                raise HTTPException(400, "Exam date must be YYYY-MM-DD.")
            try:
                parsed_ed = date.fromisoformat(raw_ed)
            except ValueError:
                raise HTTPException(400, "Invalid exam calendar date.")
            min_allowed = date.fromisoformat(today()) - timedelta(days=1)
            max_allowed = date.fromisoformat(today()) + timedelta(days=1095)
            if parsed_ed < min_allowed:
                raise HTTPException(
                    400, "Exam date cannot be more than 1 day in the past."
                )
            if parsed_ed > max_allowed:
                raise HTTPException(
                    400, "Exam date cannot be more than 3 years in the future."
                )
            clean_exam = parsed_ed.isoformat()

    existing_saved = db.get(Saved, (u.id, jid))
    if existing_saved:
        job = db.get(Job, jid)
        if not job or (job.scope != "public" and job.owner_id != u.id):
            raise HTTPException(404, "Job is closed or unavailable.")
    else:
        job = valid_job(db, jid, u.id)

    res = companion.set_saved_status(
        db,
        u,
        job,
        data.status,
        note=data.note,
        exam_date=clean_exam,
        roll_no=data.roll_no,
    )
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
        except (OSError, ValueError, KeyError, RuntimeError, httpx.HTTPError):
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
            "id reminder_limit email telegram push agent_runs_per_day ai_watches_limit social_captures_per_day auto_reminders briefings",
        )
        for p in db.scalars(select(Plan).order_by(Plan.id))
    ]


def source_dict(s):
    out = fields(
        s,
        "name url count checked success error kind enabled sector interval_min config custom created_by",
    )
    raw_cfg = out["config"] or {}
    out.update(bandit_poller.bandit_summary(raw_cfg))
    out["config"] = {k: v for k, v in raw_cfg.items() if not k.startswith("_")}
    out["running"] = bool(s.lease_until and s.lease_until > now())
    out["resume_at"] = s.resume_at
    out["failures"] = (raw_cfg.get("_bandit") or {}).get("_fail_streak", 0)
    out["pagination"] = raw_cfg.get("_cursor")
    return out


def sources(db):
    # Company scans are paginated separately. Keep public /state independent of directory size.
    return [
        source_dict(s)
        for s in db.scalars(
            select(Source).where(Source.kind != "career").order_by(Source.name)
        )
    ]


@app.get("/api/admin/it-companies")
def it_companies(q: str = "", view: str = "all", page: int = 1, u=ADMIN, db=DB):
    query = select(ITCompany)
    term = q.strip()[:100]
    if term:
        query = query.where(
            ITCompany.name.icontains(term, autoescape=True)
            | ITCompany.website.icontains(term, autoescape=True)
        )
    if view == "linked":
        query = query.where(ITCompany.boards[0].as_string().is_not(None))
    elif view == "missing":
        query = query.where(ITCompany.boards[0].as_string().is_(None))
    elif view == "pending":
        query = query.where(ITCompany.status == "pending")
    elif view == "retry":
        retry = select(Source.config["_company"].as_string()).where(
            Source.kind == "career",
            or_(
                Source.error.is_not(None),
                Source.config["scan_status"]
                .as_string()
                .in_(["detail_retry", "pagination_retry", "needs_review"]),
            ),
        )
        query = query.where(
            or_(
                ~ITCompany.status.in_(
                    ["linked", "pending", "no_website", "no_link_found"]
                ),
                ITCompany.id.in_(retry),
            )
        )
    limit = 15
    total = db.scalar(select(func.count()).select_from(query.subquery()))
    companies = list(
        db.scalars(
            query.order_by(ITCompany.name, ITCompany.id)
            .limit(limit)
            .offset((max(1, min(page, 100000)) - 1) * limit)
        )
    )
    links = {link for c in companies for link in c.boards or []}
    sources_by_url = {}
    if links:
        variants = {url.rstrip("/") for url in links} | {
            url.rstrip("/") + "/" for url in links
        }
        for s in db.scalars(select(Source).where(Source.url.in_(variants))):
            sources_by_url[dedup.canonical_url(s.url)] = source_dict(s)
    return {
        "total": total,
        "limit": limit,
        "companies": [
            {
                "id": c.id,
                "name": c.name,
                "website": c.website,
                "status": c.status,
                "checked": c.checked,
                "boards": [
                    sources_by_url.get(dedup.canonical_url(url), {"url": url})
                    for url in c.boards or []
                ],
            }
            for c in companies
        ],
    }


class CompanyCareerLink(BaseModel):
    url: str = Field(min_length=8, max_length=1000)


@app.post("/api/admin/it-companies/{key}/links")
def add_company_link(key: str, data: CompanyCareerLink, u=ADMIN, db=DB):
    from . import it_careers, it_directory

    company = db.get(ITCompany, key, with_for_update=True)
    if company is None:
        raise HTTPException(404, "Company not found.")
    url = it_careers.clean_url(data.url)
    if not url or not data.url.strip().startswith("https://"):
        raise HTTPException(400, "Enter a public HTTPS career link.")
    if len(company.boards or []) >= 12:
        raise HTTPException(400, "Review existing links first.")
    # The crawler validates and pins DNS when it fetches the link. No request in this transaction.
    if any(
        it_directory.board_key(url) == it_directory.board_key(v)
        for v in company.boards or []
    ):
        raise HTTPException(409, "Already registered for this company.")
    company.boards = [*(company.boards or []), url]
    company.status = "linked"
    it_directory.register(db, [company])
    db.add(Audit(actor=u.email, action=f"Added career link for {company.id}"))
    db.commit()
    return {"ok": True}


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


def _compact_pdf(raw_pdf: dict | None) -> dict:
    if not raw_pdf:
        return {}
    out = {
        k: v
        for k, v in raw_pdf.items()
        if k not in ("version", "hash", "attachments")
    }
    quote = out.get("quote")
    if isinstance(quote, str) and len(quote) > 240:
        out["quote"] = quote[:239].rstrip() + "…"
    return out


def serialize_job(j, u=None, *, expired: bool = False, compact: bool = False):
    col_names = (
        "id title org sector grade info location source deadline closes url first_seen scope origin_kind trust trust_tier work_mode seniority salary_text"
        if compact
        else "id title org sector grade info location source deadline closes url first_seen scope origin_kind trust trust_tier raw_excerpt work_mode seniority salary_text"
    )
    raw_pdf = (j.analysis.pdf if j.analysis else {}) or {}
    out = dict(
        **fields(j, col_names),
        liveness=liveness.effective_liveness(j),
        categories=list(
            job_categories(
                j.title or "", j.org or "", j.info or "", j.source or ""
            )
        ),
        expired=expired,
        also_seen_on=list(j.also_seen_on or []),
        scam_flags=list(j.scam_flags or []),
        pdf=_compact_pdf(raw_pdf) if compact else raw_pdf,
        **assess(j, u.profile if u else {}),
    )
    return out


@app.get("/api/jobs/{jid}/detail")
def job_detail(jid: str, u=OPTIONAL, db=DB):
    j = db.get(Job, jid)
    if not j or (j.scope != "public" and (not u or j.owner_id != u.id)):
        raise HTTPException(404, "Job not found.")
    return {
        "id": j.id,
        "raw_excerpt": j.raw_excerpt,
        "pdf": (j.analysis.pdf if j.analysis else {}) or {},
    }


def radar_topic_dict(t):
    return fields(
        t,
        "id name query sector include_social cadence_hours enabled last_run next_run last_status last_found total_found created",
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


def _state_etag(db, u, cur_today: str, cur_ts: int) -> tuple[str, tuple]:
    """Compute a fast weak ETag + public jobs watermark using lightweight SQL aggregates."""
    pub_job_agg = tuple(
        db.execute(
            select(
                func.count(Job.id),
                func.max(Job.first_seen),
                func.max(Job.last_seen),
            ).where(
                Job.scope == "public",
                Job.liveness != "dead",
                Job.deadline >= cur_today,
                or_(Job.closes.is_(None), Job.closes > cur_ts),
            )
        ).one()
    )
    priv_job_agg = (
        tuple(
            db.execute(
                select(
                    func.count(Job.id),
                    func.max(Job.first_seen),
                    func.max(Job.last_seen),
                ).where(
                    Job.scope == "personal",
                    Job.owner_id == u.id,
                    Job.liveness != "dead",
                    Job.deadline >= cur_today,
                    or_(Job.closes.is_(None), Job.closes > cur_ts),
                )
            ).one()
        )
        if u
        else ()
    )
    src_agg = db.execute(
        select(
            func.count(Source.name),
            func.max(Source.checked),
            func.max(Source.success),
        )
    ).one()
    ana_agg = tuple(
        db.execute(
            select(func.count(Analysis.job_id), func.max(Analysis.checked))
        ).one()
    )
    pub_key = (cur_today, pub_job_agg, ana_agg)
    vec_cnt = int(db.scalar(select(func.count(JobVector.job_id))) or 0)
    audit_max = int(db.scalar(select(func.max(Audit.id))) or 0)
    msg_cfg = messaging.configured()
    search_ok, search_prov = search_providers.configured()
    parts: list = [
        cur_today,
        worker.sync_lock.locked(),
        pub_job_agg,
        priv_job_agg,
        tuple(src_agg),
        ana_agg,
        vec_cnt,
        audit_max,
        tuple(sorted(msg_cfg.items())),
        search_ok,
        search_prov,
        bool(vector_rag.vectors_enabled()),
        _google_configured(),
        gateway.provider(),
    ]
    if u:
        saved_agg = db.execute(
            select(func.count(Saved.job_id), func.max(Saved.updated)).where(
                Saved.user_id == u.id
            )
        ).one()
        rem_agg = db.execute(
            select(
                func.count(Reminder.id),
                func.max(Reminder.id),
                func.count(Reminder.id).filter(Reminder.status == "pending"),
            ).where(Reminder.user_id == u.id)
        ).one()
        not_agg = db.execute(
            select(
                func.count(Notice.id),
                func.max(Notice.id),
                func.count(Notice.id).filter(Notice.seen.is_(False)),
            ).where(Notice.user_id == u.id)
        ).one()
        del_agg = db.execute(
            select(
                func.count(Delivery.id),
                func.max(Delivery.attempts),
                func.count(Delivery.id).filter(Delivery.status == "accepted"),
            )
            .join(Notice, Notice.id == Delivery.notice_id)
            .where(Notice.user_id == u.id)
        ).one()
        watch_agg = db.execute(
            select(
                func.count(AgentWatch.id),
                func.max(AgentWatch.id),
                func.max(AgentWatch.last_run),
            ).where(AgentWatch.user_id == u.id)
        ).one()
        run_cnt = int(
            db.scalar(select(func.count(AgentRun.id)).where(AgentRun.user_id == u.id))
            or 0
        )
        cap_cnt = int(
            db.scalar(
                select(func.count(CaptureEvent.id)).where(CaptureEvent.user_id == u.id)
            )
            or 0
        )
        push_cnt = int(
            db.scalar(
                select(func.count(PushSubscription.id)).where(
                    PushSubscription.user_id == u.id
                )
            )
            or 0
        )
        clip_cnt = int(
            db.scalar(
                select(func.count(Token.digest)).where(
                    Token.user_id == u.id,
                    Token.kind == "clipper",
                    Token.expires > cur_ts,
                )
            )
            or 0
        )
        parts.extend(
            [
                u.id,
                u.name,
                u.email,
                u.admin,
                effective(u),
                u.pro_until,
                u.verified,
                u.mail_on,
                u.tg_on,
                u.push_on,
                json.dumps(u.profile or {}, sort_keys=True, ensure_ascii=False),
                tuple(saved_agg),
                tuple(rem_agg),
                tuple(not_agg),
                tuple(del_agg),
                tuple(watch_agg),
                run_cnt,
                cap_cnt,
                push_cnt,
                clip_cnt,
            ]
        )
    digest = hashlib.sha256(
        json.dumps(parts, default=str, ensure_ascii=False).encode("utf-8")
    ).hexdigest()[:20]
    return f'W/"{digest}"', pub_key


# Shared caches for PostgreSQL: _guest_state serves identical public JSON, while
# _public_jobs_cache keeps detached public Job snapshots across Source.checked ticks
# and authenticated requests so 4,000+ rows are never re-downloaded when unchanged.
_guest_state: tuple[str, int, bytes] | None = None
_public_jobs_cache: tuple[tuple, list[Job]] | None = None
_public_jobs_lock = threading.Lock()


def _cached_public_jobs(db, pub_key: tuple) -> list[Job]:
    global _public_jobs_cache
    if db.get_bind().dialect.name != "postgresql":
        return worker.open_jobs(db, None, compact=True)
    snap = _public_jobs_cache
    if snap is not None and snap[0] == pub_key:
        return snap[1]
    with _public_jobs_lock:
        snap = _public_jobs_cache
        if snap is not None and snap[0] == pub_key:
            return snap[1]
        rows = worker.open_jobs(db, None, compact=True)
        for j in rows:
            if j.analysis is not None:
                db.expunge(j.analysis)
            db.expunge(j)
        _public_jobs_cache = (pub_key, rows)
        return rows


@app.get("/api/state")
def state(req: Request, u=OPTIONAL, db=DB):
    global _guest_state
    cur_today = today()
    cur_ts = now()
    etag, pub_key = _state_etag(db, u, cur_today, cur_ts)
    if (req.headers.get("if-none-match") or "").strip() == etag:
        return Response(status_code=304, headers={"ETag": etag})

    share = u is None and db.get_bind().dialect.name == "postgresql"
    cached = _guest_state
    if share and cached and cached[0] == etag and cur_ts < cached[1]:
        return Response(cached[2], media_type="application/json", headers={"ETag": etag})

    pub_jobs = _cached_public_jobs(db, pub_key)
    if u:
        priv_jobs = list(
            db.scalars(
                select(Job)
                .where(
                    Job.scope == "personal",
                    Job.owner_id == u.id,
                    Job.liveness != "dead",
                    Job.deadline >= cur_today,
                    or_(Job.closes.is_(None), Job.closes > cur_ts),
                )
                .order_by(Job.first_seen.desc(), Job.id)
            )
        )
        jobs = sorted(
            [*priv_jobs, *pub_jobs],
            key=lambda j: (-(j.first_seen or 0), j.id),
        )
    else:
        jobs = pub_jobs
    open_ids = {j.id for j in jobs}
    extra_saved_jobs: list[Job] = []
    search_ok, search_prov = search_providers.configured()
    personal = {}
    if u:
        saved_rows = list(db.scalars(select(Saved).where(Saved.user_id == u.id)))
        tracked_expired_ids = [
            s.job_id
            for s in saved_rows
            if s.job_id not in open_ids
            and (
                s.status in ("applied", "exam", "interview", "offer")
                or (s.exam_date and s.exam_date >= cur_today)
            )
        ]
        if tracked_expired_ids:
            for ej in db.scalars(select(Job).where(Job.id.in_(tracked_expired_ids))):
                if ej.scope == "public" or ej.owner_id == u.id:
                    extra_saved_jobs.append(ej)
        watches = list(
            db.scalars(
                select(AgentWatch)
                .where(AgentWatch.user_id == u.id)
                .order_by(AgentWatch.id.desc())
            )
        )
        has_clipper = bool(
            db.scalar(
                select(Token.digest).where(
                    Token.user_id == u.id,
                    Token.kind == "clipper",
                    Token.expires > now(),
                )
            )
        )
        push_devices = (
            db.scalar(
                select(func.count(PushSubscription.id)).where(
                    PushSubscription.user_id == u.id
                )
            )
            or 0
        )
        personal = {
            "user": {
                **fields(
                    u,
                    "id name email admin profile verified mail_on tg_on push_on pro_until",
                ),
                "plan": effective(u),
                "push_devices": int(push_devices),
            },
            "saved": [s.job_id for s in saved_rows],
            "saved_meta": {
                s.job_id: {
                    "status": s.status,
                    "note": s.note,
                    "exam_date": s.exam_date,
                    "roll_no": s.roll_no,
                    "updated": s.updated,
                }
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
            "clipper_configured": has_clipper,
        }
    msg_cfg = messaging.configured()
    payload = dict(
        **personal,
        config={
            **msg_cfg,
            "vapid_public_key": (
                (os.getenv("VAPID_PUBLIC_KEY") or "").strip() if msg_cfg["push"] else ""
            ),
            "google_auth": _google_configured(),
            "search": search_ok,
            "search_provider": search_prov,
            "search_providers": search_providers.active_providers(),
            "radar_enabled": search_ok,
            "vector_rag": bool(vector_rag.vectors_enabled()),
            "live_sse": True,
            "exa_webhook": bool((os.getenv("EXA_WEBHOOK_SECRET") or "").strip()),
            "websub": bool((os.getenv("WEBSUB_SECRET") or "").strip()),
        },
        subjects=list(GROUPS),
        sponsorship=sponsorship.slots(db),
        plans=plan_info(db),
        sources=sources(db),
        syncing=worker.sync_lock.locked(),
        minutes=worker.MINUTES,
        ai={
            "gateway": gateway.provider(),
            "indexed": sum(bool(j.analysis and j.analysis.topics) for j in jobs),
            "vector_jobs": int(db.scalar(select(func.count(JobVector.job_id))) or 0),
            "vector_backend": "pgvector" if has_pgvector() else "numpy",
        },
        jobs=[
            *(serialize_job(j, u, expired=False, compact=True) for j in jobs),
            *(serialize_job(j, u, expired=True, compact=True) for j in extra_saved_jobs),
        ],
    )
    response = JSONResponse(payload, headers={"ETag": etag})
    if share:
        _guest_state = (etag, cur_ts + 300, response.body)
    return response


@app.get("/api/search/semantic")
async def semantic_search(
    req: Request,
    q: str = "",
    sector: Literal["all", "govt", "private"] = "all",
):
    limit(("semantic-search", req.client.host if req.client else "unknown"), 30, 60)
    clean_q = " ".join((q or "").split()).strip()
    if len(clean_q) < 3 or len(clean_q) > 160:
        raise HTTPException(400, "Query must be between 3 and 160 characters.")
    return await asyncio.to_thread(
        vector_rag.search_jobs_semantic, clean_q, sector=sector
    )


@app.get("/api/stream")
async def stream_events(req: Request):
    user_id: int | None = None
    raw_cookie = req.cookies.get(COOKIE, "")
    if raw_cookie:
        with Session() as db:
            t = db.get(Token, messaging.digest(raw_cookie))
            if t and t.kind == "session" and t.expires > now():
                u = db.get(User, t.user_id)
                if u and u.active:
                    user_id = u.id
    client_key = (
        f"u:{user_id}"
        if user_id is not None
        else f"ip:{req.client.host if req.client else 'unknown'}"
    )
    try:
        queue, unsubscribe = live_bus.register(user_id, client_key)
    except live_bus.TooManySubscribers as exc:
        raise HTTPException(429, str(exc))

    async def event_gen():
        try:
            yield f"event: ready\ndata: {json.dumps({'ok': True, 'user': user_id is not None})}\n\n"
            while True:
                if await req.is_disconnected():
                    break
                try:
                    ev_name, payload = await asyncio.wait_for(queue.get(), timeout=25.0)
                    yield f"event: {ev_name}\ndata: {json.dumps(payload, ensure_ascii=False)}\n\n"
                except TimeoutError:
                    yield ": keepalive\n\n"
        except asyncio.CancelledError:
            pass
        finally:
            unsubscribe()

    return StreamingResponse(
        event_gen(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
            "X-Accel-Buffering": "no",
        },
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
    vector_rag.sync_user_vector_async(u.id)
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
    vector_rag.sync_user_vector_async(u.id)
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
    vector_rag.sync_user_vector_async(u.id)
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


def capture_member(req: Request, u=OPTIONAL, db=DB):
    origin = (req.headers.get("origin") or "").strip()
    auth_hdr = (req.headers.get("authorization") or "").strip()
    is_ext = origin.startswith(("chrome-extension://", "moz-extension://"))
    if is_ext or auth_hdr:
        if auth_hdr.startswith("Bearer "):
            raw_tok = auth_hdr[7:].strip()
            if raw_tok:
                tok = db.get(Token, messaging.digest(raw_tok))
                if tok and tok.kind == "clipper" and tok.expires > now():
                    usr = db.get(User, tok.user_id)
                    if usr and usr.active:
                        return usr
        raise HTTPException(401, "Valid Clipper Bearer token required.")
    if u:
        return u
    raise HTTPException(401, "Please sign in or supply a valid Clipper token.")


CAPTURE_AUTH = Depends(capture_member)


@app.post("/api/clipper/token")
def create_clipper_token(u=AUTH, db=DB):
    lifetime = 180 * 86400
    raw = messaging.secret(db, u, "clipper", lifetime=lifetime)
    exp = now() + lifetime
    db.commit()
    return {"ok": True, "token": raw, "expires": exp}


@app.delete("/api/clipper/token")
def revoke_clipper_token(u=AUTH, db=DB):
    db.execute(
        delete(Token).where(Token.user_id == u.id, Token.kind == "clipper")
    )
    db.commit()
    return {"ok": True}


class LiveSearchInput(BaseModel):
    query: str = Field(min_length=2, max_length=200)
    include_social: bool = True


@app.post("/api/search/live")
def live_web_search(data: LiveSearchInput, u=AUTH):
    limit(("live-search", u.id), 6, 3600)
    clean_q = data.query.strip()
    if len(clean_q) < 2:
        raise HTTPException(400, "Enter at least 2 characters to search.")
    try:
        result = radar.live_search(u.id, clean_q, include_social=data.include_social)
    except agent_scout.QuotaExceeded as exc:
        raise HTTPException(403, str(exc))
    except search_providers.SearchNotConfigured as exc:
        raise HTTPException(503, str(exc))
    except search_providers.BudgetExceeded as exc:
        raise HTTPException(429, str(exc))
    except ValueError as exc:
        raise HTTPException(400, str(exc))
    jobs_out = []
    if result["job_ids"]:
        with Session() as rdb:
            usr = rdb.get(User, u.id)
            found_jobs = list(
                rdb.scalars(select(Job).where(Job.id.in_(result["job_ids"])))
            )
            jobs_out = [serialize_job(j, usr) for j in found_jobs]
    return {
        "ok": True,
        "found": result["found"],
        "jobs": jobs_out,
        "providers_used": result["providers_used"],
        "warnings": result["warnings"],
    }


class EmployerPostInput(BaseModel):
    contact_email: EmailStr
    title: str = Field(min_length=3, max_length=240)
    org: str = Field(min_length=2, max_length=240)
    sector: Literal["govt", "private"] = "private"
    deadline: str = Field(min_length=10, max_length=20)
    url: str = Field(default="", max_length=2000)
    location: str = Field(default="", max_length=140)
    info: str = Field(default="", max_length=4000)


@app.post("/api/employer/post")
def employer_post_job(data: EmployerPostInput, req: Request, u=OPTIONAL, db=DB):
    limit(("employer-post", req.client.host), 5, 3600)
    clean_title = data.title.strip()
    clean_org = data.org.strip()
    if len(clean_title) < 3 or len(clean_org) < 2:
        raise HTTPException(400, "Job title and organization name are required.")
    try:
        parsed_day = date.fromisoformat(data.deadline.strip()).isoformat()
    except ValueError:
        raise HTTPException(400, "Deadline must be YYYY-MM-DD.")
    if parsed_day < today():
        raise HTTPException(400, "Deadline must be today or in the future.")

    clean_url = data.url.strip()
    if clean_url:
        try:
            clean_url = net_guard.validate_public_url(clean_url)
        except net_guard.UnsafeURL as exc:
            raise HTTPException(400, str(exc))

    verdict = scam_guard.evaluate(
        clean_title,
        clean_org,
        info=data.info.strip(),
        url=clean_url,
        source="Employer Verified",
        origin_kind="employer_post",
    )
    if verdict["blocked"]:
        raise HTTPException(
            400,
            "Submission blocked by JobWatch BD anti-scam guard. Remove any payment fee or spam claims.",
        )

    sub = EmployerSubmission(
        user_id=u.id if u else None,
        contact_email=str(data.contact_email).lower(),
        title=clean_title,
        org=clean_org,
        sector=data.sector,
        deadline=parsed_day,
        url=clean_url,
        location=data.location.strip(),
        info=data.info.strip()[:4000],
        scam_flags=verdict["flags"],
        status="pending",
    )
    db.add(sub)
    db.commit()
    return {
        "ok": True,
        "submission_id": sub.id,
        "message": "Submitted for admin verification before publishing.",
        "warnings": verdict["flags"],
    }


_APIFY_DATASET_RE = re.compile(r"[A-Za-z0-9_-]{6,64}")
MAX_POSTER_VISION_PER_WEBHOOK = 6
_SOCIAL_HIRING_RE = re.compile(
    r"(?:\b(?:we(?:'re| are)\s+hiring|urgent\s+hiring|now\s+hiring|"
    r"job\s+circular|vacancy|vacancies|is\s+hiring|is\s+looking\s+for|is\s+recruiting|"
    r"application\s+deadline|last\s+date\s+to\s+apply|"
    r"how\s+to\s+apply|apply\s+(?:now|here|online|before|by)|send\s+your\s+cv|"
    r"probationary\s+officer|management\s+trainee|fresher(?:s)?|intern(?:ship)?|"
    r"bdt\s*\d[\d,]*)\b|"
    r"\b(?:hiring|position|job\s+title)\s*[:|!\-]|"
    r"নিয়োগ\s*বিজ্ঞপ্তি|নিয়োগ\s*বিজ্ঞপ্তি|আবেদনের\s*শেষ|আবেদন\s*করুন|পদে\s*নিয়োগ|পদে\s*নিয়োগ|"
    r"লোক\s*নিয়োগ|জনবল\s*নিয়োগ|বেতন|পদসংখ্যা|শিক্ষাগত\s*যোগ্যতা|চাকরির\s*(?:খবর|সুযোগ))",
    re.IGNORECASE,
)
_SOCIAL_EXPLICIT_JOB_RE = re.compile(
    r"(?:\b(?:apply\s+(?:now|here|online|before|by)|application\s+deadline|"
    r"last\s+date\s+to\s+apply|job\s+circular|send\s+your\s+cv)\b|"
    r"নিয়োগ\s*বিজ্ঞপ্তি|নিয়োগ\s*বিজ্ঞপ্তি|আবেদনের\s*শেষ|আবেদন\s*করুন)",
    re.IGNORECASE,
)
_SOCIAL_NON_JOB_RE = re.compile(
    r"(?:\b(?:happy\s+new\s+year|cv\s+tips|resume\s+tips|interview\s+tips|"
    r"eid\s+mubarak)\b|"
    r"শুভ\s*নববর্ষ|সিভি\s*টিপস|রেফারেন্স\s*হিসেবে|ইন্টারভিউ\s*টিপস)",
    re.IGNORECASE,
)


def _parse_social_webhook_item(
    item: dict, vision_state: dict | None = None
) -> dict | None:
    """Convert an Apify FB post or Meta Graph API post into a canonical job row."""
    caption = str(
        item.get("text") or item.get("message") or item.get("postText") or ""
    ).strip()
    media_ocr = social_capture.extract_media_ocr(item)
    raw_text = "\n".join(p for p in (caption, media_ocr) if p).strip()

    if (
        raw_text
        and _SOCIAL_NON_JOB_RE.search(raw_text)
        and not _SOCIAL_EXPLICIT_JOB_RE.search(raw_text)
    ):
        return None

    raw_url = str(
        item.get("url")
        or item.get("permalink_url")
        or item.get("postUrl")
        or item.get("topLevelUrl")
        or ""
    ).strip()
    post_url = ""
    if raw_url:
        try:
            post_url = net_guard.validate_public_url(raw_url)
        except net_guard.UnsafeURL:
            post_url = ""

    media_urls = social_capture.extract_media_urls(item)
    text_matches = len(raw_text) >= 40 and bool(_SOCIAL_HIRING_RE.search(raw_text))
    extracted: dict = {}
    if text_matches:
        extracted, _ = social_capture.extract_post_fields(raw_text, source_url=post_url)
        first_line = next((ln.strip() for ln in raw_text.splitlines() if ln.strip()), "")
        if "|" in first_line and (
            not extracted.get("org") or extracted.get("org") == "Captured Post"
        ):
            parts = [
                p.strip()
                for p in first_line.split("|")
                if p.strip() and not re.fullmatch(r"(?i)(?:urgent\s+)?hiring!?", p.strip())
            ]
            if len(parts) >= 2:
                extracted["title"] = parts[0][:220]
                extracted["org"] = parts[-1][:220]

    cur_today = today()
    if extracted.get("deadline") and extracted["deadline"] < cur_today:
        return None
    has_complete_text = bool(
        text_matches
        and len((extracted.get("title") or "").strip()) >= 3
        and bool(extracted.get("deadline"))
    )

    if (
        not has_complete_text
        and media_urls
        and gateway.provider() not in ("off", "local")
    ):
        used = int(vision_state.get("used", 0)) if vision_state is not None else 0
        if used < MAX_POSTER_VISION_PER_WEBHOOK:
            if vision_state is not None:
                vision_state["used"] = used + 1
            poster = social_capture.extract_poster_job(media_urls[0], raw_text, post_url)
            if poster and poster.get("_not_job"):
                if not _SOCIAL_EXPLICIT_JOB_RE.search(raw_text):
                    return None
            elif poster:
                for k, v in poster.items():
                    if v not in (None, ""):
                        extracted[k] = v
                text_matches = True

    if not text_matches:
        return None

    title = (extracted.get("title") or "").strip()
    org = (extracted.get("org") or "").strip()
    if len(title) < 3:
        return None

    source_name = str(
        item.get("pageName")
        or item.get("source")
        or (item.get("user") or {}).get("name")
        or "Facebook Page"
    ).strip()[:80]
    if not org or org == "Captured Post":
        org = source_name

    deadline = extracted.get("deadline")
    trust = "verified"
    if not deadline or deadline < cur_today:
        if deadline and deadline < cur_today:
            return None
        deadline = (date.fromisoformat(cur_today) + timedelta(days=14)).isoformat()
        trust = "unverified"

    final_url = extracted.get("apply_url") or post_url
    if final_url:
        try:
            final_url = net_guard.validate_public_url(final_url)
        except net_guard.UnsafeURL:
            final_url = post_url

    verdict = scam_guard.evaluate(
        title,
        org,
        info=extracted.get("info") or "",
        text=raw_text[:2000],
        url=final_url,
        source=source_name,
        origin_kind="webhook",
    )
    if verdict["blocked"]:
        return {"_scam": True}

    row = record(
        source_name,
        extracted.get("sector") or "private",
        final_url,
        title,
        org,
        deadline,
        location=extracted.get("location") or "",
        info=extracted.get("info") or "",
        grade=extracted.get("grade"),
        closes=extracted.get("closes"),
    )
    row["scope"] = "public"
    row["owner_id"] = None
    row["origin_kind"] = "webhook"
    row["trust"] = trust
    row["trust_tier"] = verdict["trust_tier"]
    row["scam_flags"] = verdict["flags"]
    row["raw_excerpt"] = (raw_text or extracted.get("info") or title)[:1800]
    return row


def _run_post_ingest_matching(new_ids: list[str]) -> None:
    if not new_ids:
        return
    worker.match_all()
    vector_rag.reverse_match_many(new_ids)


def _process_webhook_ingest(payload: dict) -> tuple[dict, list[str]]:
    # Mode C: Firecrawl /monitor & changedetection.io diff payloads
    try:
        diff_items = push_bridges.extract_diff_items(payload)
    except net_guard.UnsafeURL as exc:
        raise HTTPException(400, str(exc))
    if diff_items is not None:
        rows_to_save = []
        scams_blocked = 0
        for item in diff_items:
            if item.get("_scam"):
                scams_blocked += 1
            else:
                rows_to_save.append(item)
        ingested = 0
        merged = 0
        new_ids: list[str] = []
        job_ids: list[str] = []
        with Session.begin() as db:
            for row in rows_to_save:
                job, is_new, was_merged = dedup.upsert_canonical_job(db, row)
                if not job:
                    continue
                job_ids.append(job.id)
                if is_new:
                    ingested += 1
                    new_ids.append(job.id)
                elif was_merged:
                    merged += 1
        return (
            {
                "ok": True,
                "ingested": ingested,
                "merged": merged,
                "scams_blocked": scams_blocked,
                "job_ids": job_ids,
            },
            new_ids,
        )

    # Mode B: Apify run-succeeded webhook -> fetch dataset items outside DB write lock.
    raw_items: list[dict] | None = None
    resource = payload.get("resource")
    if isinstance(resource, dict) and resource.get("defaultDatasetId"):
        ds_id = str(resource["defaultDatasetId"]).strip()
        if not _APIFY_DATASET_RE.fullmatch(ds_id):
            raise HTTPException(400, "Invalid Apify dataset ID.")
        apify_url = f"https://api.apify.com/v2/datasets/{ds_id}/items?clean=true&limit=50"
        apify_tok = (os.getenv("APIFY_TOKEN") or "").strip()
        extra_headers = {"Authorization": f"Bearer {apify_tok}"} if apify_tok else {}
        try:
            with net_guard.new_safe_client(timeout=15.0) as client:
                if extra_headers:
                    client.headers.update(extra_headers)
                _, body, _ = net_guard.safe_fetch(
                    client,
                    apify_url,
                    max_bytes=2 * 1024 * 1024,
                    allowed_types=("application/json",),
                )
            parsed = json.loads(body.decode("utf-8"))
            raw_items = [x for x in parsed if isinstance(x, dict)] if isinstance(parsed, list) else []
        except (net_guard.UnsafeURL, httpx.HTTPError, ValueError) as exc:
            raise HTTPException(502, f"Could not fetch Apify dataset: {type(exc).__name__}")
    elif isinstance(payload.get("items"), list):
        raw_items = [x for x in payload["items"] if isinstance(x, dict)]
    elif isinstance(payload.get("data"), list):
        raw_items = [x for x in payload["data"] if isinstance(x, dict)]
    elif payload.get("text") or payload.get("message"):
        raw_items = [payload]

    if raw_items is not None:
        # shortcut: cap at 50 posts per webhook to keep sync request bounded; queue async if larger.
        rows_to_save = []
        skipped = 0
        scams_blocked = 0
        vision_state = {"used": 0}
        for item in raw_items[:50]:
            parsed_row = _parse_social_webhook_item(item, vision_state=vision_state)
            if parsed_row is None:
                skipped += 1
            elif parsed_row.get("_scam"):
                scams_blocked += 1
            else:
                rows_to_save.append(parsed_row)

        ingested = 0
        merged = 0
        new_ids = []
        job_ids = []
        with Session.begin() as db:
            for row in rows_to_save:
                job, is_new, was_merged = dedup.upsert_canonical_job(db, row)
                if not job:
                    continue
                job_ids.append(job.id)
                if is_new:
                    ingested += 1
                    new_ids.append(job.id)
                elif was_merged:
                    merged += 1
        return (
            {
                "ok": True,
                "ingested": ingested,
                "merged": merged,
                "skipped": skipped,
                "scams_blocked": scams_blocked,
                "poster_vision": vision_state["used"],
                "job_ids": job_ids,
            },
            new_ids,
        )

    # Mode A: Structured single-job webhook payload (existing contract).
    title = str(payload.get("title") or "").strip()
    org = str(payload.get("org") or "").strip()
    deadline_raw = str(payload.get("deadline") or "").strip()
    sector = "govt" if str(payload.get("sector") or "").lower() == "govt" else "private"
    source_name = str(payload.get("source") or "Webhook Ingest").strip()[:80]
    url = str(payload.get("url") or "").strip()
    location = str(payload.get("location") or "").strip()[:140]
    info = str(payload.get("info") or "").strip()[:350]

    if len(title) < 3 or len(org) < 2:
        raise HTTPException(400, "Payload requires valid title and org.")
    try:
        deadline = date.fromisoformat(deadline_raw).isoformat()
    except ValueError:
        raise HTTPException(400, "Payload deadline must be YYYY-MM-DD.")
    if deadline < today():
        raise HTTPException(400, "Payload deadline is in the past.")
    if url:
        try:
            url = net_guard.validate_public_url(url)
        except net_guard.UnsafeURL as exc:
            raise HTTPException(400, str(exc))

    verdict = scam_guard.evaluate(
        title, org, info=info, url=url, source=source_name, origin_kind="webhook"
    )
    if verdict["blocked"]:
        raise HTTPException(400, "Webhook item rejected by anti-scam guard.")

    row = record(
        source_name,
        sector,
        url,
        title,
        org,
        deadline,
        location=location,
        info=info,
    )
    row["scope"] = "public"
    row["owner_id"] = None
    row["origin_kind"] = "webhook"
    row["trust"] = "verified"
    row["trust_tier"] = verdict["trust_tier"]
    row["scam_flags"] = verdict["flags"]

    with Session.begin() as db:
        job, is_new, was_merged = dedup.upsert_canonical_job(db, row)
    new_ids = [job.id] if job and is_new else []
    return {"ok": True, "job_id": job.id, "merged": was_merged}, new_ids


@app.post("/api/webhooks/ingest")
async def webhook_ingest(req: Request, bg: BackgroundTasks):
    limit(("webhook", req.client.host), 60, 60)
    secret_key = (os.getenv("INGEST_WEBHOOK_SECRET") or "").strip()
    if not secret_key:
        raise HTTPException(503, "Webhook ingest is not configured on this server.")
    raw_body = await req.body()
    if len(raw_body) > 256 * 1024:
        raise HTTPException(413, "Webhook payload too large.")

    sig_hdr = (req.headers.get("x-jobwatch-signature") or "").strip()
    secret_hdr = (req.headers.get("x-jobwatch-secret") or "").strip()
    expected = (
        "sha256="
        + hmac.new(secret_key.encode(), raw_body, hashlib.sha256).hexdigest()
    )
    sig_ok = bool(sig_hdr) and hmac.compare_digest(sig_hdr, expected)
    secret_ok = bool(secret_hdr) and hmac.compare_digest(secret_hdr, secret_key)
    if not (sig_ok or secret_ok):
        raise HTTPException(401, "Invalid webhook signature.")

    try:
        payload = json.loads(raw_body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise HTTPException(400, "Invalid JSON payload.")
    if not isinstance(payload, dict):
        raise HTTPException(400, "Expected JSON object payload.")

    resp_dict, new_ids = await asyncio.to_thread(_process_webhook_ingest, payload)
    if new_ids:
        bg.add_task(_run_post_ingest_matching, new_ids)
    return resp_dict


_WEBSUB_SELF_LINK_RE = re.compile(
    r'<([^>]+)>\s*;\s*[^,]*\brel\s*=\s*"?self"?', re.IGNORECASE
)


def _process_webhook_exa(payload: dict) -> tuple[dict, list[str]]:
    # Extract outside any DB write lock
    rows = push_bridges.parse_exa_event(payload)
    ingested = 0
    merged = 0
    new_ids: list[str] = []
    job_ids: list[str] = []
    if rows:
        with Session.begin() as db:
            for row in rows:
                job, is_new, was_merged = dedup.upsert_canonical_job(db, row)
                if not job:
                    continue
                job_ids.append(job.id)
                if is_new:
                    ingested += 1
                    new_ids.append(job.id)
                elif was_merged:
                    merged += 1
    return (
        {"ok": True, "ingested": ingested, "merged": merged, "job_ids": job_ids},
        new_ids,
    )


@app.post("/api/webhooks/exa")
async def webhook_exa(req: Request, bg: BackgroundTasks):
    limit(("webhook-exa", req.client.host), 60, 60)
    secret_key = (os.getenv("EXA_WEBHOOK_SECRET") or "").strip()
    if not secret_key:
        raise HTTPException(503, "Exa webhook is not configured on this server.")
    raw_body = await req.body()
    if len(raw_body) > 512 * 1024:
        raise HTTPException(413, "Exa webhook payload too large.")
    sig_hdr = (req.headers.get("exa-signature") or "").strip()
    if not push_bridges.verify_exa_signature(raw_body, sig_hdr, secret_key):
        raise HTTPException(401, "Invalid or expired Exa webhook signature.")
    try:
        payload = json.loads(raw_body.decode("utf-8"))
    except (UnicodeDecodeError, json.JSONDecodeError):
        raise HTTPException(400, "Invalid JSON payload.")
    if not isinstance(payload, dict):
        raise HTTPException(400, "Expected JSON object payload.")

    resp_dict, new_ids = await asyncio.to_thread(_process_webhook_exa, payload)
    if new_ids:
        bg.add_task(_run_post_ingest_matching, new_ids)
    return resp_dict


@app.get("/api/webhooks/websub")
def webhook_websub_verify(req: Request, db=DB):
    limit(("websub-get", req.client.host), 30, 60)
    secret_key = (os.getenv("WEBSUB_SECRET") or "").strip()
    if not secret_key:
        raise HTTPException(503, "WebSub is not configured on this server.")
    hub_mode = (req.query_params.get("hub.mode") or "").strip()
    hub_topic = (req.query_params.get("hub.topic") or "").strip()
    hub_challenge = req.query_params.get("hub.challenge") or ""
    if (
        hub_mode not in ("subscribe", "unsubscribe")
        or not hub_topic
        or not hub_challenge
        or len(hub_challenge) > 512
    ):
        raise HTTPException(400, "Invalid WebSub verification parameters.")
    topic_canon = dedup.canonical_url(hub_topic)
    matched = False
    for src in db.scalars(select(Source).where(Source.enabled.is_(True))):
        if src.url and (
            src.url.strip() == hub_topic
            or dedup.canonical_url(src.url) == topic_canon
        ):
            matched = True
            break
    if not matched:
        raise HTTPException(404, "Topic is not a registered active source.")
    return PlainTextResponse(hub_challenge, status_code=200)


def _process_webhook_websub(
    raw_body: bytes, link_hdr: str, query_topic: str
) -> list[str]:
    m_self = _WEBSUB_SELF_LINK_RE.search(link_hdr)
    topic_url = (m_self.group(1).strip() if m_self else "") or query_topic
    source_name = "WebSub Feed"
    sector = "private"
    if topic_url:
        topic_canon = dedup.canonical_url(topic_url)
        with Session() as rdb:
            for src in rdb.scalars(select(Source)):
                if src.url and (
                    src.url.strip() == topic_url
                    or dedup.canonical_url(src.url) == topic_canon
                ):
                    source_name = src.name
                    sector = src.sector or "private"
                    break

    try:
        rows = push_bridges.parse_websub_feed(raw_body, topic_url, source_name, sector)
    except ValueError as exc:
        raise HTTPException(400, str(exc))

    new_ids: list[str] = []
    if rows:
        with Session.begin() as db:
            for row in rows:
                job, is_new, _merged = dedup.upsert_canonical_job(db, row)
                if job and is_new:
                    new_ids.append(job.id)
    return new_ids


@app.post("/api/webhooks/websub")
async def webhook_websub_push(req: Request, bg: BackgroundTasks):
    limit(("websub-post", req.client.host), 60, 60)
    secret_key = (os.getenv("WEBSUB_SECRET") or "").strip()
    if not secret_key:
        raise HTTPException(503, "WebSub is not configured on this server.")
    raw_body = await req.body()
    if len(raw_body) > 1024 * 1024:
        raise HTTPException(413, "WebSub payload too large.")
    sig_256 = (req.headers.get("x-hub-signature-256") or "").strip()
    sig_1 = (req.headers.get("x-hub-signature") or "").strip()
    if not push_bridges.verify_hub_signature(raw_body, sig_256, sig_1, secret_key):
        raise HTTPException(403, "Invalid WebSub hub signature.")

    link_hdr = req.headers.get("link") or ""
    query_topic = (req.query_params.get("topic") or "").strip()
    new_ids = await asyncio.to_thread(
        _process_webhook_websub, raw_body, link_hdr, query_topic
    )
    if new_ids:
        bg.add_task(_run_post_ingest_matching, new_ids)
    return Response(status_code=202)


@app.post("/api/capture")
def capture_post(data: CaptureInput, u=CAPTURE_AUTH, db=DB):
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
    db.execute(delete(JobVector).where(JobVector.job_id == jid))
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
            "kind": "community",
            "submitter": usr.email,
            "user_email": usr.email,
            "title": job.title,
            "org": job.org,
            "sector": job.sector,
            "deadline": job.deadline,
            "url": job.url,
            "location": job.location,
            "info": job.info,
            "raw_excerpt": job.raw_excerpt,
            "scam_flags": list(job.scam_flags or []),
        }
        for sub, job, usr in sub_rows
    ]
    emp_rows = list(
        db.scalars(
            select(EmployerSubmission)
            .order_by(EmployerSubmission.id.desc())
            .limit(50)
        )
    )
    for emp in emp_rows:
        submissions.append(
            {
                **fields(
                    emp,
                    "id user_id status reviewed_by reviewed_at created title org sector deadline url location info",
                ),
                "kind": "employer",
                "job_id": None,
                "submitter": emp.contact_email,
                "user_email": emp.contact_email,
                "raw_excerpt": emp.info,
                "scam_flags": list(emp.scam_flags or []),
            }
        )
    submissions.sort(key=lambda x: (x["status"] != "pending", -(x["created"] or 0)))

    radar_topics = [
        radar_topic_dict(t)
        for t in db.scalars(select(RadarTopic).order_by(RadarTopic.id))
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
        "radar_topics": radar_topics,
        "scout_stats": {
            "provider": search_prov,
            "providers": search_providers.active_providers(),
            "configured": search_ok,
            "queries_today": search_providers.queries_today(db),
            "runs_today": int(runs_today_total),
            "daily_budget": search_providers.daily_budget(),
            "active_watches": int(active_watches),
            "recent_runs": recent_runs,
        },
    }


@app.get("/api/admin/presets")
def admin_source_presets(u=ADMIN):
    return {"presets": dynamic_sources.RECOMMENDED_PRESETS}


class RadarTopicCreate(BaseModel):
    name: str = Field(min_length=2, max_length=100)
    query: str = Field(min_length=4, max_length=350)
    sector: Literal["all", "govt", "private"] = "all"
    include_social: bool = True
    cadence_hours: int = Field(default=6, ge=1, le=168)
    enabled: bool = True


class RadarTopicUpdate(BaseModel):
    name: str | None = Field(default=None, min_length=2, max_length=100)
    query: str | None = Field(default=None, min_length=4, max_length=350)
    sector: Literal["all", "govt", "private"] | None = None
    include_social: bool | None = None
    cadence_hours: int | None = Field(default=None, ge=1, le=168)
    enabled: bool | None = None


@app.get("/api/admin/radar")
def admin_list_radar(u=ADMIN, db=DB):
    return {
        "topics": [
            radar_topic_dict(t)
            for t in db.scalars(select(RadarTopic).order_by(RadarTopic.id))
        ]
    }


@app.post("/api/admin/radar")
def admin_create_radar(data: RadarTopicCreate, u=ADMIN, db=DB):
    clean_name = data.name.strip()
    clean_query = data.query.strip()
    if len(clean_name) < 2 or len(clean_query) < 4:
        raise HTTPException(400, "Radar topic name and query are required.")
    if db.scalar(select(RadarTopic.id).where(RadarTopic.name == clean_name)):
        raise HTTPException(409, "A radar topic with that name already exists.")
    topic = RadarTopic(
        name=clean_name,
        query=clean_query,
        sector=data.sector,
        include_social=data.include_social,
        cadence_hours=data.cadence_hours,
        enabled=data.enabled,
        next_run=now(),
    )
    db.add(topic)
    db.add(Audit(actor=u.email, action=f"Created radar topic {clean_name}"))
    db.commit()
    return {"ok": True, "topic": radar_topic_dict(topic)}


@app.put("/api/admin/radar/{tid}")
def admin_update_radar(tid: int, data: RadarTopicUpdate, u=ADMIN, db=DB):
    topic = db.get(RadarTopic, tid)
    if not topic:
        raise HTTPException(404, "Radar topic not found.")
    if data.name is not None:
        clean_name = data.name.strip()
        if len(clean_name) < 2:
            raise HTTPException(400, "Radar topic name must be at least 2 characters.")
        clash = db.scalar(
            select(RadarTopic.id).where(
                RadarTopic.name == clean_name, RadarTopic.id != tid
            )
        )
        if clash:
            raise HTTPException(409, "A radar topic with that name already exists.")
        topic.name = clean_name
    if data.query is not None:
        clean_query = data.query.strip()
        if len(clean_query) < 4:
            raise HTTPException(400, "Radar query must be at least 4 characters.")
        topic.query = clean_query
    if data.sector is not None:
        topic.sector = data.sector
    if data.include_social is not None:
        topic.include_social = data.include_social
    if data.cadence_hours is not None:
        topic.cadence_hours = data.cadence_hours
    if data.enabled is not None:
        topic.enabled = data.enabled
    db.add(Audit(actor=u.email, action=f"Updated radar topic #{tid} ({topic.name})"))
    db.commit()
    return {"ok": True, "topic": radar_topic_dict(topic)}


@app.delete("/api/admin/radar/{tid}")
def admin_delete_radar(tid: int, u=ADMIN, db=DB):
    topic = db.get(RadarTopic, tid)
    if not topic:
        raise HTTPException(404, "Radar topic not found.")
    name = topic.name
    db.delete(topic)
    db.add(Audit(actor=u.email, action=f"Deleted radar topic #{tid} ({name})"))
    db.commit()
    return {"ok": True}


@app.post("/api/admin/radar/{tid}/run")
def admin_run_radar(tid: int, u=ADMIN):
    limit(("radar-run", u.id), 10, 60)
    try:
        result = radar.run_topic(tid, trigger="manual")
    except LookupError:
        raise HTTPException(404, "Radar topic not found.")
    except search_providers.SearchNotConfigured as exc:
        raise HTTPException(400, str(exc))
    except search_providers.BudgetExceeded as exc:
        raise HTTPException(429, str(exc))
    with Session.begin() as tx:
        tx.add(
            Audit(
                actor=u.email,
                action=f"Ran radar topic #{tid} ({result['name']}) · found={result['found']}",
            )
        )
        topic = tx.get(RadarTopic, tid)
        topic_out = radar_topic_dict(topic) if topic else None
    return {"ok": True, "result": result, "topic": topic_out}


@app.post("/api/admin/employer-submissions/{sid}/{decision}")
def review_employer_submission(
    sid: int, decision: Literal["approve", "reject"], u=ADMIN, db=DB
):
    sub = db.get(EmployerSubmission, sid)
    if not sub:
        raise HTTPException(404, "Employer submission not found.")
    if sub.status != "pending":
        raise HTTPException(409, "Submission has already been reviewed.")
    if decision == "approve":
        tier = scam_guard.trust_tier_for(
            sub.url or "", source="Employer Verified", origin_kind="employer_post"
        )
        if tier != "official":
            tier = "portal"
        row = record(
            "Employer Verified",
            sub.sector,
            sub.url or "",
            sub.title,
            sub.org,
            sub.deadline,
            location=sub.location or "",
            info=sub.info or "",
        )
        row["scope"] = "public"
        row["owner_id"] = None
        row["origin_kind"] = "employer_post"
        row["trust"] = "verified"
        row["trust_tier"] = tier
        row["scam_flags"] = list(sub.scam_flags or [])
        row["raw_excerpt"] = (sub.info or "")[:900]
        job, _is_new, _merged = dedup.upsert_canonical_job(db, row)
        if not job:
            raise HTTPException(400, "Submission deadline has already passed.")
        sub.status = "approved"
        sub.reviewed_by = u.email
        sub.reviewed_at = now()
        db.add(
            Audit(
                actor=u.email,
                action=f"Approved employer submission #{sid} -> public job {job.id}",
            )
        )
        db.commit()
        worker.match_all()
        vector_rag.reverse_match_many([job.id])
        return {"ok": True, "status": "approved", "public_job_id": job.id}

    sub.status = "rejected"
    sub.reviewed_by = u.email
    sub.reviewed_at = now()
    db.add(Audit(actor=u.email, action=f"Rejected employer submission #{sid}"))
    db.commit()
    return {"ok": True, "status": "rejected"}


_CUSTOM_SOURCE_KINDS = Literal[
    "rss",
    "sitemap",
    "ai_page",
    "html_jsonld",
    "search_query",
    "ats",
    "json_feed",
    "telegram_channel",
]


class SourceCreate(BaseModel):
    name: str = Field(min_length=2, max_length=100)
    kind: _CUSTOM_SOURCE_KINDS
    url: str = Field(default="", max_length=2000)
    sector: Literal["govt", "private"] = "private"
    interval_min: int = Field(default=60, ge=5, le=1440)
    enabled: bool = True
    config: dict = Field(default_factory=dict)


class SourceUpdate(BaseModel):
    url: str | None = Field(default=None, max_length=2000)
    kind: Literal[
        "builtin",
        "rss",
        "sitemap",
        "ai_page",
        "html_jsonld",
        "search_query",
        "ats",
        "json_feed",
        "telegram_channel",
    ] | None = None
    sector: Literal["govt", "private"] | None = None
    interval_min: int | None = Field(default=None, ge=5, le=1440)
    enabled: bool | None = None
    config: dict | None = None


class SourceTest(BaseModel):
    name: str = Field(default="Preview Source", max_length=100)
    kind: _CUSTOM_SOURCE_KINDS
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


def _validate_source_payload(kind: str, raw_url: str, config: dict) -> str:
    clean_url = (raw_url or "").strip()
    if kind == "search_query":
        if not (config.get("query") or "").strip():
            raise HTTPException(400, "Search query source requires config.query.")
        if clean_url:
            try:
                clean_url = net_guard.validate_public_url(clean_url)
            except net_guard.UnsafeURL as exc:
                raise HTTPException(400, str(exc))
        return clean_url
    if kind in ("ats", "json_feed"):
        prov = str(config.get("provider") or ("json_feed" if kind == "json_feed" else "")).strip().lower()
        tok = str(config.get("board_token") or config.get("board") or "").strip()
        validate_fn = getattr(structured_jobs, "validate_ats_token", None)
        if callable(validate_fn):
            try:
                validate_fn(prov, tok)
            except ValueError as exc:
                raise HTTPException(400, str(exc))
        elif prov not in structured_jobs.ATS_PROVIDERS or not structured_jobs._TOKEN_RE.fullmatch(tok):
            raise HTTPException(
                400,
                f"ATS source requires valid config.provider ({'/'.join(structured_jobs.ATS_PROVIDERS)}) and config.board_token.",
            )
        if clean_url:
            try:
                clean_url = net_guard.validate_public_url(clean_url)
            except net_guard.UnsafeURL as exc:
                raise HTTPException(400, str(exc))
        return clean_url
    if kind == "telegram_channel":
        ch = str(config.get("channel") or "").strip().lstrip("@")
        if not dynamic_sources._TG_CHANNEL_RE.fullmatch(ch):
            raise HTTPException(
                400,
                "Telegram channel source requires a valid config.channel username.",
            )
        if clean_url:
            try:
                clean_url = net_guard.validate_public_url(clean_url)
            except net_guard.UnsafeURL as exc:
                raise HTTPException(400, str(exc))
        return clean_url or f"https://t.me/s/{ch}"
    try:
        return net_guard.validate_public_url(clean_url)
    except net_guard.UnsafeURL as exc:
        raise HTTPException(400, str(exc))


@app.post("/api/admin/sources/test")
def test_admin_source(data: SourceTest, u=ADMIN, db=DB):
    limit(("source-test", u.id), 10, 60)
    _validate_source_payload(data.kind, data.url, data.config or {})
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
    clean_url = _validate_source_payload(data.kind, data.url, data.config or {})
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
        target_cfg = data.config if data.config is not None else (src.config or {})
        if data.kind is not None:
            if data.kind == "builtin":
                raise HTTPException(400, "Custom source cannot become builtin.")
            src.kind = data.kind
        if data.url is not None:
            clean_url = data.url.strip()
            if target_kind not in ("search_query", "ats", "json_feed", "telegram_channel") or clean_url:
                try:
                    clean_url = net_guard.validate_public_url(clean_url)
                except net_guard.UnsafeURL as exc:
                    raise HTTPException(400, str(exc))
            src.url = clean_url
        if data.sector is not None:
            src.sector = data.sector
        if data.config is not None:
            if target_kind in ("search_query", "ats", "json_feed", "telegram_channel"):
                _validate_source_payload(target_kind, src.url or "", target_cfg)
            src.config = data.config
    if data.interval_min is not None:
        src.interval_min = data.interval_min
    if data.enabled is not None:
        src.enabled = data.enabled
    # Invalidate pending responses and stale HTTP validators on an admin edit.
    src.lease_token = src.lease_until = src.resume_at = None
    src.config = {k: v for k, v in (src.config or {}).items() if not k.startswith("_") or (k == "_cursor" and not src.custom) or (k == "_company" and src.kind == "career")}
    if src.enabled:
        src.config["_bandit"] = {"next_due": 0}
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
    if name in FEEDS or (src and (not src.custom or src.kind == "career")):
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
        worker.match_all()
        vector_rag.reverse_match_many([pub.id])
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
    push: bool | None = None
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


@app.post("/api/admin/vectors/backfill")
def admin_vectors_backfill(u=ADMIN, db=DB):
    limit(("vector-backfill", u.id), 3, 600)
    if not vector_rag.vectors_enabled():
        raise HTTPException(400, "Vector embeddings are not configured.")
    if vector_rag.backfill_lock.locked():
        return {"ok": True, "started": False, "running": True}
    db.add(Audit(actor=u.email, action="Started vector backfill"))
    db.commit()

    def _run_backfill():
        try:
            vector_rag.backfill_open_jobs(batch_size=25, max_jobs=400)
        except Exception as exc:  # noqa: BLE001 - isolate background backfill errors
            worker.log.warning("Vector backfill failed: %s", type(exc).__name__)

    threading.Thread(target=_run_backfill, daemon=True).start()
    return {"ok": True, "started": True, "running": True}


class BoardSubmitInput(BaseModel):
    url: str = Field(min_length=1, max_length=2000)
    name: str = Field(default="", max_length=100)


def _probe_community_board(clean_url: str, custom_name: str) -> dict:
    """Detect board type and probe live via SSRF-safe client (NO DB connections held)."""
    det = structured_jobs.detect_board(clean_url)
    if not det:
        raise ValueError("Unsupported or invalid career board URL.")

    parts = urlsplit(clean_url)
    host = (parts.hostname or "").lower().rstrip(".")
    cfg = dict(det.get("config") or {})
    kind = str(det.get("kind") or "").strip().lower()
    if not kind:
        if cfg.get("provider") or det.get("provider") in structured_jobs.ATS_PROVIDERS:
            kind = "ats"
        elif cfg.get("channel"):
            kind = "telegram_channel"
        else:
            kind = "html_jsonld"
    if kind in ("ats", "json_feed"):
        if det.get("provider") and "provider" not in cfg:
            cfg["provider"] = det["provider"]
        if (det.get("board_token") or det.get("board")) and "board_token" not in cfg:
            cfg["board_token"] = det.get("board_token") or det.get("board")
    elif kind == "telegram_channel" and det.get("channel") and "channel" not in cfg:
        cfg["channel"] = det["channel"]

    target_url = str(det.get("url") or clean_url).strip()
    target_url = net_guard.validate_public_url(target_url, resolve_dns=False)
    sector = (
        "govt"
        if det.get("sector") == "govt"
        or host.endswith((".gov.bd", ".teletalk.com.bd"))
        else "private"
    )
    detected_label = str(
        det.get("detected") or det.get("provider") or cfg.get("provider") or kind
    ).strip()

    raw_name = custom_name or str(det.get("name") or "").strip() or host
    source_name = re.sub(r"[/\\\x00-\x1f]+", " ", raw_name).strip()[:100]
    if len(source_name) < 2:
        source_name = host[:100] or "Community Board"

    probe_cfg = dict(cfg)
    src_payload = {
        "name": source_name,
        "kind": kind,
        "url": target_url,
        "sector": sector,
        "config": probe_cfg,
    }
    with net_guard.new_safe_client(
        timeout=15.0,
        user_agent="JobWatchBD/0.3 (community board probe)",
    ) as client:
        rows, _warnings = dynamic_sources.fetch_custom_source(client, src_payload)

    probe_cfg.pop("_fetch_meta", None)
    cur_today = today()
    cur_ts = now()
    valid_rows: list[dict] = []
    for row in rows:
        if not row or not row.get("deadline") or row["deadline"] < cur_today:
            continue
        if row.get("closes") and row["closes"] <= cur_ts:
            continue
        verdict = scam_guard.evaluate(
            row.get("title") or "",
            row.get("org") or source_name,
            info=row.get("info") or "",
            text=row.get("raw_excerpt") or "",
            url=row.get("url") or target_url,
            source=source_name,
            origin_kind="admin_source",
        )
        if verdict["blocked"]:
            continue
        clean_row = dict(row)
        clean_row["scam_flags"] = list(
            dict.fromkeys([*(clean_row.get("scam_flags") or []), *verdict["flags"]])
        )
        valid_rows.append(clean_row)

    return {
        "source_name": source_name,
        "kind": kind,
        "url": target_url,
        "sector": sector,
        "config": probe_cfg,
        "detected": detected_label,
        "rows": valid_rows,
    }


@app.post("/api/boards/submit")
def submit_community_board(
    data: BoardSubmitInput, req: Request, bg: BackgroundTasks
):
    raw_cookie = req.cookies.get(COOKIE, "")
    if not raw_cookie:
        raise HTTPException(401, "Please sign in.")
    with Session() as rdb:
        tok = rdb.get(Token, messaging.digest(raw_cookie))
        if not tok or tok.kind != "session" or tok.expires <= now():
            raise HTTPException(401, "Please sign in.")
        u = rdb.get(User, tok.user_id)
        if not u or not u.active:
            raise HTTPException(401, "Please sign in.")
        uid = u.id
        u_email = u.email

    limit(("board-submit", uid), 5, 86400)

    try:
        clean_url = net_guard.validate_public_url(data.url.strip(), resolve_dns=False)
    except net_guard.UnsafeURL as exc:
        raise HTTPException(400, str(exc))

    custom_name = ""
    if data.name.strip():
        custom_name = _validate_source_name(data.name)

    try:
        probed = _probe_community_board(clean_url, custom_name)
    except net_guard.UnsafeURL as exc:
        raise HTTPException(400, str(exc))
    except (httpx.HTTPError, ValueError) as exc:
        raise HTTPException(
            400, f"Could not find any active open jobs at that URL ({type(exc).__name__})."
        )

    valid_rows = probed["rows"]
    if not valid_rows:
        raise HTTPException(400, "Could not find any active open jobs at that URL.")

    source_name = probed["source_name"]
    kind = probed["kind"]
    target_url = probed["url"]
    sector = probed["sector"]
    clean_cfg = probed["config"]
    detected_label = probed["detected"]
    target_canon = dedup.canonical_url(target_url)
    submitted_canon = dedup.canonical_url(clean_url)
    ats_key = (
        (str(clean_cfg.get("provider") or "").lower(), str(clean_cfg.get("board_token") or "").lower())
        if kind == "ats" and clean_cfg.get("provider") and clean_cfg.get("board_token")
        else None
    )

    unique_count = len({r["id"] for r in valid_rows})
    new_ids: list[str] = []
    ingested = 0
    ts = now()

    with Session.begin() as wdb:
        if source_name in FEEDS or wdb.get(Source, source_name):
            raise HTTPException(409, "A job board with that name already exists.")
        for existing in wdb.scalars(select(Source)):
            ex_canon = dedup.canonical_url(existing.url or "")
            if ex_canon and ex_canon in (target_canon, submitted_canon):
                raise HTTPException(409, "This job board URL is already tracked.")
            if ats_key and existing.kind == "ats" and isinstance(existing.config, dict):
                ex_key = (
                    str(existing.config.get("provider") or "").lower(),
                    str(existing.config.get("board_token") or "").lower(),
                )
                if ex_key == ats_key:
                    raise HTTPException(409, "This ATS board is already tracked.")

        src = Source(
            name=source_name,
            url=target_url,
            kind=kind,
            custom=True,
            enabled=True,
            sector=sector,
            interval_min=30,
            config=clean_cfg,
            created_by=u_email,
            count=unique_count,
            checked=ts,
            success=ts,
        )
        wdb.add(src)
        for row in valid_rows:
            job, is_new, _merged = dedup.upsert_canonical_job(wdb, row)
            if job and is_new:
                new_ids.append(job.id)
                ingested += 1
        wdb.add(
            Audit(
                actor=u_email,
                action=f"Submitted community board {source_name} ({kind}/{detected_label}) · ingested={ingested}",
            )
        )

    if new_ids:
        bg.add_task(_run_post_ingest_matching, new_ids)

    return {
        "ok": True,
        "source": {
            "name": source_name,
            "kind": kind,
            "url": target_url,
            "count": unique_count,
        },
        "ingested": ingested,
        "detected": detected_label,
    }


sponsorship.routes(app, admin=ADMIN, session=DB, limit=limit)
traffic.routes(app, session=DB, optional=OPTIONAL, limit=limit)
app.include_router(public_api.router)


if (ROOT / "web/dist").is_dir():
    app.mount("/", StaticFiles(directory=ROOT / "web/dist", html=True))
