"""Comprehensive offline test suite for Milestones M1-M4 (migration, SSRF, dynamic sources, scout, social capture, companion)."""

import base64
import io
import json
import os
import sqlite3
import sys
import tempfile
from datetime import datetime, time, timedelta
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from fastapi.testclient import TestClient
from PIL import Image, ImageDraw
from sqlalchemy import create_engine, inspect, text

HOST = "http://127.0.0.1:8765"
HEADER = {"x-jobwatch": "1"}
_STANDALONE_TMP = None
_MODS: SimpleNamespace | None = None


def _mods() -> SimpleNamespace:
    global _STANDALONE_TMP, _MODS
    if _MODS is None:
        if "app.db" not in sys.modules:
            _STANDALONE_TMP = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
            os.environ["DATABASE_URL"] = "sqlite:///" + str(
                Path(_STANDALONE_TMP.name) / "upgrades.db"
            )
            os.environ["WORKERS"] = "0"
            os.environ["PUBLIC_URL"] = HOST
        from app import (
            circular,
            companion,
            db,
            dynamic_sources,
            main,
            matching,
            messaging,
            net_guard,
            search_providers,
            worker,
        )
        from app.sources import DH, record

        _MODS = SimpleNamespace(
            circular=circular,
            companion=companion,
            db=db,
            dynamic_sources=dynamic_sources,
            main=main,
            matching=matching,
            messaging=messaging,
            net_guard=net_guard,
            search_providers=search_providers,
            worker=worker,
            DH=DH,
            record=record,
        )
    return _MODS


@pytest.fixture(autouse=True)
def clean_env(monkeypatch):
    m = _mods()
    assert "sqlite" in str(m.db.engine.url)
    m.db.Base.metadata.drop_all(m.db.engine)
    m.db.init()
    m.main.limiter.clear()
    for k in (
        "SMTP_HOST",
        "SMTP_USER",
        "SMTP_PASSWORD",
        "TELEGRAM_BOT_TOKEN",
        "TELEGRAM_BOT_NAME",
        "SEARCH_PROVIDER",
        "SEARCH_API_KEY",
        "GOOGLE_CSE_ID",
        "SEARCH_DAILY_BUDGET",
        "AGENT_MAX_PAGES",
        "JOB_AI_PROVIDER",
        "JOB_AI_URL",
        "JOB_AI_KEY",
        "JOB_AI_MODEL",
        "BRIEFING_AI_COPY",
    ):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("JOB_AI_PROVIDER", "off")


def make_client():
    return TestClient(_mods().main.app, base_url=HOST, headers=HEADER)


def signup(c, email, name="Test User"):
    r = c.post(
        "/api/auth/signup",
        json={"name": name, "email": email, "password": "test-only-passphrase"},
    )
    assert r.status_code == 200, r.text
    return c.get("/api/state").json()["user"]["id"]


def make_admin(uid):
    db = _mods().db
    with db.Session.begin() as tx:
        tx.get(db.User, uid).admin = True


def make_pro(uid):
    db = _mods().db
    with db.Session.begin() as tx:
        u = tx.get(db.User, uid)
        u.plan = "pro"
        u.pro_until = None


def synthetic_png_bytes(label="JOB CIRCULAR") -> bytes:
    img = Image.new("RGB", (320, 120), color=(255, 255, 255))
    draw = ImageDraw.Draw(img)
    draw.text((16, 40), label, fill=(10, 10, 10))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


def future_day(days=10) -> str:
    return (datetime.now(_mods().DH).date() + timedelta(days=days)).isoformat()


# ---------------------------------------------------------------------------
# M1: Database Schema Migration Safety
# ---------------------------------------------------------------------------


def test_sqlite_migration_preserves_existing_data(tmp_path):
    db = _mods().db
    legacy_path = tmp_path / "legacy.db"
    # Build exact legacy schema before M1 columns existed
    with sqlite3.connect(legacy_path) as raw:
        raw.executescript(
            """
            CREATE TABLE plans (
                id VARCHAR PRIMARY KEY,
                reminder_limit INTEGER NOT NULL DEFAULT 0,
                email BOOLEAN DEFAULT 1,
                telegram BOOLEAN DEFAULT 1
            );
            CREATE TABLE users (
                id INTEGER PRIMARY KEY,
                name VARCHAR NOT NULL,
                email VARCHAR NOT NULL UNIQUE,
                password VARCHAR NOT NULL,
                admin BOOLEAN DEFAULT 0,
                active BOOLEAN DEFAULT 1,
                plan VARCHAR REFERENCES plans(id),
                pro_until INTEGER,
                profile JSON,
                verified BOOLEAN DEFAULT 0,
                mail_on BOOLEAN DEFAULT 0,
                tg_chat VARCHAR UNIQUE,
                tg_on BOOLEAN DEFAULT 0,
                created INTEGER,
                version INTEGER DEFAULT 0
            );
            CREATE TABLE jobs (
                id VARCHAR PRIMARY KEY,
                title VARCHAR,
                org VARCHAR,
                sector VARCHAR,
                source VARCHAR,
                url VARCHAR,
                grade INTEGER,
                location VARCHAR,
                info VARCHAR,
                deadline VARCHAR,
                closes INTEGER,
                first_seen INTEGER,
                last_seen INTEGER
            );
            CREATE TABLE sources (
                name VARCHAR PRIMARY KEY,
                url VARCHAR,
                count INTEGER DEFAULT 0,
                checked INTEGER,
                success INTEGER,
                error VARCHAR
            );
            CREATE TABLE saved (
                user_id INTEGER REFERENCES users(id),
                job_id VARCHAR REFERENCES jobs(id),
                PRIMARY KEY (user_id, job_id)
            );
            CREATE TABLE reminders (
                id INTEGER PRIMARY KEY,
                user_id INTEGER REFERENCES users(id),
                job_id VARCHAR REFERENCES jobs(id),
                due INTEGER,
                days_before INTEGER,
                status VARCHAR DEFAULT 'pending'
            );
            INSERT INTO plans (id, reminder_limit, email, telegram) VALUES ('free', 5, 1, 1);
            INSERT INTO plans (id, reminder_limit, email, telegram) VALUES ('pro', 0, 1, 1);
            INSERT INTO users (id, name, email, password, plan) VALUES (1, 'Legacy User', 'legacy@example.org', 'hash', 'free');
            INSERT INTO jobs (id, title, org, sector, source, url, deadline) VALUES ('job1', 'Analyst', 'Org', 'private', 'BDJobs Live', 'https://example.org/1', '2099-01-01');
            INSERT INTO sources (name, url, count) VALUES ('BDJobs Live · Latest', 'https://www.bdjobslive.com/bdjobs-circular/new-job-circular-in-bangladesh', 12);
            INSERT INTO saved (user_id, job_id) VALUES (1, 'job1');
            INSERT INTO reminders (id, user_id, job_id, due, days_before, status) VALUES (1, 1, 'job1', 4000000000, 1, 'pending');
            """
        )

    legacy_engine = create_engine(f"sqlite:///{legacy_path}")
    try:
        db.init(bind=legacy_engine)
        # Running init() a second time must be idempotent
        db.init(bind=legacy_engine)

        insp = inspect(legacy_engine)
        tables = set(insp.get_table_names())
        assert {
            "agent_watches",
            "agent_runs",
            "search_cache",
            "social_submissions",
            "user_briefings",
        } <= tables

        with legacy_engine.connect() as conn:
            job = conn.execute(
                text("SELECT id, scope, owner_id, origin_kind, trust FROM jobs WHERE id='job1'")
            ).mappings().one()
            assert job["scope"] == "public"
            assert job["owner_id"] is None
            assert job["origin_kind"] == "feed"
            assert job["trust"] == "verified"

            saved = conn.execute(
                text("SELECT status, note, updated FROM saved WHERE user_id=1 AND job_id='job1'")
            ).mappings().one()
            assert saved["status"] == "saved"
            assert saved["note"] == ""
            assert saved["updated"] is not None

            rem = conn.execute(
                text("SELECT origin, nudge_stage FROM reminders WHERE id=1")
            ).mappings().one()
            assert rem["origin"] == "manual"
            assert rem["nudge_stage"] is None

            src = conn.execute(
                text("SELECT kind, enabled, custom FROM sources WHERE name='BDJobs Live · Latest'")
            ).mappings().one()
            assert src["kind"] == "builtin"
            assert src["enabled"] == 1
            assert src["custom"] == 0

            free_p = conn.execute(
                text("SELECT reminder_limit, agent_runs_per_day, ai_watches_limit, social_captures_per_day, auto_reminders, briefings FROM plans WHERE id='free'")
            ).mappings().one()
            assert free_p["reminder_limit"] == 5
            assert free_p["agent_runs_per_day"] == 0
            assert free_p["social_captures_per_day"] == 2
            assert free_p["auto_reminders"] == 0

            pro_p = conn.execute(
                text("SELECT agent_runs_per_day, ai_watches_limit, social_captures_per_day, auto_reminders, briefings FROM plans WHERE id='pro'")
            ).mappings().one()
            assert pro_p["agent_runs_per_day"] == 4
            assert pro_p["ai_watches_limit"] == 5
            assert pro_p["social_captures_per_day"] == 30
            assert pro_p["auto_reminders"] == 1
            assert pro_p["briefings"] == 1

            # Verify admin setting pro.agent_runs_per_day=0 is NOT clobbered on subsequent restart
            conn.execute(
                text("UPDATE plans SET agent_runs_per_day=0, ai_watches_limit=0, auto_reminders=0, briefings=0 WHERE id='pro'")
            )
            conn.commit()

        db.init(bind=legacy_engine)
        with legacy_engine.connect() as conn:
            pro_after = conn.execute(
                text("SELECT agent_runs_per_day FROM plans WHERE id='pro'")
            ).scalar_one()
            assert pro_after == 0
    finally:
        legacy_engine.dispose()


