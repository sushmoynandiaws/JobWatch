"""All times are UTC epoch seconds. Jobs are shared, personal rows have an owner."""

import os
import time
from pathlib import Path

from dotenv import load_dotenv
from sqlalchemy import (
    JSON,
    Boolean,
    Column,
    ForeignKey,
    Integer,
    String,
    UniqueConstraint,
    create_engine,
    event,
    false,
    func,
    inspect,
    select,
    text,
    true,
)
from sqlalchemy.orm import declarative_base, relationship, sessionmaker

ROOT = Path(__file__).resolve().parents[1]
load_dotenv(ROOT / ".env.local")
load_dotenv(ROOT / ".env")
(ROOT / "data").mkdir(exist_ok=True)


def normalize_db_url(raw: str | None) -> str:
    url = (raw or "").strip()
    if not url:
        return f"sqlite:///{ROOT / 'data' / 'jobwatch.db'}"
    if url.startswith("postgres://"):
        return "postgresql+psycopg://" + url[len("postgres://") :]
    if url.startswith("postgresql://"):
        return "postgresql+psycopg://" + url[len("postgresql://") :]
    return url


URL = normalize_db_url(os.getenv("DATABASE_URL"))
engine = create_engine(
    URL,
    pool_pre_ping=True,
    **(
        {"connect_args": {"check_same_thread": False, "timeout": 15}}
        if URL.startswith("sqlite")
        else {"pool_recycle": 300, "pool_size": 5, "max_overflow": 5}
    ),
)
if engine.dialect.name == "sqlite":

    @event.listens_for(engine, "connect")
    def setup_sqlite(conn, _):
        conn.execute("PRAGMA foreign_keys=ON")
        conn.execute("PRAGMA journal_mode=WAL")


Session = sessionmaker(engine, expire_on_commit=False)
Base = declarative_base()


@event.listens_for(Session, "after_commit")
def _dispatch_live_events(session):
    events = session.info.pop("_live_events", None)
    if not events:
        return
    from . import live_bus

    for ev in events:
        live_bus.publish_event(ev)


@event.listens_for(Session, "after_rollback")
def _discard_live_events(session):
    session.info.pop("_live_events", None)


def now():
    return int(time.time())


class Plan(Base):
    __tablename__ = "plans"
    id = Column(String, primary_key=True)
    reminder_limit = Column(Integer, nullable=False, default=0)
    email = Column(Boolean, default=True)
    telegram = Column(Boolean, default=True)
    agent_runs_per_day = Column(Integer, nullable=False, default=0)
    ai_watches_limit = Column(Integer, nullable=False, default=0)
    social_captures_per_day = Column(Integer, nullable=False, default=2)
    auto_reminders = Column(Boolean, nullable=False, default=False)
    briefings = Column(Boolean, nullable=False, default=False)
    push = Column(Boolean, nullable=False, default=True, server_default=true())


class User(Base):
    __tablename__ = "users"
    id = Column(Integer, primary_key=True)
    name = Column(String, nullable=False)
    email = Column(String, nullable=False, unique=True)
    password = Column(String, nullable=False)
    admin = Column(Boolean, default=False)
    active = Column(Boolean, default=True)
    plan = Column(ForeignKey("plans.id"), default="free")
    pro_until = Column(Integer)
    profile = Column(JSON, default=dict)
    verified = Column(Boolean, default=False)
    mail_on = Column(Boolean, default=False)
    tg_chat = Column(String, unique=True)
    tg_on = Column(Boolean, default=False)
    push_on = Column(Boolean, nullable=False, default=False, server_default=false())
    created = Column(Integer, default=now)
    version = Column(Integer, default=0)


class Token(Base):
    __tablename__ = "tokens"
    digest = Column(String, primary_key=True)
    user_id = Column(ForeignKey("users.id"), index=True)
    kind = Column(String)
    expires = Column(Integer)


