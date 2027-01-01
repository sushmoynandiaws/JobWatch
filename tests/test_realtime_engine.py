"""Offline tests for Near-Instant AI Engine: Reverse Streaming RAG, ML Bandit Poller + 304, Live SSE, Exa/WebSub/Diff Webhooks."""

import asyncio
import hashlib
import hmac
import json
import os
import sqlite3
import sys
import tempfile
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import httpx
import numpy as np
import pytest
from fastapi.testclient import TestClient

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
                Path(_STANDALONE_TMP.name) / "realtime_engine.db"
            )
            os.environ["WORKERS"] = "0"
            os.environ["PUBLIC_URL"] = HOST
        from app import (
            bandit_poller,
            db,
            dedup,
            dynamic_sources,
            live_bus,
            main,
            messaging,
            net_guard,
            push_bridges,
            structured_jobs,
            vector_rag,
            worker,
        )
        from app.sources import DH, record

        _MODS = SimpleNamespace(
            bandit_poller=bandit_poller,
            db=db,
            dedup=dedup,
            dynamic_sources=dynamic_sources,
            live_bus=live_bus,
            main=main,
            messaging=messaging,
            net_guard=net_guard,
            push_bridges=push_bridges,
            structured_jobs=structured_jobs,
            vector_rag=vector_rag,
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
    m.live_bus.clear()
    for k in (
        "JOB_AI_PROVIDER",
        "JOB_AI_URL",
        "JOB_AI_KEY",
        "JOB_AI_MODEL",
        "JOB_EMBED_URL",
        "JOB_EMBED_MODEL",
        "CF_AIG_TOKEN",
        "EXA_WEBHOOK_SECRET",
        "WEBSUB_SECRET",
        "INGEST_WEBHOOK_SECRET",
        "SMTP_HOST",
        "TELEGRAM_BOT_TOKEN",
        "VAPID_PUBLIC_KEY",
        "VAPID_PRIVATE_KEY",
        "VAPID_SUBJECT",
    ):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("JOB_AI_PROVIDER", "off")


def make_client(with_csrf: bool = True):
    headers = HEADER if with_csrf else {}
    return TestClient(_mods().main.app, base_url=HOST, headers=headers)


def signup(c, email, name="Test User", password="test-only-passphrase"):
    r = c.post(
        "/api/auth/signup",
        json={"name": name, "email": email, "password": password},
    )
    assert r.status_code == 200, r.text
    return c.get("/api/state").json()["user"]["id"]


def future_day(days=15) -> str:
    return (datetime.now(_mods().DH).date() + timedelta(days=days)).isoformat()


def unit_vec(primary_idx: int, secondary_idx: int | None = None, weight: float = 0.25) -> list[float]:
    arr = np.zeros(_mods().vector_rag.EMBED_DIM, dtype=np.float32)
    arr[primary_idx] = 1.0
    if secondary_idx is not None:
        arr[secondary_idx] = weight
    arr /= float(np.linalg.norm(arr))
    return [round(float(x), 6) for x in arr.tolist()]


def test_reverse_streaming_rag_zero_pii_and_hard_safety_gates(monkeypatch):
    m = _mods()
    monkeypatch.setenv("JOB_AI_PROVIDER", "openai")
    monkeypatch.setenv(
        "JOB_AI_URL",
        "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions",
    )
    monkeypatch.setenv("JOB_AI_KEY", "test-embed-key")
    assert (
        m.vector_rag.embeddings_url()
        == "https://generativelanguage.googleapis.com/v1beta/openai/embeddings"
    )

    # 1. Zero-PII check on user_text_for_embedding
    pii_profile = {
        "name": "Secret Person Name",
        "email": "secret.person@example.org",
        "birth_date": "1998-04-12",
        "tg_chat": "9988776655",
        "note": "Private salary note 120k",
        "sector": "govt",
        "subjects": ["CSE / IT"],
        "degree": "Computer Science",
        "skills": ["Python", "PostgreSQL"],
        "location": "Dhaka",
        "keywords": ["Backend"],
        "goal_prompt": "Distributed systems govt role; call +8801712345678 or secret@example.org",
    }
    embed_str = m.vector_rag.user_text_for_embedding(pii_profile)
    for forbidden in (
        "Secret Person Name",
        "secret.person@example.org",
        "1998-04-12",
        "9988776655",
        "Private salary note",
        "01712345678",
        "secret@example.org",
    ):
        assert forbidden not in embed_str
    assert "Python" in embed_str and "Dhaka" in embed_str
    assert m.vector_rag.user_text_for_embedding({"sector": "all"}) == ""

    # 2. Mock embeddings endpoint + verify NO SQLite write lock is held during embed HTTP call
    db_file = m.db.engine.url.database
    embed_calls: list[list[str]] = []

    def fake_post(self, url, *, headers=None, json=None, **kwargs):
        assert url == "https://generativelanguage.googleapis.com/v1beta/openai/embeddings"
        assert json["dimensions"] == 768
        # Probe SQLite write lock: must succeed immediately during external HTTP call!
        conn = sqlite3.connect(db_file, timeout=0.05)
        try:
            conn.execute("BEGIN IMMEDIATE")
            conn.rollback()
        finally:
            conn.close()

        inputs = json["input"]
        embed_calls.append(inputs)
        data = []
        for idx, text_val in enumerate(inputs):
            lower = text_val.lower()
            if any(w in lower for w in ("distributed", "cloud", "systems", "infrastructure")):
                v = unit_vec(5, 6, 0.2)
            else:
                v = unit_vec(100)
            data.append({"index": idx, "embedding": v})
        return httpx.Response(
            200,
            json={"data": data},
            request=httpx.Request("POST", url),
        )

    monkeypatch.setattr(httpx.Client, "post", fake_post)

    # Create 5 users with identical semantic vector, differing only in hard eligibility rules:
    # u_eligible: govt, grade 9, age ok, CGPA ok, literal keywords DON'T match job title -> MUST alert!
    # u_wrong_sector: private only -> MUST NOT alert
    # u_wrong_grade: govt grade 10 (job is grade 9) -> MUST NOT alert
    # u_over_age: govt birth_date 1984-01-01 (age > 32) -> MUST NOT alert
    # u_low_cgpa: govt CGPA 2.60 (circular requires 3.50) -> MUST NOT alert
    c = make_client()
    base_profile = {
        "sector": "govt",
        "subjects": [],
        "grade": 9,
        "location": "Dhaka",
        "keywords": ["RustCompiler"],  # Intentionally absent from job text so only vector matches!
        "alerts": True,
        "degree": "",
        "cgpa": 3.70,
        "experience": None,
        "review_alerts": False,
        "goal_prompt": "Cloud infrastructure and distributed systems specialist",
        "birth_date": "1998-01-01",
        "age_quota": "general",
        "skills": ["Linux"],
    }
    uids = {}
    configs = {
        "eligible": base_profile,
        "wrong_sector": {**base_profile, "sector": "private"},
        "wrong_grade": {**base_profile, "grade": 10},
        "over_age": {**base_profile, "birth_date": "1984-01-01"},
        "low_cgpa": {**base_profile, "cgpa": 2.60},
    }
    with m.db.Session.begin() as tx:
        for label, prof in configs.items():
            u = m.db.User(
                email=f"{label}@example.org",
                name=label,
                password="x",
                active=True,
                profile=prof,
            )
            tx.add(u)
            tx.flush()
            uids[label] = u.id

    for uid in uids.values():
        assert m.vector_rag.sync_user_vector(uid) is True
    calls_after_sync = len(embed_calls)
    # Second sync with unchanged fingerprint hits cache (0 extra upstream calls)
    assert m.vector_rag.sync_user_vector(uids["eligible"]) is True
    assert len(embed_calls) == calls_after_sync

    # Insert public govt Grade 9 job with verified PDF requiring CGPA 3.50 and Age 18-32
    day = future_day(20)
    row = m.record(
        "BITAC · Teletalk",
        "govt",
        "https://bitac.teletalk.com.bd/cloud-systems-2027",
        "Cloud Systems Architect",
        "BITAC",
        day,
        location="Dhaka",
        info="Grade 9 · Distributed cloud infrastructure · Age 18-32 as on 2027-01-01",
        grade=9,
    )
    with m.db.Session.begin() as tx:
        job = m.db.Job(**row)
        tx.add(job)
        tx.flush()
        tx.add(
            m.db.Analysis(
                job_id=job.id,
                pdf={
                    "status": "evidence",
                    "method": "PDF",
                    "page": 1,
                    "quote": "Minimum CGPA of 3.50 out of 4.00 required. Age 18-32 years.",
                },
                checked=m.db.now(),
            )
        )
        jid = job.id

    alerted = m.vector_rag.reverse_match_job(jid, threshold=0.72)
    assert alerted == 1

    with m.db.Session() as rdb:
        notices = list(
            rdb.scalars(
                m.db.select(m.db.Notice).where(
                    m.db.Notice.kind == "match", m.db.Notice.job_id == jid
                )
            )
        )
        assert [n.user_id for n in notices] == [uids["eligible"]]
        assert notices[0].title.startswith("AI Match · ")
        assert "AI Vector Match" in notices[0].body

    # Verify /api/state surfaces vector RAG flags and job vector count
    st = c.get("/api/state").json()
    assert st["config"]["vector_rag"] is True
    assert st["config"]["live_sse"] is True
    assert st["ai"]["vector_jobs"] == 1
    assert st["ai"]["vector_backend"] == "numpy"


def test_bandit_poller_tightens_hot_backs_off_quiet_and_304_skips_parse(monkeypatch):
    m = _mods()
    bp = m.bandit_poller

    # Time bucket verification (Asia/Dhaka)
    sun_work = int(datetime(2027, 1, 3, 11, 0, tzinfo=m.DH).timestamp())  # Sunday 11:00
    sun_eve = int(datetime(2027, 1, 3, 21, 0, tzinfo=m.DH).timestamp())   # Sunday 21:00
    fri_day = int(datetime(2027, 1, 1, 14, 0, tzinfo=m.DH).timestamp())   # Friday 14:00
    assert bp.time_bucket(sun_work) == "bd_work"
    assert bp.time_bucket(sun_eve) == "bd_evening"
    assert bp.time_bucket(fri_day) == "bd_off"

    # Hot source: 12 consecutive runs discovering jobs -> posterior rate >= 0.85 and tightens <= 15 min
    hot_cfg: dict = {"org": "Hot Portal"}
    orig_ref = hot_cfg
    for _ in range(12):
        hot_cfg = bp.record_outcome(
            hot_cfg,
            new_jobs=3,
            base_interval_min=60,
            etag='"v1"',
            current_ts=sun_work,
        )
    assert orig_ref == {"org": "Hot Portal"}  # Never mutated in-place
    hot_samples = sorted(
        bp.record_outcome(
            hot_cfg, new_jobs=3, base_interval_min=60, current_ts=sun_work
        )["_bandit"]["interval_min"]
        for _ in range(15)
    )
    assert hot_samples[len(hot_samples) // 2] <= 15
    assert (
        hot_cfg["_bandit"]["next_due"] - sun_work
        == hot_cfg["_bandit"]["interval_min"] * 60
    )
    assert bp.bandit_summary(hot_cfg, current_ts=sun_work)["bandit_rate"] >= 0.85

    # Quiet / 304 source: 12 consecutive empty/304 runs -> posterior rate <= 0.15 and backs off >= 60 min
    quiet_cfg: dict = {}
    for _ in range(12):
        quiet_cfg = bp.record_outcome(
            quiet_cfg,
            new_jobs=0,
            base_interval_min=30,
            etag='"stable"',
            not_modified=True,
            current_ts=sun_work,
        )
    quiet_samples = sorted(
        bp.record_outcome(
            quiet_cfg,
            new_jobs=0,
            base_interval_min=30,
            not_modified=True,
            current_ts=sun_work,
        )["_bandit"]["interval_min"]
        for _ in range(15)
    )
    assert quiet_samples[len(quiet_samples) // 2] >= 60
    assert (
        quiet_cfg["_bandit"]["next_due"] - sun_work
        == quiet_cfg["_bandit"]["interval_min"] * 60
    )
    assert bp.bandit_summary(quiet_cfg, current_ts=sun_work)["bandit_rate"] <= 0.15

    # Test real HTTP 304 flow through safe_fetch_conditional + worker.sync_custom_sources()
    monkeypatch.setattr(m.net_guard, "resolve_host_ips", lambda host: ["93.184.216.34"])
    day = future_day(18)
    rss_xml = f"""<?xml version="1.0" encoding="UTF-8"?>
    <rss version="2.0"><channel><title>BD Tech</title>
    <item>
      <title>Senior Python Developer</title>
      <link>https://jobs.example.org/python-1</link>
      <description>Dhaka · Deadline: {day}</description>
    </item>
    </channel></rss>""".encode()

    seen_if_none_match: list[str | None] = []
    xml_parse_calls = 0
    real_safe_xml = m.dynamic_sources._safe_xml_root

    def counting_xml(data: bytes):
        nonlocal xml_parse_calls
        xml_parse_calls += 1
        return real_safe_xml(data)

    monkeypatch.setattr(m.dynamic_sources, "_safe_xml_root", counting_xml)

    def handler(request: httpx.Request) -> httpx.Response:
        inm = request.headers.get("if-none-match")
        seen_if_none_match.append(inm)
        if inm == '"etag-abc"':
            return httpx.Response(304, headers={"ETag": '"etag-abc"'})
        return httpx.Response(
            200,
            content=rss_xml,
            headers={
                "Content-Type": "application/rss+xml",
                "ETag": '"etag-abc"',
                "Last-Modified": "Wed, 01 Jan 2027 00:00:00 GMT",
            },
        )

    mock_transport = httpx.MockTransport(handler)
    monkeypatch.setattr(
        m.net_guard,
        "new_safe_client",
        lambda **kw: httpx.Client(transport=mock_transport, trust_env=False),
    )

    with m.db.Session.begin() as tx:
        tx.add(
            m.db.Source(
                name="Bandit RSS",
                url="https://jobs.example.org/feed.xml",
                kind="rss",
                sector="private",
                interval_min=30,
                enabled=True,
                custom=True,
                config={},
            )
        )

    # First sync: 200 OK -> parses XML once, saves ETag + bandit state
    new_ids = m.worker.sync_custom_sources(trigger_match=False)
    assert len(new_ids) == 1
    assert xml_parse_calls == 1
    assert seen_if_none_match == [None]

    # Force next_due into the past so second sync runs and sends If-None-Match
    with m.db.Session.begin() as tx:
        src = tx.get(m.db.Source, "Bandit RSS")
        assert src.count == 1
        assert src.error is None
        assert src.config["_bandit"]["etag"] == '"etag-abc"'
        cfg = dict(src.config)
        b = dict(cfg["_bandit"])
        b["next_due"] = m.db.now() - 10
        cfg["_bandit"] = b
        src.config = cfg

    new_ids_2 = m.worker.sync_custom_sources(trigger_match=False)
    assert new_ids_2 == []
    assert seen_if_none_match == [None, '"etag-abc"']
    # Critical: XML parser was NEVER invoked on 304 Not Modified!
    assert xml_parse_calls == 1

    with m.db.Session() as rdb:
        src = rdb.get(m.db.Source, "Bandit RSS")
        assert src.error is None
        assert src.count == 1  # Preserved previous count cleanly

    # Verify /api/state exposes bandit next_due & bandit_rate and hides internal _bandit key
    c = make_client()
    sources = {s["name"]: s for s in c.get("/api/state").json()["sources"]}
    assert sources["Bandit RSS"]["next_due"] is not None
    assert isinstance(sources["Bandit RSS"]["bandit_rate"], float)
    assert "_bandit" not in sources["Bandit RSS"]["config"]


def test_live_bus_privacy_isolation_caps_and_sse_stream():
    m = _mods()
    bus = m.live_bus

    async def run_bus_checks():
        async with (
            bus.subscribe(10, "u:10") as (q_a, _),
            bus.subscribe(20, "u:20") as (q_b, _),
        ):
            # Public job reaches both subscribers
            sent = bus.publish_job(
                {
                    "id": "pub-1",
                    "title": "Data Analyst",
                    "org": "BRAC",
                    "source": "Feed",
                    "sector": "private",
                    "scope": "public",
                }
            )
            assert sent == 2
            ev_a = await asyncio.wait_for(q_a.get(), timeout=1.0)
            ev_b = await asyncio.wait_for(q_b.get(), timeout=1.0)
            assert ev_a[0] == "job" and ev_a[1]["id"] == "pub-1"
            assert ev_b[0] == "job" and ev_b[1]["id"] == "pub-1"

            # Personal job is NEVER broadcast!
            assert (
                bus.publish_job(
                    {
                        "id": "priv-1",
                        "title": "Private FB Capture",
                        "org": "Secret",
                        "scope": "personal",
                    }
                )
                == 0
            )
            assert q_a.empty() and q_b.empty()

            # Personal notice goes STRICTLY to user 10, NEVER user 20!
            assert (
                bus.publish_notice(
                    10, {"id": 99, "kind": "match", "title": "Private Match", "job_id": "pub-1"}
                )
                == 1
            )
            notice_a = await asyncio.wait_for(q_a.get(), timeout=1.0)
            assert notice_a == (
                "notice",
                {"id": 99, "kind": "match", "title": "Private Match", "job_id": "pub-1"},
            )
            assert q_b.empty()

            # Per-client cap = 3 (4th raises TooManySubscribers)
            _q2, un2 = bus.register(10, "u:10")
            _q3, un3 = bus.register(10, "u:10")
            try:
                with pytest.raises(bus.TooManySubscribers):
                    bus.register(10, "u:10")
            finally:
                un2()
                un3()

            # Overflow drops oldest without blocking
            for idx in range(bus.QUEUE_MAXSIZE + 5):
                bus.publish_job(
                    {"id": f"j-{idx}", "title": "T", "org": "O", "scope": "public"}
                )
            await asyncio.sleep(0.01)
            assert q_a.qsize() == bus.QUEUE_MAXSIZE

        assert bus.subscriber_count() == 0

    asyncio.run(run_bus_checks())

    # End-to-end SSE /api/stream check via direct ASGI harness (avoids httpx ASGITransport buffering)
    async def run_sse_asgi():
        disconnect_ev = asyncio.Event()
        sent_messages: list[dict] = []
        ready_ev = asyncio.Event()
        job_ev = asyncio.Event()
        start_msg: dict = {}

        async def receive():
            await disconnect_ev.wait()
            return {"type": "http.disconnect"}

        async def send(message: dict):
            sent_messages.append(message)
            if message["type"] == "http.response.start":
                start_msg.update(message)
            elif message["type"] == "http.response.body":
                text_chunk = message.get("body", b"").decode("utf-8", errors="replace")
                if "event: ready" in text_chunk:
                    ready_ev.set()
                if "event: job" in text_chunk:
                    job_ev.set()

        scope = {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": "GET",
            "scheme": "http",
            "path": "/api/stream",
            "raw_path": b"/api/stream",
            "query_string": b"",
            "headers": [(b"host", b"127.0.0.1:8765")],
            "client": ("127.0.0.1", 55555),
            "server": ("127.0.0.1", 8765),
        }
        task = asyncio.create_task(m.main.app(scope, receive, send))
        try:
            await asyncio.wait_for(ready_ev.wait(), timeout=2.0)
            assert start_msg["status"] == 200
            hdrs = {k.decode().lower(): v.decode() for k, v in start_msg["headers"]}
            assert hdrs["content-type"].startswith("text/event-stream")
            assert hdrs["cache-control"] == "no-cache"
            assert hdrs["x-accel-buffering"] == "no"

            # Publish a new public job via dedup -> triggers live_bus.publish_job
            row = m.record(
                "Live Source",
                "private",
                "https://jobs.example.org/sse-job",
                "Backend Engineer",
                "Dhaka Labs",
                future_day(12),
            )
            with m.db.Session.begin() as tx:
                m.dedup.upsert_canonical_job(tx, row)

            await asyncio.wait_for(job_ev.wait(), timeout=2.0)
            body_chunks = [
                msg.get("body", b"").decode("utf-8", errors="replace")
                for msg in sent_messages
                if msg["type"] == "http.response.body"
            ]
            job_chunk = next(c for c in body_chunks if "event: job" in c)
            data_line = next(
                ln for ln in job_chunk.splitlines() if ln.startswith("data: ")
            )
            payload = json.loads(data_line.removeprefix("data: "))
            assert payload["title"] == "Backend Engineer"
            assert payload["org"] == "Dhaka Labs"
        finally:
            disconnect_ev.set()
            await asyncio.wait_for(task, timeout=2.0)

    asyncio.run(run_sse_asgi())
    assert bus.subscriber_count() == 0


def test_exa_monitors_webhook_hmac_replay_and_ingest(monkeypatch):
    m = _mods()
    monkeypatch.setattr(m.net_guard, "resolve_host_ips", lambda host: ["93.184.216.34"])
    ext_client = make_client(with_csrf=False)

    # 503 when unconfigured
    raw = json.dumps({"type": "webset.item.created", "data": {}}).encode()
    assert (
        ext_client.post(
            "/api/webhooks/exa",
            content=raw,
            headers={"Exa-Signature": "t=1,v1=deadbeef"},
        ).status_code
        == 503
    )

    secret = "exa-super-secret-2027"
    monkeypatch.setenv("EXA_WEBHOOK_SECRET", secret)

    day = future_day(22)
    payload = {
        "type": "webset.item.created",
        "data": {
            "url": "https://careers.bkash.example.org/jobs/ml-engineer",
            "title": "Senior Machine Learning Engineer",
            "text": (
                f"Senior Machine Learning Engineer at bKash Limited.\n"
                f"Location: Dhaka\nApplication Deadline: {day}\n"
                f"Apply at https://careers.bkash.example.org/jobs/ml-engineer"
            ),
        },
    }
    body = json.dumps(payload).encode("utf-8")

    def sign(ts: int, data: bytes = body) -> str:
        sig = hmac.new(
            secret.encode(), f"{ts}.".encode() + data, hashlib.sha256
        ).hexdigest()
        return f"t={ts},v1={sig}"

    # 401 on invalid signature
    assert (
        ext_client.post(
            "/api/webhooks/exa",
            content=body,
            headers={"Exa-Signature": f"t={m.db.now()},v1=0000bad"},
        ).status_code
        == 401
    )

    # 401 on expired timestamp (> 300s replay attack)
    old_ts = m.db.now() - 400
    assert (
        ext_client.post(
            "/api/webhooks/exa",
            content=body,
            headers={"Exa-Signature": sign(old_ts)},
        ).status_code
        == 401
    )

    # 200 on valid fresh signature (no x-jobwatch header needed!)
    now_ts = m.db.now()
    r1 = ext_client.post(
        "/api/webhooks/exa",
        content=body,
        headers={"Exa-Signature": sign(now_ts), "Content-Type": "application/json"},
    )
    assert r1.status_code == 200, r1.text
    d1 = r1.json()
    assert d1["ok"] is True and d1["ingested"] == 1 and d1["merged"] == 0

    # Repeat push dedups cleanly into existing canonical job
    r2 = ext_client.post(
        "/api/webhooks/exa",
        content=body,
        headers={"Exa-Signature": sign(now_ts), "Content-Type": "application/json"},
    )
    assert r2.status_code == 200
    d2 = r2.json()
    assert d2["ingested"] == 0 and d2["merged"] == 1 and d2["job_ids"] == d1["job_ids"]


def test_w3c_websub_handshake_hmac_and_atom_push(monkeypatch):
    m = _mods()
    monkeypatch.setattr(m.net_guard, "resolve_host_ips", lambda host: ["93.184.216.34"])
    ext_client = make_client(with_csrf=False)

    # 503 when unconfigured
    assert (
        ext_client.get(
            "/api/webhooks/websub",
            params={
                "hub.mode": "subscribe",
                "hub.topic": "https://feeds.example.org/jobs.atom",
                "hub.challenge": "abc123",
            },
        ).status_code
        == 503
    )

    secret = "websub-hub-secret-2027"
    monkeypatch.setenv("WEBSUB_SECRET", secret)

    # Unregistered topic -> 404
    assert (
        ext_client.get(
            "/api/webhooks/websub",
            params={
                "hub.mode": "subscribe",
                "hub.topic": "https://unregistered.example.org/feed.atom",
                "hub.challenge": "xyz789",
            },
        ).status_code
        == 404
    )

    # Register active source -> GET returns exact PlainTextResponse challenge
    topic_url = "https://feeds.example.org/bd-jobs.atom"
    with m.db.Session.begin() as tx:
        tx.add(
            m.db.Source(
                name="BD Atom Feed",
                url=topic_url,
                kind="rss",
                sector="govt",
                enabled=True,
                custom=True,
                config={},
            )
        )
    r_verify = ext_client.get(
        "/api/webhooks/websub",
        params={
            "hub.mode": "subscribe",
            "hub.topic": topic_url,
            "hub.challenge": "challenge-token-98765",
        },
    )
    assert r_verify.status_code == 200
    assert r_verify.text == "challenge-token-98765"

    # POST with bad HMAC -> 403
    day = future_day(19)
    atom_xml = f"""<?xml version="1.0" encoding="utf-8"?>
    <feed xmlns="http://www.w3.org/2005/Atom">
      <title>BD Atom Feed</title>
      <entry>
        <title>Assistant Statistical Officer</title>
        <link href="https://bbs.gov.bd/jobs/aso-2027" rel="alternate"/>
        <summary>Bangladesh Bureau of Statistics · Grade 9 · Deadline: {day}</summary>
      </entry>
    </feed>""".encode()

    assert (
        ext_client.post(
            "/api/webhooks/websub",
            content=atom_xml,
            headers={"X-Hub-Signature-256": "sha256=deadbeef"},
        ).status_code
        == 403
    )

    # POST with valid X-Hub-Signature-256 -> 202 Accepted and persists canonical job
    sig256 = "sha256=" + hmac.new(secret.encode(), atom_xml, hashlib.sha256).hexdigest()
    r_push = ext_client.post(
        "/api/webhooks/websub",
        content=atom_xml,
        headers={
            "X-Hub-Signature-256": sig256,
            "Link": f'<{topic_url}>; rel="self", <https://pubsubhubbub.appspot.com/>; rel="hub"',
            "Content-Type": "application/atom+xml",
        },
    )
    assert r_push.status_code == 202

    with m.db.Session() as rdb:
        jobs = list(rdb.scalars(m.db.select(m.db.Job).where(m.db.Job.scope == "public")))
        assert len(jobs) == 1
        assert jobs[0].title == "Assistant Statistical Officer"
        assert jobs[0].source == "BD Atom Feed"
        assert jobs[0].sector == "govt"
        assert jobs[0].trust_tier == "official"

    # DTD bomb XML -> 400
    evil_xml = b'<?xml version="1.0"?><!DOCTYPE x [<!ENTITY a "boom">]><feed/>'
    evil_sig = "sha256=" + hmac.new(secret.encode(), evil_xml, hashlib.sha256).hexdigest()
    assert (
        ext_client.post(
            "/api/webhooks/websub",
            content=evil_xml,
            headers={"X-Hub-Signature-256": evil_sig},
        ).status_code
        == 400
    )


def test_firecrawl_and_changedetection_diff_webhooks_and_ssrf_block(monkeypatch):
    m = _mods()
    monkeypatch.setattr(m.net_guard, "resolve_host_ips", lambda host: ["93.184.216.34"])
    secret = "ingest-diff-secret-2027"
    monkeypatch.setenv("INGEST_WEBHOOK_SECRET", secret)
    ext_client = make_client(with_csrf=False)
    day = future_day(17)

    def post_signed(payload: dict):
        raw = json.dumps(payload).encode("utf-8")
        sig = "sha256=" + hmac.new(secret.encode(), raw, hashlib.sha256).hexdigest()
        return ext_client.post(
            "/api/webhooks/ingest",
            content=raw,
            headers={"X-JobWatch-Signature": sig, "Content-Type": "application/json"},
        )

    # 1. Firecrawl /monitor unified diff: ingests added legitimate job, skips removed (-) line, blocks scam (+) line
    fc_payload = {
        "data": {
            "url": "https://careers.pathao.example.org/openings",
            "changeTracking": {
                "diff": {
                    "text": (
                        f"- Old Removed Role at Pathao · Deadline: {day}\n"
                        f"+ Senior Backend Engineer at Pathao · Dhaka · Deadline: {day}\n"
                        f"+ Easy Typing Job · Send 500 tk via bKash 01711112222 registration fee · Deadline: {day}\n"
                    )
                }
            },
        }
    }
    r_fc = post_signed(fc_payload)
    assert r_fc.status_code == 200, r_fc.text
    d_fc = r_fc.json()
    assert d_fc["ok"] is True
    assert d_fc["ingested"] == 1
    assert d_fc["scams_blocked"] == 1

    with m.db.Session() as rdb:
        titles = [j.title for j in rdb.scalars(m.db.select(m.db.Job))]
        assert any("Senior Backend Engineer" in t for t in titles)
        assert not any("Old Removed Role" in t for t in titles)
        assert not any("Typing Job" in t for t in titles)

    # 2. changedetection.io payload with valid public URL -> ingests cleanly
    cd_payload = {
        "watch_url": "https://careers.shopup.example.org/jobs",
        "watch_title": "ShopUp Careers",
        "diff": (
            f"@@ -1,1 +1,2 @@\n"
            f"+ Product Manager at ShopUp · Location: Dhaka · Last date to apply: {day}\n"
        ),
    }
    r_cd = post_signed(cd_payload)
    assert r_cd.status_code == 200, r_cd.text
    assert r_cd.json()["ingested"] == 1

    # 3. changedetection.io SSRF URL (127.0.0.1) -> 400 blocked!
    ssrf_payload = {
        "watch_url": "https://127.0.0.1/internal-jobs",
        "watch_title": "Internal",
        "diff": f"+ Secret Admin Role · Deadline: {day}",
    }
    assert post_signed(ssrf_payload).status_code == 400


def test_b1_sse_releases_db_connection_for_anon_and_signed_in():
    m = _mods()
    c = make_client()
    uid = signup(c, "sse.pool@example.org", name="SSE Pool")
    cookie_val = c.cookies.get(m.main.COOKIE)
    assert cookie_val

    async def verify_zero_checkedout(cookie_header: bytes | None, expect_user: bool):
        disconnect_ev = asyncio.Event()
        ready_ev = asyncio.Event()
        ready_body = []

        async def receive():
            await disconnect_ev.wait()
            return {"type": "http.disconnect"}

        async def send(message: dict):
            if message["type"] == "http.response.body":
                chunk = message.get("body", b"").decode("utf-8", errors="replace")
                if "event: ready" in chunk:
                    ready_body.append(chunk)
                    ready_ev.set()

        headers = [(b"host", b"127.0.0.1:8765")]
        if cookie_header is not None:
            headers.append((b"cookie", cookie_header))
        scope = {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": "GET",
            "scheme": "http",
            "path": "/api/stream",
            "raw_path": b"/api/stream",
            "query_string": b"",
            "headers": headers,
            "client": ("127.0.0.1", 55556),
            "server": ("127.0.0.1", 8765),
        }
        task = asyncio.create_task(m.main.app(scope, receive, send))
        try:
            await asyncio.wait_for(ready_ev.wait(), timeout=2.0)
            # Critical B1 check: ZERO SQLAlchemy connections checked out while SSE is open!
            assert m.db.engine.pool.checkedout() == 0
            data_line = next(
                ln for ln in ready_body[0].splitlines() if ln.startswith("data: ")
            )
            assert json.loads(data_line.removeprefix("data: "))["user"] is expect_user
            if expect_user:
                assert (
                    m.live_bus.publish_notice(
                        uid, {"id": 7, "kind": "match", "title": "Ping", "job_id": None}
                    )
                    == 1
                )
        finally:
            disconnect_ev.set()
            await asyncio.wait_for(task, timeout=2.0)

    asyncio.run(verify_zero_checkedout(None, False))
    asyncio.run(
        verify_zero_checkedout(f"{m.main.COOKIE}={cookie_val}".encode(), True)
    )
    assert m.live_bus.subscriber_count() == 0


def test_h2_exa_unicode_and_oversized_timestamp_return_401(monkeypatch):
    m = _mods()
    monkeypatch.setenv("EXA_WEBHOOK_SECRET", "exa-ts-secret")
    ext_client = make_client(with_csrf=False)
    raw = json.dumps({"type": "webset.item.created", "data": {}}).encode()

    # Unicode superscript digit '²' passes str.isdigit() in Python — must return False / HTTP 401
    assert m.push_bridges.verify_exa_signature(raw, "t=²,v1=abcdef", "exa-ts-secret") is False
    # Also test raw Latin-1 wire header byte 0xb2 directly through ASGI (as uvicorn delivers it)
    async def post_latin1_header() -> int:
        sent_status = 0
        body_sent = False

        async def receive():
            nonlocal body_sent
            if not body_sent:
                body_sent = True
                return {"type": "http.request", "body": raw, "more_body": False}
            return {"type": "http.disconnect"}

        async def send(msg: dict):
            nonlocal sent_status
            if msg["type"] == "http.response.start":
                sent_status = msg["status"]

        scope = {
            "type": "http",
            "asgi": {"version": "3.0"},
            "http_version": "1.1",
            "method": "POST",
            "scheme": "http",
            "path": "/api/webhooks/exa",
            "raw_path": b"/api/webhooks/exa",
            "query_string": b"",
            "headers": [
                (b"host", b"127.0.0.1:8765"),
                (b"content-type", b"application/json"),
                (b"exa-signature", "t=²,v1=abcdef".encode("latin-1")),
            ],
            "client": ("127.0.0.1", 55557),
            "server": ("127.0.0.1", 8765),
        }
        await m.main.app(scope, receive, send)
        return sent_status

    assert asyncio.run(post_latin1_header()) == 401

    # 5000-digit timestamp would trigger ValueError in int() — must return 401, not 500
    r_huge = ext_client.post(
        "/api/webhooks/exa",
        content=raw,
        headers={"Exa-Signature": f"t={'9' * 5000},v1=abcdef"},
    )
    assert r_huge.status_code == 401


def test_h3_ssrf_guards_on_embeddings_url_and_jsonld_url(monkeypatch):
    m = _mods()
    monkeypatch.setenv("JOB_AI_PROVIDER", "openai")
    monkeypatch.setenv("JOB_AI_KEY", "test-key")

    for bad_url in (
        "https://127.0.0.1/embeddings",
        "https://localhost/embeddings",
        "https://169.254.169.254/latest/meta-data",
        "https://api.example.com:8443/embeddings",
        "https://api.example.com/embeddings?key=leak",
        "http://api.example.com/embeddings",
    ):
        monkeypatch.setenv("JOB_EMBED_URL", bad_url)
        assert m.vector_rag.embeddings_url() is None, f"Should reject {bad_url}"

    monkeypatch.setenv("JOB_EMBED_URL", "https://api.example.com/v1/embeddings")
    assert m.vector_rag.embeddings_url() == "https://api.example.com/v1/embeddings"

    # JSON-LD item url pointing to loopback falls back to safe page_url
    day = future_day(20)
    html = f"""<html><head><script type="application/ld+json">
    {{
      "@context": "https://schema.org",
      "@type": "JobPosting",
      "title": "Platform Engineer",
      "hiringOrganization": {{"@type": "Organization", "name": "Safe Corp"}},
      "validThrough": "{day}",
      "url": "https://127.0.0.1/admin-secret"
    }}
    </script></head></html>"""
    rows = m.structured_jobs.extract_jsonld_jobs(
        html, "https://careers.safecorp.example.org/jobs", "Safe Corp"
    )
    assert len(rows) == 1
    assert rows[0]["url"] == "https://careers.safecorp.example.org/jobs"


def test_h4_reverse_rag_respects_review_alerts_and_literal_match_precedence(monkeypatch):
    m = _mods()
    monkeypatch.setenv("JOB_AI_PROVIDER", "openai")
    monkeypatch.setenv("JOB_AI_URL", "https://api.example.com/v1/chat/completions")
    monkeypatch.setenv("JOB_AI_KEY", "test-embed-key")

    def fake_post(self, url, *, headers=None, json=None, **kwargs):
        data = [{"index": i, "embedding": unit_vec(9)} for i in range(len(json["input"]))]
        return httpx.Response(200, json={"data": data}, request=httpx.Request("POST", url))

    monkeypatch.setattr(httpx.Client, "post", fake_post)

    # User A: review_alerts=False, requires degree="Economics" (missing in job -> review=["degree"]) -> SKIPPED
    # User B: review_alerts=True, same missing degree -> alerted with "Check requirements · AI Match · ..."
    # User C: literal keyword match -> worker.match_all() runs BEFORE reverse_match_many() and sends normal match (not AI Match)
    base = {
        "sector": "private",
        "subjects": [],
        "grade": 0,
        "location": "",
        "keywords": ["NoLiteralHit"],
        "alerts": True,
        "degree": "Economics",
        "cgpa": None,
        "experience": None,
        "goal_prompt": "Data science and analytics",
        "skills": [],
    }
    with m.db.Session.begin() as tx:
        ua = m.db.User(
            email="rev.off@example.org",
            name="A",
            password="x",
            active=True,
            profile={**base, "review_alerts": False},
        )
        ub = m.db.User(
            email="rev.on@example.org",
            name="B",
            password="x",
            active=True,
            profile={**base, "review_alerts": True},
        )
        uc = m.db.User(
            email="literal@example.org",
            name="C",
            password="x",
            active=True,
            profile={
                **base,
                "degree": "",
                "keywords": ["Analytics"],
                "review_alerts": False,
            },
        )
        tx.add_all([ua, ub, uc])
        tx.flush()
        uid_a, uid_b, uid_c = ua.id, ub.id, uc.id

    for uid in (uid_a, uid_b, uid_c):
        assert m.vector_rag.sync_user_vector(uid) is True

    row = m.record(
        "Tech Board",
        "private",
        "https://jobs.example.org/analytics-lead",
        "Analytics Lead",
        "Dhaka Tech",
        future_day(18),
        location="Dhaka",
        info="Lead analytics pipelines in Dhaka.",
    )
    with m.db.Session.begin() as tx:
        job = m.db.Job(**row)
        tx.add(job)
        tx.flush()
        jid = job.id

    # Run in the enforced H4 order: literal match_all() first, then reverse_match_many()
    m.worker.match_all()
    m.vector_rag.reverse_match_many([jid])

    with m.db.Session() as rdb:
        by_user = {
            n.user_id: n
            for n in rdb.scalars(
                m.db.select(m.db.Notice).where(
                    m.db.Notice.kind == "match", m.db.Notice.job_id == jid
                )
            )
        }
        assert uid_a not in by_user
        assert uid_b in by_user
        assert by_user[uid_b].title.startswith("Check requirements · AI Match · ")
        assert uid_c in by_user
        assert by_user[uid_c].title == "Analytics Lead"


def test_h5_deferred_live_events_discarded_on_rollback_and_sent_on_commit():
    m = _mods()
    bus = m.live_bus

    with m.db.Session.begin() as tx:
        u = m.db.User(
            email="rollback.sse@example.org",
            name="RB",
            password="x",
            active=True,
            profile={},
        )
        tx.add(u)
        tx.flush()
        uid = u.id

    async def check_commit_vs_rollback():
        async with bus.subscribe(uid, f"u:{uid}") as (q, _):
            # 1. Rolled-back transaction must emit ZERO job or notice events
            try:
                with m.db.Session.begin() as tx:
                    usr = tx.get(m.db.User, uid)
                    row = m.record(
                        "Ghost Source",
                        "private",
                        "https://jobs.example.org/ghost-1",
                        "Ghost Engineer",
                        "Ghost Corp",
                        future_day(14),
                    )
                    job, _, _ = m.dedup.upsert_canonical_job(tx, row)
                    m.messaging.notify(
                        tx, usr, f"ghost:{job.id}", "match", "Ghost Match", "Body", job
                    )
                    raise RuntimeError("force rollback")
            except RuntimeError:
                pass

            await asyncio.sleep(0.02)
            assert q.empty()

            # 2. Committed transaction must emit BOTH job and notice events
            with m.db.Session.begin() as tx:
                usr = tx.get(m.db.User, uid)
                row = m.record(
                    "Real Source",
                    "private",
                    "https://jobs.example.org/real-1",
                    "Real Engineer",
                    "Real Corp",
                    future_day(14),
                )
                job, _, _ = m.dedup.upsert_canonical_job(tx, row)
                m.messaging.notify(
                    tx, usr, f"real:{job.id}", "match", "Real Match", "Body", job
                )

            ev1 = await asyncio.wait_for(q.get(), timeout=1.0)
            ev2 = await asyncio.wait_for(q.get(), timeout=1.0)
            kinds = {ev1[0], ev2[0]}
            assert kinds == {"job", "notice"}

    asyncio.run(check_commit_vs_rollback())


def test_m1_websub_sha256_in_x_hub_signature_and_m2_firecrawl_markdown_bullets_and_m4_header_sanitize(
    monkeypatch,
):
    m = _mods()
    monkeypatch.setattr(m.net_guard, "resolve_host_ips", lambda host: ["93.184.216.34"])
    ext_client = make_client(with_csrf=False)
    day = future_day(16)

    # M1: W3C WebSub POST using X-Hub-Signature: sha256=<hex> -> 202 Accepted
    ws_secret = "websub-m1-secret"
    monkeypatch.setenv("WEBSUB_SECRET", ws_secret)
    atom_xml = f"""<?xml version="1.0" encoding="utf-8"?>
    <feed xmlns="http://www.w3.org/2005/Atom">
      <entry>
        <title>Systems Analyst</title>
        <link href="https://jobs.example.org/sa-m1" rel="alternate"/>
        <summary>Dhaka · Deadline: {day}</summary>
      </entry>
    </feed>""".encode()
    sig = "sha256=" + hmac.new(ws_secret.encode(), atom_xml, hashlib.sha256).hexdigest()
    r_ws = ext_client.post(
        "/api/webhooks/websub",
        content=atom_xml,
        headers={"X-Hub-Signature": sig, "Content-Type": "application/atom+xml"},
    )
    assert r_ws.status_code == 202

    # M2: Firecrawl data.markdown bullet list (- Senior Engineer...) ingests cleanly
    ing_secret = "ingest-m2-secret"
    monkeypatch.setenv("INGEST_WEBHOOK_SECRET", ing_secret)
    fc_md = {
        "data": {
            "url": "https://careers.dhakalabs.example.org/openings",
            "markdown": (
                f"- Senior Engineer at Dhaka Labs · Location: Dhaka · Apply: https://careers.dhakalabs.example.org/jobs/se · Deadline: {day}\n"
                f"- QA Automation Lead at Dhaka Labs · Location: Remote · Apply: https://careers.dhakalabs.example.org/jobs/qa · Deadline: {day}\n"
            ),
        }
    }
    raw_fc = json.dumps(fc_md).encode()
    fc_sig = "sha256=" + hmac.new(ing_secret.encode(), raw_fc, hashlib.sha256).hexdigest()
    r_md = ext_client.post(
        "/api/webhooks/ingest",
        content=raw_fc,
        headers={"X-JobWatch-Signature": fc_sig, "Content-Type": "application/json"},
    )
    assert r_md.status_code == 200, r_md.text
    assert r_md.json()["ingested"] == 2

    # M4: Header sanitization rejects CR/LF, non-ASCII, and >256-char values
    assert m.net_guard.sanitize_http_header_value('"valid-etag"') == '"valid-etag"'
    assert m.net_guard.sanitize_http_header_value('"bad\r\nX-Injected: 1"') is None
    assert m.net_guard.sanitize_http_header_value("x" * 257) is None
    cfg = m.bandit_poller.record_outcome(
        {},
        new_jobs=1,
        base_interval_min=60,
        etag="evil\r\nheader",
        last_modified="Wed, 01 Jan 2027 00:00:00 GMT",
    )
    assert cfg["_bandit"]["etag"] is None
    assert cfg["_bandit"]["last_modified"] == "Wed, 01 Jan 2027 00:00:00 GMT"


def test_cross_process_tail_recent_jobs_and_live_bus_dedupe():
    m = _mods()
    m.live_bus.clear()
    ts0 = m.db.now()
    row = m.record(
        "BDJobs.com Official",
        "private",
        "https://jobs.bdjobs.com/jobdetails.asp?id=999101",
        "Backend Engineer",
        "Dhaka Soft",
        future_day(14),
        location="Dhaka",
    )
    row["first_seen"] = ts0 + 5
    with m.db.Session.begin() as tx:
        tx.add(m.db.Job(**row))

    # No subscribers -> skips DB query cleanly
    assert m.worker.tail_recent_jobs(ts0) >= ts0

    # With an active subscriber, tail_recent_jobs broadcasts the new job with first_seen & dedupes repeats
    import asyncio

    async def _run():
        q, unsub = m.live_bus.register(None, "tail-test-client")
        try:
            high = m.worker.tail_recent_jobs(ts0)
            assert high == ts0 + 5
            # Second call with older watermark must NOT duplicate already-published job id
            m.worker.tail_recent_jobs(ts0)
            await asyncio.sleep(0.05)
            events = []
            while not q.empty():
                events.append(q.get_nowait())
            assert len(events) == 1
            kind, payload = events[0]
            assert kind == "job"
            assert payload["id"] == row["id"]
            assert payload["first_seen"] == ts0 + 5
            assert payload["location"] == "Dhaka"
        finally:
            unsub()

    try:
        asyncio.run(_run())
    finally:
        m.live_bus.clear()