# ---------------------------------------------------------------------------
# M1: SSRF Net Guard Security Tests
# ---------------------------------------------------------------------------


@pytest.mark.parametrize(
    "bad_url",
    [
        "http://example.org/jobs",
        "ftp://example.org/jobs",
        "https://user:pass@example.org/jobs",
        "https://example.org:8443/jobs",
        "https://127.0.0.1/secret",
        "https://[::1]/secret",
        "https://localhost/admin",
        "https://intranet.local/jobs",
        "https://metadata.google.internal/computeMetadata/v1/",
        "https://169.254.169.254/latest/meta-data/",
        "https://10.0.0.1/internal",
        "https://172.16.0.10/internal",
        "https://192.168.1.50/internal",
        "https://0.0.0.0/internal",
    ],
)
def test_net_guard_blocks_unsafe_urls(bad_url):
    net_guard = _mods().net_guard
    with pytest.raises(net_guard.UnsafeURL):
        net_guard.validate_public_url(bad_url)


def test_net_guard_blocks_dns_rebinding_redirects_size_and_content_type(monkeypatch):
    net_guard = _mods().net_guard
    dns_map = {
        "rebind.example.org": ["169.254.169.254"],
        "private-dns.example.org": ["10.20.30.40"],
        "public.example.org": ["93.184.216.34"],
        "dest.example.org": ["93.184.216.35"],
    }
    monkeypatch.setattr(
        net_guard,
        "resolve_host_ips",
        lambda host: dns_map.get(host, ["93.184.216.34"]),
    )

    with pytest.raises(net_guard.UnsafeURL):
        net_guard.validate_public_url("https://rebind.example.org/feed")
    with pytest.raises(net_guard.UnsafeURL):
        net_guard.validate_public_url("https://private-dns.example.org/feed")

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/redir-loopback":
            return httpx.Response(302, headers={"Location": "https://127.0.0.1/secret"})
        if request.url.path == "/redir-http":
            return httpx.Response(302, headers={"Location": "http://dest.example.org/jobs"})
        if request.url.path == "/redir-ok":
            return httpx.Response(302, headers={"Location": "https://dest.example.org/final"})
        if request.url.path == "/final":
            return httpx.Response(200, headers={"Content-Type": "text/html; charset=utf-8"}, content=b"<h1>Jobs</h1>")
        if request.url.path == "/huge":
            return httpx.Response(200, headers={"Content-Type": "text/html"}, content=b"A" * 2048)
        if request.url.path == "/bad-type":
            return httpx.Response(200, headers={"Content-Type": "application/javascript"}, content=b"alert(1)")
        return httpx.Response(404)

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(net_guard.UnsafeURL):
            net_guard.safe_fetch(client, "https://public.example.org/redir-loopback")
        with pytest.raises(net_guard.UnsafeURL):
            net_guard.safe_fetch(client, "https://public.example.org/redir-http")
        with pytest.raises(net_guard.UnsafeURL):
            net_guard.safe_fetch(client, "https://public.example.org/huge", max_bytes=1024)
        with pytest.raises(net_guard.UnsafeURL):
            net_guard.safe_fetch(client, "https://public.example.org/bad-type")

        final_url, body, ctype = net_guard.safe_fetch(client, "https://public.example.org/redir-ok")
        assert final_url == "https://dest.example.org/final"
        assert body == b"<h1>Jobs</h1>"
        assert ctype == "text/html"


# ---------------------------------------------------------------------------
# M1: Admin Dynamic Sources CRUD, Dry-Run Test, Grounding & Sync
# ---------------------------------------------------------------------------


def test_date_extraction_bilingual():
    dynamic_sources = _mods().dynamic_sources
    assert dynamic_sources.extract_date_any("১৪ জানুয়ারি ২০২৭ বিকাল ৫:০০ ঘটিকা")[0] == "2027-01-14"
    assert dynamic_sources.extract_date_any("Deadline: 2098-06-15")[0] == "2098-06-15"
    assert dynamic_sources.extract_date_any("Apply by 25 Nov 2098")[0] == "2098-11-25"
    assert dynamic_sources.extract_date_any("Closing: Dec 30, 2098")[0] == "2098-12-30"
    assert dynamic_sources.extract_date_any("Last date: 18/08/2098")[0] == "2098-08-18"