class Job(Base):
    __tablename__ = "jobs"
    id = Column(String, primary_key=True)
    title = Column(String)
    org = Column(String)
    org_key = Column(String, index=True)
    url_key = Column(String, index=True)
    sector = Column(String)
    source = Column(String)
    url = Column(String)
    grade = Column(Integer)
    location = Column(String)
    info = Column(String)
    deadline = Column(String, index=True)
    closes = Column(Integer)
    first_seen = Column(Integer, default=now)
    last_seen = Column(Integer, default=now)
    scope = Column(
        String,
        nullable=False,
        default="public",
        server_default=text("'public'"),
        index=True,
    )
    owner_id = Column(ForeignKey("users.id"), index=True)
    origin_kind = Column(
        String, nullable=False, default="feed", server_default=text("'feed'")
    )
    trust = Column(
        String, nullable=False, default="verified", server_default=text("'verified'")
    )
    trust_tier = Column(
        String, nullable=False, default="portal", server_default=text("'portal'")
    )
    also_seen_on = Column(JSON, default=list)
    scam_flags = Column(JSON, default=list)
    raw_excerpt = Column(String)
    work_mode = Column(
        String, nullable=False, default="", server_default=text("''"), index=True
    )
    seniority = Column(
        String, nullable=False, default="", server_default=text("''"), index=True
    )
    salary_text = Column(
        String, nullable=False, default="", server_default=text("''")
    )
    liveness = Column(
        String,
        nullable=False,
        default="active",
        server_default=text("'active'"),
        index=True,
    )
    last_verified = Column(Integer)
    repost_count = Column(
        Integer, nullable=False, default=0, server_default=text("0")
    )
    analysis = relationship(
        "Analysis", uselist=False, lazy="selectin", cascade="all, delete-orphan"
    )


class Analysis(Base):
    __tablename__ = "analysis"
    job_id = Column(ForeignKey("jobs.id"), primary_key=True)
    pdf = Column(JSON, default=dict)
    checked = Column(Integer, default=0)
    topics = Column(JSON, default=list)
    fingerprint = Column(String)


class Source(Base):
    __tablename__ = "sources"
    name = Column(String, primary_key=True)
    url = Column(String)
    count = Column(Integer, default=0)
    checked = Column(Integer)
    success = Column(Integer)
    error = Column(String)
    kind = Column(
        String, nullable=False, default="builtin", server_default=text("'builtin'")
    )
    enabled = Column(Boolean, nullable=False, default=True, server_default=true())
    sector = Column(
        String, nullable=False, default="private", server_default=text("'private'")
    )
    interval_min = Column(
        Integer, nullable=False, default=60, server_default=text("60")
    )
    config = Column(JSON, default=dict)
    custom = Column(Boolean, nullable=False, default=False, server_default=false())
    created_by = Column(String)
    lease_token = Column(String)
    lease_until = Column(Integer)
    resume_at = Column(Integer)


class ITCompany(Base):
    """Directory entries are independent of enabled sources and published vacancies."""
    __tablename__ = "it_companies"
    id = Column(String, primary_key=True)
    name = Column(String, nullable=False)
    website = Column(String, default="")
    boards = Column(JSON, default=list)
    status = Column(String, default="pending")
    checked = Column(Integer, default=0)
    next_check = Column(Integer, default=0, index=True)


class ITDirectoryState(Base):
    __tablename__ = "it_directory_state"
    id = Column(String, primary_key=True)
    seed = Column(String, default="")
    page = Column(Integer, default=1)
    next_check = Column(Integer, default=0)


class Saved(Base):
    __tablename__ = "saved"
    user_id = Column(ForeignKey("users.id"), primary_key=True)
    job_id = Column(ForeignKey("jobs.id"), primary_key=True)
    status = Column(
        String, nullable=False, default="saved", server_default=text("'saved'")
    )
    note = Column(String, nullable=False, default="", server_default=text("''"))
    exam_date = Column(String)
    roll_no = Column(String, nullable=False, default="", server_default=text("''"))
    updated = Column(Integer, default=now)


class Reminder(Base):
    __tablename__ = "reminders"
    id = Column(Integer, primary_key=True)
    user_id = Column(ForeignKey("users.id"), index=True)
    job_id = Column(ForeignKey("jobs.id"))
    due = Column(Integer, index=True)
    days_before = Column(Integer)
    status = Column(String, default="pending")
    origin = Column(
        String, nullable=False, default="manual", server_default=text("'manual'")
    )
    nudge_stage = Column(String)
    __table_args__ = (UniqueConstraint("user_id", "job_id", "due"),)


class Notice(Base):
    __tablename__ = "notices"
    id = Column(Integer, primary_key=True)
    user_id = Column(ForeignKey("users.id"), index=True)
    job_id = Column(ForeignKey("jobs.id"))
    kind = Column(String)
    key = Column(String)
    title = Column(String)
    body = Column(String)
    seen = Column(Boolean, default=False)
    created = Column(Integer, default=now)
    __table_args__ = (UniqueConstraint("user_id", "key"),)


class Delivery(Base):
    __tablename__ = "deliveries"
    id = Column(Integer, primary_key=True)
    notice_id = Column(ForeignKey("notices.id"), index=True)
    channel = Column(String)
    attempts = Column(Integer, default=0)
    next_try = Column(Integer, default=now)
    status = Column(String, default="pending")
    __table_args__ = (UniqueConstraint("notice_id", "channel"),)


class Audit(Base):
    __tablename__ = "audit"
    id = Column(Integer, primary_key=True)
    actor = Column(String)
    action = Column(String)
    created = Column(Integer, default=now)


class SponsorSlot(Base):
    __tablename__ = "sponsor_slots"
    position = Column(String, primary_key=True)
    price = Column(Integer)
    status = Column(String, nullable=False, default="open")
    creative = Column(JSON, nullable=False, default=dict)
    until = Column(String)
    version = Column(Integer, nullable=False, default=1)
    __mapper_args__ = {"version_id_col": version}  # noqa: RUF012 - SQLAlchemy mapper configuration


class PageView(Base):
    __tablename__ = "page_views"
    id = Column(String, primary_key=True)
    visitor = Column(String, nullable=False)
    created = Column(Integer, nullable=False, index=True)


class AdCampaign(Base):
    __tablename__ = "ad_campaigns"
    id = Column(String, primary_key=True)
    position = Column(String, nullable=False)
    brand = Column(String, nullable=False)
    message = Column(String, nullable=False)
    created = Column(Integer, nullable=False, default=now)


class AdEvent(Base):
    __tablename__ = "ad_events"
    campaign = Column(ForeignKey("ad_campaigns.id"), primary_key=True)
    view = Column(String, primary_key=True)
    kind = Column(String, primary_key=True)
    created = Column(Integer, nullable=False, index=True)


class SponsorRequest(Base):
    __tablename__ = "sponsor_requests"
    id = Column(Integer, primary_key=True)
    position = Column(String, nullable=False)
    price = Column(Integer)
    brand = Column(String, nullable=False)
    contact = Column(String, nullable=False)
    url = Column(String, nullable=False)
    message = Column(String, nullable=False)
    status = Column(String, default="pending", nullable=False)
    created = Column(Integer, default=now)


class AgentWatch(Base):
    __tablename__ = "agent_watches"
    id = Column(Integer, primary_key=True)
    user_id = Column(ForeignKey("users.id"), index=True, nullable=False)
    name = Column(String, nullable=False)
    prompt = Column(String, nullable=False)
    queries = Column(JSON, default=list)
    include_social = Column(Boolean, nullable=False, default=True)
    cadence_hours = Column(Integer, nullable=False, default=12)
    enabled = Column(Boolean, nullable=False, default=True)
    last_run = Column(Integer)
    next_run = Column(Integer, index=True)
    last_status = Column(String)
    last_found = Column(Integer, nullable=False, default=0)
    created = Column(Integer, default=now)


class AgentRun(Base):
    __tablename__ = "agent_runs"
    id = Column(Integer, primary_key=True)
    watch_id = Column(ForeignKey("agent_watches.id"), nullable=True)
    user_id = Column(ForeignKey("users.id"), index=True, nullable=False)
    trigger = Column(String, nullable=False, default="scheduled")
    status = Column(String, nullable=False, default="ok")
    queries_used = Column(Integer, nullable=False, default=0)
    pages_read = Column(Integer, nullable=False, default=0)
    jobs_found = Column(Integer, nullable=False, default=0)
    error = Column(String)
    started = Column(Integer, default=now, index=True)
    finished = Column(Integer)