def test_admin_dynamic_sources_crud_and_dry_run(monkeypatch):
    m = _mods()
    net_guard, worker = m.net_guard, m.worker
    monkeypatch.setattr(net_guard, "resolve_host_ips", lambda host: ["93.184.216.34"])
    admin_c, user_c = make_client(), make_client()
    aid = signup(admin_c, "admin-src@example.org", "Admin")
    signup(user_c, "normal-src@example.org", "Normal")
    make_admin(aid)

    # Non-admin must get 403
    assert user_c.post(
        "/api/admin/sources",
        json={"name": "My RSS", "kind": "rss", "url": "https://careers.example.org/rss.xml"},
    ).status_code == 403
    assert user_c.post(
        "/api/admin/sources/test",
        json={"kind": "rss", "url": "https://careers.example.org/rss.xml"},
    ).status_code == 403

    deadline_str = future_day(15)
    rss_xml = f"""<?xml version="1.0" encoding="UTF-8"?>
    <rss version="2.0"><channel><title>Tech Careers</title>
      <item>
        <title>Backend Engineer | Dhaka Labs</title>
        <link>https://careers.example.org/jobs/backend-1</link>
        <description>Django Python role in Dhaka. Deadline: {deadline_str}</description>
      </item>
      <item>
        <title>No Date Role</title>
        <link>https://careers.example.org/jobs/nodate</link>
        <description>Open forever without date</description>
      </item>
    </channel></rss>""".encode()

    xxe_xml = b'<?xml version="1.0"?><!DOCTYPE foo [<!ENTITY xxe SYSTEM "file:///etc/passwd">]><rss><channel><item><title>&xxe;</title></item></channel></rss>'

    sitemap_xml = b"""<?xml version="1.0" encoding="UTF-8"?>
    <urlset xmlns="http://www.sitemaps.org/schemas/sitemap/0.9">
      <url><loc>https://careers.example.org/about</loc></url>
      <url><loc>https://careers.example.org/careers/data-analyst</loc></url>
    </urlset>"""

    detail_html = f"""<html><head><title>Data Analyst | BRAC Tech</title></head>
    <body><h1>Data Analyst</h1><p>Location: Dhaka. Last date of application: {deadline_str}</p></body></html>""".encode()

    ai_page_html = f"""<html><body>
      <div class="job-card">
        <h3 class="job-title">Cloud Architect</h3>
        <a href="/careers/cloud-arch">Apply</a>
        <p>Deadline: {deadline_str} · Dhaka</p>
      </div>
    </body></html>""".encode()

    pages = {
        "https://careers.example.org/rss.xml": (rss_xml, "application/rss+xml"),
        "https://careers.example.org/xxe.xml": (xxe_xml, "application/xml"),
        "https://careers.example.org/sitemap.xml": (sitemap_xml, "application/xml"),
        "https://careers.example.org/careers/data-analyst": (detail_html, "text/html"),
        "https://careers.example.org/careers": (ai_page_html, "text/html"),
    }

    def fake_safe_fetch(client, url, **kwargs):
        url = net_guard.validate_public_url(url)
        body, ctype = pages[url]
        return url, body, ctype

    monkeypatch.setattr(net_guard, "safe_fetch", fake_safe_fetch)

    # Dry-run RSS preview (must NOT persist jobs or sources)
    res_rss = admin_c.post(
        "/api/admin/sources/test",
        json={"name": "Tech RSS", "kind": "rss", "url": "https://careers.example.org/rss.xml", "sector": "private"},
    )
    assert res_rss.status_code == 200, res_rss.text
    body_rss = res_rss.json()
    assert body_rss["total"] == 1
    assert body_rss["items"][0]["title"] == "Backend Engineer"
    assert body_rss["items"][0]["org"] == "Dhaka Labs"
    assert body_rss["items"][0]["deadline"] == deadline_str
    assert any("without a future deadline" in w for w in body_rss["warnings"])
    assert not admin_c.get("/api/state").json()["jobs"]

    # Reject XXE XML feed
    assert admin_c.post(
        "/api/admin/sources/test",
        json={"kind": "rss", "url": "https://careers.example.org/xxe.xml"},
    ).status_code == 400

    # Dry-run Sitemap preview with regex filter
    res_sm = admin_c.post(
        "/api/admin/sources/test",
        json={
            "name": "BRAC Sitemap",
            "kind": "sitemap",
            "url": "https://careers.example.org/sitemap.xml",
            "config": {"pattern": r"/careers/", "max_items": 5},
        },
    )
    assert res_sm.status_code == 200, res_sm.text
    assert res_sm.json()["total"] == 1
    assert res_sm.json()["items"][0]["title"] == "Data Analyst"

    # Dry-run AI Page deterministic fallback
    res_ai = admin_c.post(
        "/api/admin/sources/test",
        json={"name": "Career Page", "kind": "ai_page", "url": "https://careers.example.org/careers"},
    )
    assert res_ai.status_code == 200, res_ai.text
    assert res_ai.json()["items"][0]["title"] == "Cloud Architect"

    # Dry-run AI Page with hosted LLM verifying anti-hallucination grounding
    monkeypatch.setenv("JOB_AI_PROVIDER", "openai")
    monkeypatch.setenv("JOB_AI_URL", "https://llm.invalid/v1/chat/completions")
    monkeypatch.setenv("JOB_AI_KEY", "test")
    monkeypatch.setenv("JOB_AI_MODEL", "mini")

    def fake_llm_post(url, **kwargs):
        payload = {
            "items": [
                {
                    "title": "Cloud Architect",
                    "org": "Dhaka Cloud",
                    "url": "https://careers.example.org/careers/cloud-arch",
                    "deadline_quote": deadline_str,
                    "location": "Dhaka",
                    "info": "AWS & Kubernetes",
                },
                {
                    "title": "Hallucinated CEO Role",
                    "org": "Fake Corp",
                    "url": "https://evil.example/fake",
                    "deadline_quote": "2099-12-31",
                },
            ]
        }
        return httpx.Response(
            200,
            request=httpx.Request("POST", url),
            json={"choices": [{"message": {"content": json.dumps(payload)}}]},
        )

    monkeypatch.setattr(httpx, "post", fake_llm_post)
    res_ai_llm = admin_c.post(
        "/api/admin/sources/test",
        json={"name": "Career Page", "kind": "ai_page", "url": "https://careers.example.org/careers"},
    )
    assert res_ai_llm.status_code == 200
    assert res_ai_llm.json()["total"] == 1
    assert res_ai_llm.json()["items"][0]["title"] == "Cloud Architect"

    # Reject SSRF URL on create
    assert admin_c.post(
        "/api/admin/sources",
        json={"name": "Bad Local", "kind": "rss", "url": "https://127.0.0.1/rss.xml"},
    ).status_code == 400

    # Create custom RSS source
    created = admin_c.post(
        "/api/admin/sources",
        json={
            "name": "Dhaka Labs RSS",
            "kind": "rss",
            "url": "https://careers.example.org/rss.xml",
            "sector": "private",
            "interval_min": 30,
        },
    )
    assert created.status_code == 200, created.text
    assert created.json()["source"]["custom"] is True

    # Pause built-in feed (allowed), reject deleting built-in feed (400)
    assert admin_c.put(
        "/api/admin/sources/The Business Standard",
        json={"enabled": False},
    ).status_code == 200
    assert admin_c.delete("/api/admin/sources/The Business Standard").status_code == 400

    # Run worker.sync() with FEEDS stubbed to verify custom source ingestion
    monkeypatch.setattr(worker, "FEEDS", {})
    monkeypatch.setattr(worker.enrichment, "index_topics", lambda: None)
    worker.sync()
    jobs = admin_c.get("/api/state").json()["jobs"]
    assert len(jobs) == 1
    assert jobs[0]["origin_kind"] == "admin_source"
    assert jobs[0]["scope"] == "public"

    # Update & delete custom source
    assert admin_c.put(
        "/api/admin/sources/Dhaka Labs RSS", json={"enabled": False, "interval_min": 120}
    ).status_code == 200
    assert admin_c.delete("/api/admin/sources/Dhaka Labs RSS").status_code == 200
    assert admin_c.delete("/api/admin/sources/Dhaka Labs RSS").status_code == 404


# ---------------------------------------------------------------------------
# M2: Agentic Web Scout (LangGraph, SearchCache, Budget, Quotas, PII Guard)
# ---------------------------------------------------------------------------


def test_agentic_web_scout_cache_budget_quotas_and_pii(monkeypatch):
    m = _mods()
    db, net_guard, search_providers = m.db, m.net_guard, m.search_providers
    monkeypatch.setattr(net_guard, "resolve_host_ips", lambda host: ["93.184.216.34"])
    monkeypatch.setenv("SEARCH_PROVIDER", "serper")
    monkeypatch.setenv("SEARCH_API_KEY", "fake-serper-key")
    monkeypatch.setenv("SEARCH_DAILY_BUDGET", "5")
    monkeypatch.setenv("JOB_AI_PROVIDER", "openai")
    monkeypatch.setenv("JOB_AI_URL", "https://llm.invalid/v1/chat/completions")
    monkeypatch.setenv("JOB_AI_KEY", "fake-llm")
    monkeypatch.setenv("JOB_AI_MODEL", "mini")

    admin_c, free_c, pro_a, pro_b = make_client(), make_client(), make_client(), make_client()
    aid = signup(admin_c, "admin-scout@example.org", "Admin")
    make_admin(aid)
    signup(free_c, "free-scout@example.org", "Free User")
    uid_a = signup(pro_a, "alice.secret@example.org", "Alice PrivateName")
    uid_b = signup(pro_b, "bob.pro@example.org", "Bob Pro")
    make_pro(uid_a)
    make_pro(uid_b)

    # Set PII on Pro A that must NEVER leak into Search API or LLM prompts
    with db.Session.begin() as tx:
        ua = tx.get(db.User, uid_a)
        ua.tg_chat = "999111222"
        ua.profile = {
            "sector": "private",
            "subjects": ["CSE / IT"],
            "grade": 0,
            "location": "Dhaka",
            "keywords": ["Python"],
            "alerts": True,
            "goal_prompt": "Python backend engineer roles in Dhaka",
            "auto_remind": False,
            "briefing_mode": "off",
            "briefing_hour": 9,
        }

    # Free user blocked from creating AI Watches
    assert free_c.post(
        "/api/watches",
        json={"name": "My Scout", "prompt": "Python backend engineer in Dhaka"},
    ).status_code == 403

    deadline_str = future_day(18)
    outbound_search_queries = []
    outbound_llm_payloads = []

    def fake_httpx_post(url, **kwargs):
        if "google.serper.dev" in url:
            q = kwargs["json"]["q"]
            outbound_search_queries.append(q)
            return httpx.Response(
                200,
                request=httpx.Request("POST", url),
                json={
                    "organic": [
                        {
                            "title": "Senior Python Engineer - Pathao",
                            "link": "https://careers.pathao.example/python-eng",
                            "snippet": f"Hiring Senior Python Engineer in Dhaka. Deadline: {deadline_str}",
                        },
                        {
                            "title": "FB Hiring: Junior Django Developer at StartupX",
                            "link": "https://www.facebook.com/groups/bdtechjobs/posts/123456",
                            "snippet": f"Position: Junior Django Developer. Company: StartupX. Location: Dhaka. Deadline: {deadline_str}",
                        },
                        {
                            "title": "Python Tutorial Video",
                            "link": "https://www.youtube.com/watch?v=abc",
                            "snippet": "Learn Python fast",
                        },
                    ]
                },
            )
        if "llm.invalid" in url:
            user_msg = kwargs["json"]["messages"][-1]["content"]
            outbound_llm_payloads.append(user_msg)
            parsed = json.loads(user_msg)
            if "prompt" in parsed:
                return httpx.Response(
                    200,
                    request=httpx.Request("POST", url),
                    json={
                        "choices": [
                            {
                                "message": {
                                    "content": json.dumps(
                                        {
                                            "queries": [
                                                "Python backend engineer job Dhaka Bangladesh",
                                                'site:facebook.com "Python" hiring Dhaka Bangladesh',
                                            ]
                                        }
                                    )
                                }
                            }
                        ]
                    },
                )
            return httpx.Response(
                200,
                request=httpx.Request("POST", url),
                json={
                    "choices": [
                        {
                            "message": {
                                "content": json.dumps(
                                    {
                                        "items": [
                                            {
                                                "title": "Senior Python Engineer",
                                                "org": "Pathao",
                                                "url": "https://careers.pathao.example/python-eng",
                                                "deadline_quote": deadline_str,
                                                "location": "Dhaka",
                                                "info": "Python, Django, PostgreSQL",
                                            }
                                        ]
                                    }
                                )
                            }
                        }
                    ]
                },
            )
        raise AssertionError(f"Unexpected POST to {url}")

    monkeypatch.setattr(httpx, "post", fake_httpx_post)

    def fake_safe_fetch(client, url, **kwargs):
        url = net_guard.validate_public_url(url)
        if "facebook.com" in url:
            # Simulate login wall HTTP 403 — scout must NOT attempt bypass, gracefully fallback to snippet
            req = httpx.Request("GET", url)
            raise httpx.HTTPStatusError("Forbidden", request=req, response=httpx.Response(403, request=req))
        if "pathao.example" in url:
            html = f"<html><body><h1>Senior Python Engineer</h1><p>Pathao Dhaka. Deadline: {deadline_str}. Python, Django, PostgreSQL.</p></body></html>".encode()
            return url, html, "text/html"
        raise AssertionError(f"Should not fetch filtered URL: {url}")

    monkeypatch.setattr(net_guard, "safe_fetch", fake_safe_fetch)

    # Pro A creates and runs watch
    w_a = pro_a.post(
        "/api/watches",
        json={"name": "Python Dhaka", "prompt": "Python backend engineer in Dhaka", "include_social": True},
    )
    assert w_a.status_code == 200, w_a.text
    wid_a = w_a.json()["watch"]["id"]

    run_a = pro_a.post(f"/api/watches/{wid_a}/run")
    assert run_a.status_code == 200, run_a.text
    run_a_data = run_a.json()["run"]
    assert run_a_data["status"] == "ok"
    assert run_a_data["queries_used"] == 2
    assert run_a_data["jobs_found"] == 2

    # PII isolation assertion across ALL outbound search queries & LLM payloads
    all_outbound = "\n".join(outbound_search_queries + outbound_llm_payloads)
    for secret_pii in ("alice.secret@example.org", "Alice PrivateName", "999111222"):
        assert secret_pii not in all_outbound

    # Verify verified + unverified FB snippet jobs are in public catalog
    state_a = pro_a.get("/api/state").json()
    scout_jobs = [j for j in state_a["jobs"] if j["origin_kind"] == "agent_search"]
    assert len(scout_jobs) == 2
    by_title = {j["title"]: j for j in scout_jobs}
    assert by_title["Senior Python Engineer"]["trust"] == "verified"
    assert by_title["Senior Python Engineer"]["scope"] == "public"
    assert by_title["Junior Django Developer"]["trust"] == "unverified"
    assert state_a["config"]["search"] is True
    assert state_a["config"]["search_provider"] == "serper"

    # Pro B creates watch with same prompt -> SearchCache hit! Zero new upstream search calls!
    before_calls = len(outbound_search_queries)
    w_b = pro_b.post(
        "/api/watches",
        json={"name": "Python Dhaka B", "prompt": "Python backend engineer in Dhaka", "include_social": True},
    )
    wid_b = w_b.json()["watch"]["id"]
    run_b = pro_b.post(f"/api/watches/{wid_b}/run")
    assert run_b.status_code == 200, run_b.text
    assert run_b.json()["run"]["queries_used"] == 0
    assert len(outbound_search_queries) == before_calls

    # Global daily budget enforcement on a new uncached query
    monkeypatch.setenv("SEARCH_DAILY_BUDGET", "2")
    with db.Session.begin() as tx:
        with pytest.raises(search_providers.BudgetExceeded):
            search_providers.search(tx, "brand new uncached query bangladesh")

    # Plan daily quota enforcement (limit pro to 1 run/day -> Pro A already ran once -> 403!)
    assert admin_c.put(
        "/api/admin/plans/pro",
        json={"reminder_limit": 0, "email": True, "telegram": True, "agent_runs_per_day": 1},
    ).status_code == 200
    assert pro_a.post(f"/api/watches/{wid_a}/run").status_code == 403

    # Admin observability reports scout stats
    admin_info = admin_c.get("/api/admin").json()
    assert admin_info["scout_stats"]["provider"] == "serper"
    assert admin_info["scout_stats"]["queries_today"] == 2
    assert admin_info["scout_stats"]["active_watches"] == 2
    assert len(admin_info["scout_stats"]["recent_runs"]) == 2


# ---------------------------------------------------------------------------
# M3: Social & FB Capture (OCR + Text + Isolation + Moderation + Telegram)
# ---------------------------------------------------------------------------


def test_social_capture_ocr_isolation_moderation_and_telegram(monkeypatch):
    m = _mods()
    circular, db, messaging, net_guard, worker = (
        m.circular,
        m.db,
        m.messaging,
        m.net_guard,
        m.worker,
    )
    monkeypatch.setattr(net_guard, "resolve_host_ips", lambda host: ["93.184.216.34"])
    admin_c, user_a, user_b = make_client(), make_client(), make_client()
    aid = signup(admin_c, "admin-cap@example.org", "Admin")
    make_admin(aid)
    uid_a = signup(user_a, "cap-a@example.org", "User A")
    signup(user_b, "cap-b@example.org", "User B")
    make_pro(uid_a)

    deadline_str = future_day(12)
    png_bytes = synthetic_png_bytes("Python Dev")
    monkeypatch.setattr(
        circular,
        "read_pdf",
        lambda data: {
            "pages": [
                {
                    "method": "OCR",
                    "confidence": 88,
                    "text": (
                        f"পদের নাম: Junior Python Developer\n"
                        f"প্রতিষ্ঠানের নাম: Dhaka Fintech Ltd\n"
                        f"কর্মস্থল: Dhaka\n"
                        f"Deadline: {deadline_str}\n"
                        f"Apply: jobs@dhakafintech.example"
                    ),
                }
            ],
            "truncated": False,
        },
    )

    # Invalid magic bytes rejected
    assert user_a.post(
        "/api/capture",
        json={"image_base64": base64.b64encode(b"not-an-image").decode()},
    ).status_code == 400

    # Login-walled FB URL without text/image returns 422 helpful prompt
    def fake_fb_wall(client, url, **kwargs):
        url = net_guard.validate_public_url(url)
        return url, b"<html><body>Log in to Facebook to continue</body></html>", "text/html"

    monkeypatch.setattr(net_guard, "safe_fetch", fake_fb_wall)
    assert user_a.post(
        "/api/capture",
        json={"url": "https://www.facebook.com/groups/private/posts/999"},
    ).status_code == 422

    # User A captures synthetic PNG screenshot + requests auto-remind + community submission
    cap_res = user_a.post(
        "/api/capture",
        json={
            "image_base64": base64.b64encode(png_bytes).decode(),
            "auto_remind": True,
            "submit_public": True,
        },
    )
    assert cap_res.status_code == 200, cap_res.text
    cap_data = cap_res.json()
    pjob = cap_data["job"]
    assert pjob["title"] == "Junior Python Developer"
    assert pjob["org"] == "Dhaka Fintech Ltd"
    assert pjob["deadline"] == deadline_str
    assert pjob["scope"] == "personal"
    assert pjob["origin_kind"] == "social_capture"
    assert pjob["source"] == "Captured Post"
    assert cap_data["auto_reminders_armed"] == 3
    assert cap_data["submission_id"] is not None

    # Capture post WITHOUT deadline -> 14-day review deadline + trust="unverified" + warning="no_deadline"
    nodate_res = user_a.post(
        "/api/capture",
        json={
            "text": "Hiring UI Designer at Studio BD in Chattogram. Send CV to hr@studiobd.example",
            "title": "Product UI Designer",
        },
    )
    assert nodate_res.status_code == 200, nodate_res.text
    assert "no_deadline" in nodate_res.json()["warnings"]
    assert nodate_res.json()["job"]["trust"] == "unverified"
    assert nodate_res.json()["job"]["title"] == "Product UI Designer"  # override takes precedence

    # STRICT DATA SCOPE ISOLATION: User B cannot see, save, remind, or delete User A's personal job
    state_b = user_b.get("/api/state").json()
    assert not any(j["id"] == pjob["id"] for j in state_b["jobs"])
    assert user_b.post(f"/api/save/{pjob['id']}").status_code == 404
    assert user_b.put(f"/api/saved/{pjob['id']}", json={"status": "applied"}).status_code == 404
    assert user_b.post("/api/reminders", json={"job_id": pjob["id"], "days": 1}).status_code == 404
    assert user_b.delete(f"/api/jobs/{pjob['id']}").status_code == 404

    # Even after worker.match_all(), User B gets ZERO notices for User A's personal capture
    user_b.put(
        "/api/profile",
        json={
            "sector": "all",
            "subjects": [],
            "grade": 0,
            "location": "",
            "keywords": [],
            "alerts": True,
        },
    )
    worker.match_all()
    assert not user_b.get("/api/state").json()["notices"]

    # Admin moderation approves User A's submission -> clean public Community Verified job appears for User B!
    adm_state = admin_c.get("/api/admin").json()
    assert len(adm_state["submissions"]) == 1
    sid = adm_state["submissions"][0]["id"]
    app_res = admin_c.post(f"/api/admin/submissions/{sid}/approve")
    assert app_res.status_code == 200, app_res.text
    pub_id = app_res.json()["public_job_id"]
    assert pub_id != pjob["id"]

    state_b_after = user_b.get("/api/state").json()
    pub_jobs = [j for j in state_b_after["jobs"] if j["id"] == pub_id]
    assert len(pub_jobs) == 1
    assert pub_jobs[0]["scope"] == "public"
    assert pub_jobs[0]["source"] == "Community Verified"
    assert pub_jobs[0]["origin_kind"] == "community"
    assert pub_jobs[0]["trust"] == "verified"

    # User A deletes own personal job cleanly (no FK errors)
    assert user_a.delete(f"/api/jobs/{pjob['id']}").status_code == 200
    assert not any(j["id"] == pjob["id"] for j in user_a.get("/api/state").json()["jobs"])

    # Telegram photo + forwarded text capture round-trip
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "fake-token")
    monkeypatch.setenv("TELEGRAM_BOT_NAME", "jobwatch_test_bot")
    with db.Session.begin() as tx:
        ua = tx.get(db.User, uid_a)
        ua.tg_chat = "777888"
        ua.tg_on = True

    tg_sent = []
    tg_events = [
        {
            "update_id": 10,
            "message": {
                "chat": {"type": "private", "id": 777888},
                "photo": [{"file_id": "file123", "file_size": len(png_bytes)}],
                "caption": "Saw this in FB group",
            },
        },
        {
            "update_id": 11,
            "message": {
                "chat": {"type": "private", "id": 777888},
                "text": (
                    f"We are hiring! Position: DevOps Engineer\n"
                    f"Company: CloudBD Systems\nLocation: Dhaka\nDeadline: {deadline_str}\n"
                    f"Send CV to careers@cloudbd.example"
                ),
            },
        },
    ]

    def fake_bot(method, data):
        if method == "getUpdates":
            return tg_events
        if method == "getFile":
            return {"file_path": "photos/img.png"}
        tg_sent.append((method, data))
        return {}

    monkeypatch.setattr(messaging, "bot", fake_bot)
    monkeypatch.setattr(messaging, "download_telegram_file", lambda fp: png_bytes)

    new_offset = messaging.telegram_updates(0)
    assert new_offset == 12
    assert len(tg_sent) == 2
    assert "Junior Python Developer" in tg_sent[0][1]["text"]
    assert "reply_markup" in tg_sent[0][1]
    assert "DevOps Engineer" in tg_sent[1][1]["text"]
    assert "CloudBD Systems" in tg_sent[1][1]["text"]