class SearchCache(Base):
    __tablename__ = "search_cache"
    query_hash = Column(String, primary_key=True)
    provider = Column(String, nullable=False)
    query_text = Column(String, nullable=False)
    results = Column(JSON, default=list)
    fetched_at = Column(Integer, default=now)
    expires_at = Column(Integer, index=True, nullable=False)


class SocialSubmission(Base):
    __tablename__ = "social_submissions"
    id = Column(Integer, primary_key=True)
    user_id = Column(ForeignKey("users.id"), nullable=False)
    job_id = Column(ForeignKey("jobs.id"), nullable=False)
    status = Column(String, nullable=False, default="pending")
    reviewed_by = Column(String)
    reviewed_at = Column(Integer)
    created = Column(Integer, default=now)


class UserBriefing(Base):
    __tablename__ = "user_briefings"
    id = Column(Integer, primary_key=True)
    user_id = Column(ForeignKey("users.id"), index=True, nullable=False)
    period_key = Column(String, nullable=False)
    sent_at = Column(Integer, default=now)
    __table_args__ = (UniqueConstraint("user_id", "period_key"),)


class CaptureEvent(Base):
    __tablename__ = "capture_events"
    id = Column(Integer, primary_key=True)
    user_id = Column(ForeignKey("users.id"), index=True, nullable=False)
    created = Column(Integer, default=now, index=True)


class PushSubscription(Base):
    __tablename__ = "push_subscriptions"
    id = Column(Integer, primary_key=True)
    user_id = Column(ForeignKey("users.id"), index=True, nullable=False)
    endpoint = Column(String, nullable=False, unique=True)
    p256dh = Column(String, nullable=False)
    auth = Column(String, nullable=False)
    user_agent = Column(String, nullable=False, default="", server_default=text("''"))
    created = Column(Integer, default=now)


class RadarTopic(Base):
    __tablename__ = "radar_topics"
    id = Column(Integer, primary_key=True)
    name = Column(String, nullable=False, unique=True)
    query = Column(String, nullable=False)
    sector = Column(
        String, nullable=False, default="all", server_default=text("'all'")
    )
    include_social = Column(
        Boolean, nullable=False, default=True, server_default=true()
    )
    cadence_hours = Column(
        Integer, nullable=False, default=6, server_default=text("6")
    )
    enabled = Column(Boolean, nullable=False, default=True, server_default=true())
    last_run = Column(Integer)
    next_run = Column(Integer, index=True)
    last_status = Column(String)
    last_found = Column(Integer, nullable=False, default=0, server_default=text("0"))
    total_found = Column(Integer, nullable=False, default=0, server_default=text("0"))
    created = Column(Integer, default=now)


class EmployerSubmission(Base):
    __tablename__ = "employer_submissions"
    id = Column(Integer, primary_key=True)
    user_id = Column(ForeignKey("users.id"), nullable=True)
    contact_email = Column(String, nullable=False)
    title = Column(String, nullable=False)
    org = Column(String, nullable=False)
    sector = Column(
        String, nullable=False, default="private", server_default=text("'private'")
    )
    deadline = Column(String, nullable=False)
    url = Column(String, nullable=False, default="", server_default=text("''"))
    location = Column(String, nullable=False, default="", server_default=text("''"))
    info = Column(String, nullable=False, default="", server_default=text("''"))
    scam_flags = Column(JSON, default=list)
    status = Column(
        String, nullable=False, default="pending", server_default=text("'pending'")
    )
    reviewed_by = Column(String)
    reviewed_at = Column(Integer)
    created = Column(Integer, default=now)


class JobVector(Base):
    __tablename__ = "job_vectors"
    job_id = Column(
        ForeignKey("jobs.id", ondelete="CASCADE"), primary_key=True
    )
    fingerprint = Column(String, nullable=False)
    vec_json = Column(JSON, default=list)
    updated = Column(Integer, default=now)


class UserVector(Base):
    __tablename__ = "user_vectors"
    user_id = Column(
        ForeignKey("users.id", ondelete="CASCADE"), primary_key=True
    )
    fingerprint = Column(String, nullable=False)
    vec_json = Column(JSON, default=list)
    updated = Column(Integer, default=now)