# ---------------------------------------------------------------------------
# M4: Proactive Companion (Pipeline, Auto-Reminders, Briefings, Telegram CB)
# ---------------------------------------------------------------------------


def test_proactive_companion_pipeline_reminders_briefings_and_telegram(monkeypatch):
    m = _mods()
    companion, db, messaging, worker, DH, record = (
        m.companion,
        m.db,
        m.messaging,
        m.worker,
        m.DH,
        m.record,
    )
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "fake-token")
    monkeypatch.setenv("TELEGRAM_BOT_NAME", "jobwatch_test_bot")

    free_c, pro_c = make_client(), make_client()
    signup(free_c, "free-comp@example.org", "Free")
    uid_pro = signup(pro_c, "pro-comp@example.org", "Pro Companion")
    make_pro(uid_pro)

    # Free user rejected for auto_remind / briefings
    base_profile = {
        "sector": "all",
        "subjects": [],
        "grade": 0,
        "location": "",
        "keywords": [],
        "alerts": True,
    }
    assert free_c.put("/api/profile", json={**base_profile, "auto_remind": True}).status_code == 403
    assert free_c.put("/api/profile", json={**base_profile, "briefing_mode": "daily"}).status_code == 403
    assert free_c.post("/api/briefing/now").status_code == 403

    # Pro user enables auto_remind + daily briefing
    assert pro_c.put(
        "/api/profile",
        json={
            **base_profile,
            "goal_prompt": "Government IT and Django roles",
            "auto_remind": True,
            "briefing_mode": "daily",
            "briefing_hour": 9,
        },
    ).status_code == 200

    # Add 2 jobs: j1 closing in 10 days, j2 closing in 2 days (urgent!)
    d10 = future_day(10)
    d2 = future_day(2)
    with db.Session.begin() as tx:
        j1, j2 = worker.save_rows(
            tx,
            [
                record(
                    "test",
                    "govt",
                    "https://example.org/j1",
                    "Assistant Programmer",
                    "BITAC",
                    d10,
                    "Dhaka",
                    "CSE",
                    9,
                ),
                record(
                    "test",
                    "private",
                    "https://example.org/j2",
                    "Data Scientist",
                    "Analytics BD",
                    d2,
                    "Dhaka",
                    "Python",
                ),
            ],
        )

    # Saving j1 arms 3 auto-reminders (3d, 1d, 0d)
    assert pro_c.post(f"/api/save/{j1.id}").status_code == 200
    # Add 1 explicit manual reminder (5 days before)
    assert pro_c.post("/api/reminders", json={"job_id": j1.id, "days": 5}).status_code == 200

    st1 = pro_c.get("/api/state").json()
    j1_rems = [r for r in st1["reminders"] if r["job_id"] == j1.id]
    auto_rems = [r for r in j1_rems if r["origin"] == "auto"]
    manual_rems = [r for r in j1_rems if r["origin"] == "manual"]
    assert {r["nudge_stage"] for r in auto_rems} == {"3d", "1d", "0d"}
    assert len(manual_rems) == 1
    # Verify 0d nudge is at 08:30 Dhaka time
    zero_rem = next(r for r in auto_rems if r["nudge_stage"] == "0d")
    zero_dt = datetime.fromtimestamp(zero_rem["due"], DH)
    assert (zero_dt.hour, zero_dt.minute) == (8, 30)

    # Deadline change recalculates ALL relative & auto reminders (preserving 08:30 on 0d!)
    new_d = future_day(15)
    with db.Session.begin() as tx:
        job_row = tx.get(db.Job, j1.id)
        old = (job_row.deadline, job_row.closes)
        job_row.deadline = new_d
        worker.deadline_changed(tx, job_row, old)
    st_shifted = pro_c.get("/api/state").json()
    shifted_zero = next(
        r for r in st_shifted["reminders"] if r["job_id"] == j1.id and r["nudge_stage"] == "0d"
    )
    shifted_dt = datetime.fromtimestamp(shifted_zero["due"], DH)
    assert shifted_dt.date().isoformat() == new_d
    assert (shifted_dt.hour, shifted_dt.minute) == (8, 30)

    # Marking j1 as "applied" cancels ONLY origin="auto" reminders and KEEPS manual reminder!
    upd = pro_c.put(
        f"/api/saved/{j1.id}",
        json={"status": "applied", "note": "Submitted via Teletalk"},
    )
    assert upd.status_code == 200, upd.text
    assert upd.json()["auto_reminders_cancelled"] == 3
    st2 = pro_c.get("/api/state").json()
    assert st2["saved_meta"][j1.id]["status"] == "applied"
    assert st2["saved_meta"][j1.id]["note"] == "Submitted via Teletalk"
    assert all(
        r["status"] == "cancelled"
        for r in st2["reminders"]
        if r["job_id"] == j1.id and r["origin"] == "auto"
    )
    assert all(
        r["status"] == "pending"
        for r in st2["reminders"]
        if r["job_id"] == j1.id and r["origin"] == "manual"
    )

    # Save urgent j2 as "preparing" so daily briefing includes it
    assert pro_c.put(f"/api/saved/{j2.id}", json={"status": "preparing"}).status_code == 200

    # Daily Briefing Idempotency: running twice at 09:00 Dhaka sends ONCE!
    dhaka_9am = datetime.combine(datetime.now(DH).date(), time(9, 0), DH)
    assert companion.run_scheduled_briefings(dt=dhaka_9am) == 1
    assert companion.run_scheduled_briefings(dt=dhaka_9am) == 0
    brief_notices = [
        n for n in pro_c.get("/api/state").json()["notices"] if n["kind"] == "briefing"
    ]
    assert len(brief_notices) == 1
    assert "Data Scientist" in brief_notices[0]["body"]
    assert j2.url in brief_notices[0]["body"]

    # Manual /api/briefing/now works for Pro
    assert pro_c.post("/api/briefing/now").status_code == 200

    # Telegram interactive buttons on delivery + callback_query (Applied & Snooze) + /watch /status /brief
    with db.Session.begin() as tx:
        u = tx.get(db.User, uid_pro)
        u.tg_chat = "555444"
        u.tg_on = True
        messaging.notify(
            tx,
            u,
            f"match:tgtest:{j2.id}",
            "match",
            j2.title,
            worker.job_text(j2),
            j2,
        )

    bot_calls = []
    tg_updates = [
        {
            "update_id": 20,
            "callback_query": {
                "id": "cb-1",
                "data": f"cb:st:{j2.id}:applied",
                "message": {"chat": {"id": 555444, "type": "private"}},
            },
        },
        {
            "update_id": 21,
            "callback_query": {
                "id": "cb-2",
                "data": f"cb:sn:{j1.id}:1",
                "message": {"chat": {"id": 555444, "type": "private"}},
            },
        },
        {
            "update_id": 22,
            "message": {
                "chat": {"id": 555444, "type": "private"},
                "text": "/watch Remote React and FastAPI engineer roles",
            },
        },
        {
            "update_id": 23,
            "message": {
                "chat": {"id": 555444, "type": "private"},
                "text": "/status",
            },
        },
        {
            "update_id": 24,
            "message": {
                "chat": {"id": 555444, "type": "private"},
                "text": "/brief",
            },
        },
    ]

    def fake_tg_bot(method, data):
        if method == "getUpdates":
            return tg_updates
        bot_calls.append((method, data))
        return {}

    monkeypatch.setattr(messaging, "bot", fake_tg_bot)
    messaging.deliver()
    # Outbound match alert must carry inline keyboard
    deliver_send = next(d for m, d in bot_calls if m == "sendMessage" and j2.title in d["text"])
    kb = deliver_send["reply_markup"]["inline_keyboard"][0]
    assert [btn["callback_data"] for btn in kb] == [
        f"cb:st:{j2.id}:applied",
        f"cb:sn:{j2.id}:1",
        f"cb:st:{j2.id}:dismissed",
    ]

    bot_calls.clear()
    assert messaging.telegram_updates(0) == 25
    # Verify callback applied marked j2 applied & cancelled its auto-reminders
    st3 = pro_c.get("/api/state").json()
    assert st3["saved_meta"][j2.id]["status"] == "applied"
    assert all(
        r["status"] == "cancelled"
        for r in st3["reminders"]
        if r["job_id"] == j2.id and r["origin"] == "auto"
    )
    # Verify callback snooze created tomorrow 09:00 reminder on j1
    tomorrow_9am = int(
        datetime.combine(datetime.now(DH).date() + timedelta(days=1), time(9, 0), DH).timestamp()
    )
    assert any(
        r["job_id"] == j1.id and r["due"] == tomorrow_9am and r["status"] == "pending"
        for r in st3["reminders"]
    )
    # Verify /watch created a new AgentWatch
    assert len(st3["watches"]) == 1
    assert "React and FastAPI" in st3["watches"][0]["prompt"]
    # Verify answerCallbackQuery was called for both callbacks
    assert len([m for m, _ in bot_calls if m == "answerCallbackQuery"]) == 2


# ---------------------------------------------------------------------------
# Code-Review Audit Regression Tests (B1, B4, H1-H4, M1-M6, Contracts)
# ---------------------------------------------------------------------------


def test_b1_ocr_capture_matches_profile_without_page_keyerror(monkeypatch):
    m = _mods()
    circular, db, matching = m.circular, m.db, m.matching
    c = make_client()
    signup(c, "ocr-match@example.org", "OCR User")
    assert c.put(
        "/api/profile",
        json={
            "sector": "all",
            "subjects": ["CSE / IT"],
            "grade": 0,
            "location": "",
            "keywords": ["Rust"],
            "alerts": True,
            "degree": "CSE",
        },
    ).status_code == 200

    deadline_str = future_day(9)
    png_bytes = synthetic_png_bytes("Rust")
    # Put matching keyword ONLY in OCR body (not in title) so matching.assess uses document evidence
    monkeypatch.setattr(
        circular,
        "read_pdf",
        lambda data: {
            "pages": [
                {
                    "method": "OCR",
                    "confidence": 85,
                    "text": (
                        f"Position: Systems Engineer\nCompany: Dhaka Core\n"
                        f"Deadline: {deadline_str}\n"
                        f"Requirements: BSc in CSE\n"
                        f"Details: Hands-on Rust systems programming required."
                    ),
                }
            ],
            "truncated": False,
        },
    )
    cap = c.post(
        "/api/capture",
        json={"image_base64": base64.b64encode(png_bytes).decode()},
    )
    assert cap.status_code == 200, cap.text
    assert cap.json()["job"]["pdf"]["page"] == 1
    assert cap.json()["job"]["pdf"]["confidence"] == 85

    # GET /api/state must succeed (200) without KeyError: 'page'
    st = c.get("/api/state")
    assert st.status_code == 200, st.text
    job = st.json()["jobs"][0]
    assert job["pdf"]["page"] == 1
    assert "OCR · p.1" in job["reasons"]

    # Defensive guard in matching.assess when a legacy Analysis row lacks 'page'
    legacy_job = db.Job(
        title="Systems Engineer",
        org="Dhaka Core",
        sector="private",
        info="",
        location="",
    )
    legacy_job.analysis = db.Analysis(
        pdf={"status": "evidence", "method": "OCR", "quote": "Rust developer CSE"}
    )
    res = matching.assess(
        legacy_job,
        {
            "sector": "all",
            "subjects": ["CSE / IT"],
            "grade": 0,
            "location": "",
            "keywords": ["Rust"],
            "alerts": True,
        },
    )
    assert "OCR" in res["reasons"]


def test_h2_capture_quota_enforced_and_delete_does_not_reset_quota():
    c = make_client()
    signup(c, "free-quota@example.org", "Free Quota")
    d = future_day(10)

    r1 = c.post(
        "/api/capture",
        json={"text": f"Position: Analyst 1\nCompany: OrgA\nDeadline: {d}"},
    )
    assert r1.status_code == 200, r1.text
    jid1 = r1.json()["job"]["id"]

    r2 = c.post(
        "/api/capture",
        json={"text": f"Position: Analyst 2\nCompany: OrgB\nDeadline: {d}"},
    )
    assert r2.status_code == 200, r2.text

    # Free default limit is 2/day -> 3rd capture returns 403
    assert c.post(
        "/api/capture",
        json={"text": f"Position: Analyst 3\nCompany: OrgC\nDeadline: {d}"},
    ).status_code == 403

    # Deleting personal job must NOT reset daily capture quota!
    assert c.delete(f"/api/jobs/{jid1}").status_code == 200
    st = c.get("/api/state").json()
    assert st["quotas"]["social_captures_used"] == 2
    assert c.post(
        "/api/capture",
        json={"text": f"Position: Analyst 4\nCompany: OrgD\nDeadline: {d}"},
    ).status_code == 403


def test_cross_user_watch_and_telegram_callback_isolation(monkeypatch):
    m = _mods()
    db, messaging = m.db, m.messaging
    user_a, user_b = make_client(), make_client()
    uid_a = signup(user_a, "owner-a@example.org", "Owner A")
    uid_b = signup(user_b, "attacker-b@example.org", "Attacker B")
    make_pro(uid_a)
    make_pro(uid_b)

    w = user_a.post(
        "/api/watches",
        json={"name": "A Watch", "prompt": "Backend engineer jobs in Dhaka"},
    )
    assert w.status_code == 200
    wid = w.json()["watch"]["id"]

    # User B gets 404 on PUT / DELETE / POST run of User A's watch
    assert user_b.put(f"/api/watches/{wid}", json={"enabled": False}).status_code == 404
    assert user_b.delete(f"/api/watches/{wid}").status_code == 404
    assert user_b.post(f"/api/watches/{wid}/run").status_code == 404

    # User A creates personal job; User B sends forged Telegram callback_query for User A's job_id
    d = future_day(8)
    cap = user_a.post(
        "/api/capture",
        json={"text": f"Position: Private Role\nCompany: Stealth\nDeadline: {d}"},
    )
    pjid = cap.json()["job"]["id"]

    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "fake")
    monkeypatch.setenv("TELEGRAM_BOT_NAME", "bot")
    with db.Session.begin() as tx:
        ub = tx.get(db.User, uid_b)
        ub.tg_chat = "444333"
        ub.tg_on = True

    answers = []

    def fake_bot(method, data):
        if method == "getUpdates":
            return [
                {
                    "update_id": 100,
                    "callback_query": {
                        "id": "cb-forged",
                        "data": f"cb:st:{pjid}:applied",
                        "message": {"chat": {"id": 444333, "type": "private"}},
                    },
                }
            ]
        answers.append((method, data))
        return {}

    monkeypatch.setattr(messaging, "bot", fake_bot)
    assert messaging.telegram_updates(0) == 101
    assert any(
        m_name == "answerCallbackQuery" and "unavailable" in payload["text"].lower()
        for m_name, payload in answers
    )
    assert user_a.get("/api/state").json()["saved_meta"][pjid]["status"] == "saved"