DEFAULT_RADAR_TOPICS = (
    {
        "name": "Govt & Teletalk Circulars",
        "sector": "govt",
        "include_social": False,
        "cadence_hours": 6,
        "query": '(site:teletalk.com.bd OR site:.gov.bd) ("নিয়োগ বিজ্ঞপ্তি" OR "job circular") Bangladesh',
    },
    {
        "name": "Bangladesh Banks",
        "sector": "govt",
        "include_social": False,
        "cadence_hours": 6,
        "query": '(site:erecruitment.bb.org.bd OR "bank recruitment circular") Bangladesh',
    },
    {
        "name": "BD Tech & Startups",
        "sector": "private",
        "include_social": False,
        "cadence_hours": 6,
        "query": '("software engineer" OR "developer" OR "AI engineer") hiring (Dhaka OR Bangladesh OR remote)',
    },
    {
        "name": "Universities & Faculty",
        "sector": "all",
        "include_social": False,
        "cadence_hours": 6,
        "query": '("lecturer" OR "assistant professor") ("vacancy" OR "circular") university Bangladesh',
    },
    {
        "name": "Public Facebook Hiring",
        "sector": "all",
        "include_social": True,
        "cadence_hours": 6,
        "query": 'site:facebook.com ("we are hiring" OR "urgent hiring" OR "নিয়োগ বিজ্ঞপ্তি") (Dhaka OR Bangladesh)',
    },
    {
        "name": "Public LinkedIn BD",
        "sector": "private",
        "include_social": True,
        "cadence_hours": 6,
        "query": 'site:linkedin.com/posts ("hiring" OR "looking for") (Dhaka OR Bangladesh)',
    },
    {
        "name": "Bangladesh Textile & Buying House",
        "sector": "private",
        "include_social": True,
        "cadence_hours": 6,
        "query": '("textile" OR "garments" OR "merchandiser" OR "apparel" OR "RMG" OR "buying house") ("hiring" OR "vacancy" OR "job circular") (Dhaka OR Gazipur OR Savar OR Chattogram OR Bangladesh)',
    },
)


PRO_DEFAULTS = {
    "reminder_limit": 0,
    "email": True,
    "telegram": True,
    "push": True,
    "agent_runs_per_day": 4,
    "ai_watches_limit": 5,
    "social_captures_per_day": 30,
    "auto_reminders": True,
    "briefings": True,
}

FREE_DEFAULTS = {
    "reminder_limit": 0,
    "email": True,
    "telegram": True,
    "push": True,
    "agent_runs_per_day": 0,
    "ai_watches_limit": 0,
    "social_captures_per_day": 2,
    "auto_reminders": False,
    "briefings": False,
}


_pgvector_cache: dict[str, bool] = {}


def has_pgvector(bind=None) -> bool:
    """Return True if PostgreSQL pgvector extension is active on the engine (cached per URL)."""
    target = bind or engine
    key = str(target.url)
    if key in _pgvector_cache:
        return _pgvector_cache[key]
    if target.dialect.name != "postgresql":
        _pgvector_cache[key] = False
        return False
    try:
        with target.connect() as conn:
            active = bool(
                conn.scalar(
                    text("SELECT 1 FROM pg_extension WHERE extname = 'vector'")
                )
            )
    except Exception:  # noqa: BLE001 - degrade gracefully when pg_extension is restricted
        active = False
    _pgvector_cache[key] = active
    return active


def _ensure_pgvector(target) -> bool:
    """Enable pgvector and add native 768-dim HNSW vector columns/indexes on PostgreSQL."""
    key = str(target.url)
    if target.dialect.name != "postgresql":
        _pgvector_cache[key] = False
        return False
    active = False
    try:
        with target.begin() as conn:
            conn.execute(text("CREATE EXTENSION IF NOT EXISTS vector"))
            active = bool(
                conn.scalar(
                    text("SELECT 1 FROM pg_extension WHERE extname = 'vector'")
                )
            )
    except Exception:  # noqa: BLE001 - restricted PG role degrades cleanly to vec_json
        try:
            with target.connect() as conn:
                active = bool(
                    conn.scalar(
                        text("SELECT 1 FROM pg_extension WHERE extname = 'vector'")
                    )
                )
        except Exception:  # noqa: BLE001
            active = False
    _pgvector_cache[key] = active
    if not active:
        return False

    insp = inspect(target)
    existing = set(insp.get_table_names())
    try:
        with target.begin() as conn:
            if "job_vectors" in existing:
                conn.execute(
                    text(
                        "ALTER TABLE job_vectors ADD COLUMN IF NOT EXISTS embedding vector(768)"
                    )
                )
                conn.execute(
                    text(
                        "CREATE INDEX IF NOT EXISTS ix_job_vectors_hnsw "
                        "ON job_vectors USING hnsw (embedding vector_cosine_ops)"
                    )
                )
            if "user_vectors" in existing:
                conn.execute(
                    text(
                        "ALTER TABLE user_vectors ADD COLUMN IF NOT EXISTS embedding vector(768)"
                    )
                )
                conn.execute(
                    text(
                        "CREATE INDEX IF NOT EXISTS ix_user_vectors_hnsw "
                        "ON user_vectors USING hnsw (embedding vector_cosine_ops)"
                    )
                )
    except Exception:  # noqa: BLE001 - fall back cleanly to vec_json if DDL is denied
        _pgvector_cache[key] = False
        return False
    return True