def test_h1_ssrf_ipv4_mapped_redirects_content_type_and_pinned_backend(monkeypatch):
    m = _mods()
    net_guard = m.net_guard

    # IPv4-mapped IPv6 addresses must be blocked
    for bad in (
        "https://[::ffff:127.0.0.1]/secret",
        "https://[::ffff:169.254.169.254]/latest/meta-data/",
        "https://[::ffff:10.0.0.1]/internal",
    ):
        with pytest.raises(net_guard.UnsafeURL):
            net_guard.validate_public_url(bad)

    monkeypatch.setattr(net_guard, "resolve_host_ips", lambda host: ["93.184.216.34"])

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.path == "/proto-rel":
            return httpx.Response(302, headers={"Location": "//127.0.0.1/x"})
        if request.url.path.startswith("/loop"):
            return httpx.Response(302, headers={"Location": "https://public.example.org/loop"})
        if request.url.path == "/evil-ct":
            return httpx.Response(
                200, headers={"Content-Type": "text/html-evil"}, content=b"<p>hi</p>"
            )
        return httpx.Response(404)

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        with pytest.raises(net_guard.UnsafeURL):
            net_guard.safe_fetch(client, "https://public.example.org/proto-rel")
        with pytest.raises(net_guard.UnsafeURL):
            net_guard.safe_fetch(client, "https://public.example.org/loop", max_redirects=3)
        with pytest.raises(net_guard.UnsafeURL):
            net_guard.safe_fetch(client, "https://public.example.org/evil-ct")

    # Verify new_safe_client uses trust_env=False and PinnedHTTPTransport
    safe_c = net_guard.new_safe_client()
    try:
        assert safe_c._trust_env is False
        assert isinstance(safe_c._transport, net_guard.PinnedHTTPTransport)
        backend = safe_c._transport._pool._network_backend
        assert isinstance(backend, net_guard.PinnedPublicBackend)
    finally:
        safe_c.close()

    # Verify PinnedPublicBackend resolves once, blocks private IP, and dials pinned IP string directly
    backend = net_guard.PinnedPublicBackend()
    monkeypatch.setattr(net_guard, "resolve_host_ips", lambda host: ["169.254.169.254"])
    with pytest.raises(net_guard.UnsafeURL):
        backend.connect_tcp("rebind.example.org", 443)

    dialed = []
    monkeypatch.setattr(net_guard, "resolve_host_ips", lambda host: ["93.184.216.34"])
    monkeypatch.setattr(
        net_guard.httpcore.SyncBackend,
        "connect_tcp",
        lambda self, host, port, **kw: dialed.append((host, port)) or "fake-stream",
    )
    assert backend.connect_tcp("public.example.org", 443) == "fake-stream"
    assert dialed == [("93.184.216.34", 443)]


def test_m1_expat_rejects_padded_and_utf16_dtd_xml():
    dynamic_sources = _mods().dynamic_sources
    # Padded > 8 KiB before <!DOCTYPE
    padded = b"<?xml version='1.0'?>" + (b" " * 10000) + b"<!DOCTYPE x [<!ENTITY a 'b'>]><rss/>"
    with pytest.raises(ValueError, match="Unsafe XML"):
        dynamic_sources._safe_xml_root(padded)

    # UTF-16 encoded <!DOCTYPE
    utf16_doc = '<?xml version="1.0" encoding="utf-16"?><!DOCTYPE foo><rss/>'.encode("utf-16")
    with pytest.raises(ValueError, match="Unsafe XML"):
        dynamic_sources._safe_xml_root(utf16_doc)


def test_m2_m4_validation_search_query_and_contract_keys(monkeypatch):
    m = _mods()
    net_guard = m.net_guard
    monkeypatch.setattr(net_guard, "resolve_host_ips", lambda host: ["93.184.216.34"])

    admin_c, pro_c = make_client(), make_client()
    aid = signup(admin_c, "admin-val@example.org", "Admin")
    make_admin(aid)
    pid = signup(pro_c, "pro-val@example.org", "Pro")
    make_pro(pid)

    # Source name with '/' or whitespace-only -> 400
    assert admin_c.post(
        "/api/admin/sources",
        json={"name": "Bad/Name", "kind": "rss", "url": "https://careers.example.org/rss.xml"},
    ).status_code == 400
    assert admin_c.post(
        "/api/admin/sources",
        json={"name": "   ", "kind": "rss", "url": "https://careers.example.org/rss.xml"},
    ).status_code == 400

    # Whitespace-only watch name/prompt -> 400
    assert pro_c.post(
        "/api/watches",
        json={"name": "   ", "prompt": "Valid career goal prompt"},
    ).status_code == 400
    assert pro_c.post(
        "/api/watches",
        json={"name": "Valid Name", "prompt": "     "},
    ).status_code == 400

    # search_query allows empty url="", rejects unsafe non-empty url
    assert admin_c.post(
        "/api/admin/sources",
        json={
            "name": "Bad Search URL",
            "kind": "search_query",
            "url": "http://127.0.0.1/bad",
            "config": {"query": "django dhaka"},
        },
    ).status_code == 400
    ok_sq = admin_c.post(
        "/api/admin/sources",
        json={
            "name": "Open Web Django",
            "kind": "search_query",
            "url": "",
            "config": {"query": "django dhaka"},
        },
    )
    assert ok_sq.status_code == 200, ok_sq.text

    # POST /api/admin/sources/test for search_query persists SearchCache & daily budget
    monkeypatch.setenv("SEARCH_PROVIDER", "serper")
    monkeypatch.setenv("SEARCH_API_KEY", "test-key")
    d = future_day(14)
    monkeypatch.setattr(
        httpx,
        "post",
        lambda url, **kw: httpx.Response(
            200,
            request=httpx.Request("POST", url),
            json={
                "organic": [
                    {
                        "title": "Django Dev",
                        "link": "https://careers.example.org/dj",
                        "snippet": f"Deadline: {d}",
                    }
                ]
            },
        ),
    )
    monkeypatch.setattr(
        net_guard,
        "safe_fetch",
        lambda client, url, **kw: (
            url,
            f"<html><body><h1>Django Dev</h1><p>Deadline: {d}</p></body></html>".encode(),
            "text/html",
        ),
    )
    test_res = admin_c.post(
        "/api/admin/sources/test",
        json={"kind": "search_query", "url": "", "config": {"query": "django dhaka"}},
    )
    assert test_res.status_code == 200, test_res.text
    assert set(test_res.json().keys()) >= {"ok", "items", "total", "warnings"}

    # Verify contract keys on /api/admin scout_stats (including queries_today committed + runs_today)
    adm = admin_c.get("/api/admin").json()
    assert set(adm["scout_stats"].keys()) >= {
        "provider",
        "configured",
        "queries_today",
        "runs_today",
        "daily_budget",
        "active_watches",
        "recent_runs",
    }
    assert adm["scout_stats"]["queries_today"] == 1

    # Verify contract keys on /api/state quotas
    st = pro_c.get("/api/state").json()
    assert set(st["quotas"].keys()) >= {
        "agent_runs_used",
        "agent_runs_limit",
        "ai_watches_used",
        "ai_watches_limit",
        "social_captures_used",
        "social_captures_limit",
        "auto_reminders",
        "briefings",
    }


def test_m3_corrupt_png_and_spoofed_pdf_return_400(monkeypatch):
    import subprocess

    m = _mods()
    circular, net_guard = m.circular, m.net_guard
    c = make_client()
    signup(c, "corrupt@example.org", "Corrupt Test")

    # Valid PNG magic header followed by garbage bytes -> 400 (not 500)
    corrupt_png = b"\x89PNG\r\n\x1a\nCORRUPT_NOT_A_REAL_PNG"
    res = c.post(
        "/api/capture",
        json={"image_base64": base64.b64encode(corrupt_png).decode()},
    )
    assert res.status_code == 400

    # Valid PNG but OCR subprocess crashes -> 400 (not 500)
    def fail_ocr(_):
        raise subprocess.CalledProcessError(1, "pdf_reader.py")

    monkeypatch.setattr(circular, "read_pdf", fail_ocr)
    res_ocr = c.post(
        "/api/capture",
        json={"image_base64": base64.b64encode(synthetic_png_bytes()).decode()},
    )
    assert res_ocr.status_code == 400

    # Spoofed URL claiming application/pdf with HTML bytes -> 400
    monkeypatch.setattr(net_guard, "resolve_host_ips", lambda host: ["93.184.216.34"])
    monkeypatch.setattr(
        net_guard,
        "safe_fetch",
        lambda client, url, **kw: (url, b"<html>not pdf</html>", "application/pdf"),
    )
    res_pdf = c.post("/api/capture", json={"url": "https://files.example.org/fake.pdf"})
    assert res_pdf.status_code == 400