def migrate(bind=None):
    """Idempotently add new columns and indexes to existing SQLite/PostgreSQL schemas."""
    target = bind or engine
    is_sqlite = target.dialect.name == "sqlite"
    false_lit = "0" if is_sqlite else "FALSE"
    true_lit = "1" if is_sqlite else "TRUE"
    json_type = "JSON"

    column_specs = {
        "plans": [
            ("agent_runs_per_day", "INTEGER NOT NULL DEFAULT 0"),
            ("ai_watches_limit", "INTEGER NOT NULL DEFAULT 0"),
            ("social_captures_per_day", "INTEGER NOT NULL DEFAULT 2"),
            ("auto_reminders", f"BOOLEAN NOT NULL DEFAULT {false_lit}"),
            ("briefings", f"BOOLEAN NOT NULL DEFAULT {false_lit}"),
            ("push", f"BOOLEAN NOT NULL DEFAULT {true_lit}"),
        ],
        "users": [
            ("push_on", f"BOOLEAN NOT NULL DEFAULT {false_lit}"),
        ],
        "sources": [
            ("lease_token", "VARCHAR"),
            ("lease_until", "INTEGER"),
            ("resume_at", "INTEGER"),
            ("kind", "VARCHAR NOT NULL DEFAULT 'builtin'"),
            ("enabled", f"BOOLEAN NOT NULL DEFAULT {true_lit}"),
            ("sector", "VARCHAR NOT NULL DEFAULT 'private'"),
            ("interval_min", "INTEGER NOT NULL DEFAULT 60"),
            ("config", f"{json_type} DEFAULT '{{}}'"),
            ("custom", f"BOOLEAN NOT NULL DEFAULT {false_lit}"),
            ("created_by", "VARCHAR"),
        ],
        "jobs": [
            ("org_key", "VARCHAR"),
            ("url_key", "VARCHAR"),
            ("scope", "VARCHAR NOT NULL DEFAULT 'public'"),
            ("owner_id", "INTEGER REFERENCES users(id)"),
            ("origin_kind", "VARCHAR NOT NULL DEFAULT 'feed'"),
            ("trust", "VARCHAR NOT NULL DEFAULT 'verified'"),
            ("trust_tier", "VARCHAR NOT NULL DEFAULT 'portal'"),
            ("also_seen_on", f"{json_type} DEFAULT '[]'"),
            ("scam_flags", f"{json_type} DEFAULT '[]'"),
            ("raw_excerpt", "VARCHAR"),
            ("work_mode", "VARCHAR NOT NULL DEFAULT ''"),
            ("seniority", "VARCHAR NOT NULL DEFAULT ''"),
            ("salary_text", "VARCHAR NOT NULL DEFAULT ''"),
            ("liveness", "VARCHAR NOT NULL DEFAULT 'active'"),
            ("last_verified", "INTEGER"),
            ("repost_count", "INTEGER NOT NULL DEFAULT 0"),
        ],
        "saved": [
            ("status", "VARCHAR NOT NULL DEFAULT 'saved'"),
            ("note", "VARCHAR NOT NULL DEFAULT ''"),
            ("exam_date", "VARCHAR"),
            ("roll_no", "VARCHAR NOT NULL DEFAULT ''"),
            ("updated", "INTEGER"),
        ],
        "reminders": [
            ("origin", "VARCHAR NOT NULL DEFAULT 'manual'"),
            ("nudge_stage", "VARCHAR"),
        ],
    }

    added = {}
    insp = inspect(target)
    existing_tables = set(insp.get_table_names())
    with target.begin() as conn:
        for table, cols in column_specs.items():
            if table not in existing_tables:
                continue
            present = {c["name"] for c in insp.get_columns(table)}
            for col_name, ddl in cols:
                if col_name not in present:
                    conn.execute(
                        text(f"ALTER TABLE {table} ADD COLUMN {col_name} {ddl}")
                    )
                    added.setdefault(table, set()).add(col_name)
        if "jobs" in existing_tables:
            conn.execute(text("CREATE INDEX IF NOT EXISTS ix_jobs_org_key ON jobs (org_key)"))
            conn.execute(text("CREATE INDEX IF NOT EXISTS ix_jobs_url_key ON jobs (url_key)"))
            conn.execute(
                text("CREATE INDEX IF NOT EXISTS ix_jobs_scope ON jobs (scope)")
            )
            conn.execute(
                text("CREATE INDEX IF NOT EXISTS ix_jobs_owner_id ON jobs (owner_id)")
            )
            conn.execute(
                text("CREATE INDEX IF NOT EXISTS ix_jobs_work_mode ON jobs (work_mode)")
            )
            conn.execute(
                text("CREATE INDEX IF NOT EXISTS ix_jobs_seniority ON jobs (seniority)")
            )
            conn.execute(
                text("CREATE INDEX IF NOT EXISTS ix_jobs_liveness ON jobs (liveness)")
            )
        if "saved" in added and "updated" in added["saved"]:
            conn.execute(
                text("UPDATE saved SET updated = :ts WHERE updated IS NULL"),
                {"ts": now()},
            )
    if not is_sqlite:
        if "jobs" in existing_tables:
            _ensure_pg_fts(target)
        _ensure_pgvector(target)
    return added