def test_h3_m6_telegram_poison_pill_offset_snooze_limit_and_file_path(monkeypatch):
    m = _mods()
    db, messaging, worker, record = m.db, m.messaging, m.worker, m.record
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "fake-token")
    monkeypatch.setenv("TELEGRAM_BOT_NAME", "bot")

    # M6: download_telegram_file rejects path traversal and invalid chars
    for bad_path in ("../etc/passwd", "photos/a?x=1", "photos/bad space.png", ""):
        with pytest.raises(ValueError):
            messaging.download_telegram_file(bad_path)

    admin_c, user_c = make_client(), make_client()
    aid = signup(admin_c, "admin-tg@example.org", "Admin")
    make_admin(aid)
    uid = signup(user_c, "user-tg@example.org", "User TG")

    # Set Free active reminder limit = 1
    assert admin_c.put(
        "/api/admin/plans/free",
        json={"reminder_limit": 1, "email": True, "telegram": True},
    ).status_code == 200

    d = future_day(10)
    with db.Session.begin() as tx:
        u = tx.get(db.User, uid)
        u.tg_chat = "333222"
        u.tg_on = True
        j1, j2 = worker.save_rows(
            tx,
            [
                record("test", "private", "https://example.org/s1", "Role 1", "Org 1", d),
                record("test", "private", "https://example.org/s2", "Role 2", "Org 2", d),
            ],
        )

    # User already has 1 pending reminder -> snooze on j2 must be blocked by reminder_limit!
    assert user_c.post("/api/reminders", json={"job_id": j1.id, "days": 2}).status_code == 200

    bot_calls = []
    # Update 50 is a malformed poison-pill message (chat missing 'id'); Update 51 is valid snooze callback
    events = [
        {"update_id": 50, "message": {"chat": {"type": "private"}, "text": "/status"}},
        {
            "update_id": 51,
            "callback_query": {
                "id": "cb-sn-limit",
                "data": f"cb:sn:{j2.id}:1",
                "message": {"chat": {"id": 333222, "type": "private"}},
            },
        },
    ]

    def fake_bot(method, data):
        if method == "getUpdates":
            return events
        bot_calls.append((method, data))
        return {}

    monkeypatch.setattr(messaging, "bot", fake_bot)
    # Must advance offset past BOTH update 50 (poison pill) and 51!
    assert messaging.telegram_updates(0) == 52
    assert any(
        m_name == "answerCallbackQuery" and "limit" in payload["text"].lower()
        for m_name, payload in bot_calls
    )
    # Verify no snooze reminder was created for j2
    rems = user_c.get("/api/state").json()["reminders"]
    assert len(rems) == 1 and rems[0]["job_id"] == j1.id


def test_b4_agent_scout_does_not_hold_sqlite_write_lock_during_external_io(monkeypatch):
    m = _mods()
    db, net_guard = m.db, m.net_guard
    monkeypatch.setattr(net_guard, "resolve_host_ips", lambda host: ["93.184.216.34"])
    monkeypatch.setenv("SEARCH_PROVIDER", "serper")
    monkeypatch.setenv("SEARCH_API_KEY", "test-key")

    pro_c = make_client()
    uid = signup(pro_c, "nonblock@example.org", "NonBlock")
    make_pro(uid)

    w = pro_c.post(
        "/api/watches",
        json={"name": "Lock Check", "prompt": "FastAPI developer Dhaka", "include_social": False},
    )
    wid = w.json()["watch"]["id"]
    d = future_day(12)
    concurrent_write_ok = []

    def fake_search_post(url, **kwargs):
        # Attempt a separate SQLite IMMEDIATE write transaction right in the middle of Search API I/O!
        # If run_watch held an open write lock, SQLite would immediately fail with OperationalError.
        db_file = str(db.engine.url).replace("sqlite:///", "")
        with sqlite3.connect(db_file, timeout=0.1) as probe:
            probe.execute("BEGIN IMMEDIATE")
            probe.execute(
                "INSERT INTO audit (actor, action, created) VALUES ('probe', 'non-blocking-check', 1)"
            )
            probe.commit()
            concurrent_write_ok.append(True)
        return httpx.Response(
            200,
            request=httpx.Request("POST", url),
            json={
                "organic": [
                    {
                        "title": "FastAPI Dev",
                        "link": "https://careers.example.org/fastapi",
                        "snippet": f"Deadline: {d}",
                    }
                ]
            },
        )

    monkeypatch.setattr(httpx, "post", fake_search_post)
    monkeypatch.setattr(
        net_guard,
        "safe_fetch",
        lambda client, url, **kw: (
            url,
            f"<html><body><h1>FastAPI Dev</h1><p>Deadline: {d}</p></body></html>".encode(),
            "text/html",
        ),
    )

    res = pro_c.post(f"/api/watches/{wid}/run")
    assert res.status_code == 200, res.text
    payload = res.json()
    assert concurrent_write_ok and all(concurrent_write_ok)
    # Exact contract keys on POST /api/watches/{wid}/run
    assert set(payload["run"].keys()) >= {
        "id",
        "status",
        "queries_used",
        "pages_read",
        "jobs_found",
        "error",
        "started",
        "finished",
    }
    assert payload["run"]["jobs_found"] == 1
    assert payload["run"]["error"] is None
    assert "watch" in payload


def test_h2_social_capture_does_not_hold_sqlite_write_lock_during_ocr(monkeypatch):
    m = _mods()
    circular, db = m.circular, m.db
    c = make_client()
    signup(c, "ocr-nonblock@example.org", "OCR NonBlock")
    d = future_day(11)
    probe_writes = []

    def ocr_with_concurrent_sqlite_probe(_data):
        db_file = str(db.engine.url).replace("sqlite:///", "")
        with sqlite3.connect(db_file, timeout=0.05) as probe:
            probe.execute("BEGIN IMMEDIATE")
            probe.execute(
                "INSERT INTO audit (actor, action, created) VALUES ('probe', 'ocr-no-lock', 1)"
            )
            probe.commit()
            probe_writes.append(True)
        return {
            "pages": [
                {
                    "method": "OCR",
                    "confidence": 90,
                    "text": f"Position: QA Engineer\nCompany: Dhaka QA\nDeadline: {d}",
                }
            ],
            "truncated": False,
        }

    monkeypatch.setattr(circular, "read_pdf", ocr_with_concurrent_sqlite_probe)
    res = c.post(
        "/api/capture",
        json={"image_base64": base64.b64encode(synthetic_png_bytes("QA")).decode()},
    )
    assert res.status_code == 200, res.text
    assert probe_writes == [True]
    assert res.json()["job"]["title"] == "QA Engineer"


def test_render_deployment_helpers_health_low_memory_and_admin_bootstrap(monkeypatch):
    m = _mods()
    from sqlalchemy import select

    from app import enrichment, semantic

    db, main = m.db, m.main

    # 1. Neon / Supabase PostgreSQL URL normalization
    assert (
        db.normalize_db_url("postgres://u:p@host/db?sslmode=require")
        == "postgresql+psycopg://u:p@host/db?sslmode=require"
    )
    assert (
        db.normalize_db_url("postgresql://u:p@host/db")
        == "postgresql+psycopg://u:p@host/db"
    )
    assert (
        db.normalize_db_url("postgresql+psycopg://u:p@host/db")
        == "postgresql+psycopg://u:p@host/db"
    )
    assert db.normalize_db_url("sqlite:///tmp/test.db") == "sqlite:///tmp/test.db"

    # 2. JOB_SEMANTIC=0 skips ONNX semantic indexing cleanly
    monkeypatch.setenv("JOB_SEMANTIC", "0")
    assert enrichment.semantic_enabled() is False

    def boom(_titles):
        raise AssertionError("semantic.classify should not run when JOB_SEMANTIC=0")

    monkeypatch.setattr(semantic, "classify", boom)
    enrichment.index_topics()

    # 3. GET / HEAD /health bypasses strict Host check for Render & UptimeRobot probes
    probe_client = TestClient(main.app, base_url="http://10.20.30.40:10000")
    r_get = probe_client.get("/health")
    assert r_get.status_code == 200, r_get.text
    body = r_get.json()
    assert body["ok"] is True
    assert body["service"] == "jobwatch-bd"
    assert body["semantic"] is False
    assert r_get.headers.get("cache-control") == "no-store"

    r_head = probe_client.head("/health")
    assert r_head.status_code == 200

    # Non-health endpoints still reject unexpected Host headers
    assert probe_client.get("/api/state").status_code == 400

    # 4. BOOTSTRAP_ADMIN_EMAIL promotes an existing active account and logs Audit
    c = make_client()
    uid = signup(c, "owner-render@example.org", "Render Owner")
    monkeypatch.setenv("BOOTSTRAP_ADMIN_EMAIL", "  OWNER-RENDER@example.org ")
    main.bootstrap_admin()
    with db.Session() as s:
        u = s.get(db.User, uid)
        assert u.admin is True
        audits = list(s.scalars(select(db.Audit)))
        assert any(
            a.actor == "host env bootstrap" and f"#{uid}" in a.action for a in audits
        )

    # Non-existent email does not auto-create an admin user
    monkeypatch.setenv("BOOTSTRAP_ADMIN_EMAIL", "nobody@example.org")
    main.bootstrap_admin()
    with db.Session() as s:
        assert s.scalar(select(db.User).where(db.User.email == "nobody@example.org")) is None