def _ensure_pg_fts(target) -> bool:
    """Create PostgreSQL GIN full-text index on jobs idempotently."""
    if target.dialect.name != "postgresql":
        return False
    try:
        with target.begin() as conn:
            conn.execute(
                text(
                    "CREATE INDEX IF NOT EXISTS ix_jobs_fts ON jobs USING gin ("
                    "to_tsvector('simple', coalesce(title,'') || ' ' || coalesce(org,'') || "
                    "' ' || coalesce(location,'') || ' ' || coalesce(info,'')))"
                )
            )
        return True
    except Exception:  # noqa: BLE001 - degrade gracefully if DDL is restricted
        return False


def init(bind=None):
    target = bind or engine
    added = migrate(target)
    Base.metadata.create_all(target)
    if target.dialect.name == "postgresql":
        _ensure_pg_fts(target)
        _ensure_pgvector(target)
    session_factory = (
        Session if bind is None else sessionmaker(target, expire_on_commit=False)
    )
    migrated_plans = "agent_runs_per_day" in added.get("plans", set())
    with session_factory.begin() as db:
        if not db.get(Plan, "free"):
            db.add(Plan(id="free", **FREE_DEFAULTS))
        pro = db.get(Plan, "pro")
        if not pro:
            db.add(Plan(id="pro", **PRO_DEFAULTS))
        elif (
            migrated_plans
            and pro.agent_runs_per_day == 0
            and pro.ai_watches_limit == 0
            and not pro.auto_reminders
            and not pro.briefings
        ):
            for k, v in PRO_DEFAULTS.items():
                if k not in ("reminder_limit", "email", "telegram"):
                    setattr(pro, k, v)
        topic_count = db.scalar(select(func.count(RadarTopic.id))) or 0
        if topic_count == 0:
            ts = now()
            for idx, item in enumerate(DEFAULT_RADAR_TOPICS):
                db.add(
                    RadarTopic(
                        **item,
                        enabled=True,
                        next_run=ts + idx * 600,
                        created=ts,
                    )
                )


def effective(u):
    return "free" if u.pro_until and u.pro_until <= now() else u.plan


def fields(row, names):
    return {name: getattr(row, name) for name in names.split()}
