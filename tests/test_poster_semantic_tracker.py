"""Offline tests for 3-Pillar Intelligence & Tracker: Poster Vision, pgvector Backfill + Semantic Search, Pipeline Exam Reminders, and Eligibility Q&A."""

import hashlib
import hmac
import io
import json
import os
import sys
import tempfile
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import httpx
import numpy as np
import pytest
from fastapi.testclient import TestClient
from PIL import Image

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
                Path(_STANDALONE_TMP.name) / "poster_semantic_tracker.db"
            )
            os.environ["WORKERS"] = "0"
            os.environ["PUBLIC_URL"] = HOST
        from app import (
            career_ai,
            companion,
            db,
            gateway,
            main,
            messaging,
            net_guard,
            social_capture,
            vector_rag,
            worker,
        )
        from app.sources import DH, record

        _MODS = SimpleNamespace(
            career_ai=career_ai,
            companion=companion,
            db=db,
            gateway=gateway,
            main=main,
            messaging=messaging,
            net_guard=net_guard,
            social_capture=social_capture,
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
    with m.main._qa_cache_lock:
        m.main._qa_cache.clear()
    m.vector_rag.clear_query_cache()
    for k in (
        "JOB_AI_PROVIDER",
        "JOB_AI_URL",
        "JOB_AI_KEY",
        "JOB_AI_MODEL",
        "JOB_EMBED_URL",
        "JOB_EMBED_MODEL",
        "CF_AIG_TOKEN",
        "INGEST_WEBHOOK_SECRET",
        "SMTP_HOST",
        "TELEGRAM_BOT_TOKEN",
        "TELEGRAM_BOT_NAME",
        "VAPID_PUBLIC_KEY",
        "VAPID_PRIVATE_KEY",
        "VAPID_SUBJECT",
    ):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("JOB_AI_PROVIDER", "off")


def make_client(with_csrf: bool = True):
    return TestClient(_mods().main.app, base_url=HOST, headers=HEADER if with_csrf else {})


def signup(c, email, name="Test User", password="test-only-passphrase"):
    r = c.post(
        "/api/auth/signup",
        json={"name": name, "email": email, "password": password},
    )
    assert r.status_code == 200, r.text
    return c.get("/api/state").json()["user"]["id"]


def future_day(days=15) -> str:
    return (datetime.now(_mods().DH).date() + timedelta(days=days)).isoformat()


def past_day(days=3) -> str:
    return (datetime.now(_mods().DH).date() - timedelta(days=days)).isoformat()


def sample_png_bytes() -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (32, 32), color=(240, 248, 245)).save(buf, format="PNG")
    return buf.getvalue()


def unit_vec(idx: int, idx2: int | None = None, w2: float = 0.25) -> list[float]:
    arr = np.zeros(_mods().vector_rag.EMBED_DIM, dtype=np.float32)
    arr[idx] = 1.0
    if idx2 is not None:
        arr[idx2] = w2
    arr /= float(np.linalg.norm(arr))
    return [round(float(x), 6) for x in arr.tolist()]


def _post_ingest(secret: str, payload: dict):
    raw = json.dumps(payload).encode()
    sig = "sha256=" + hmac.new(secret.encode(), raw, hashlib.sha256).hexdigest()
    return make_client(with_csrf=False).post(
        "/api/webhooks/ingest",
        content=raw,
        headers={"X-JobWatch-Signature": sig, "Content-Type": "application/json"},
    )


def test_p1_poster_vision_teaser_ingest_nonjob_skip_and_free_ocr_no_vision(monkeypatch):
    m = _mods()
    secret = "poster-secret-2027"
    monkeypatch.setenv("INGEST_WEBHOOK_SECRET", secret)
    monkeypatch.setenv("JOB_AI_PROVIDER", "openai")
    monkeypatch.setenv("JOB_AI_URL", "https://api.example.org/v1/chat/completions")
    monkeypatch.setenv("JOB_AI_KEY", "test-key")
    monkeypatch.setenv("JOB_AI_MODEL", "gemini-2.5-flash")
    monkeypatch.setattr(m.net_guard, "resolve_host_ips", lambda host: ["93.184.216.34"])

    png = sample_png_bytes()
    day = future_day(20)
    vision_calls: list[str] = []

    def fake_safe_fetch(client, url, **kwargs):
        return url, png, "image/png"

    def fake_vision(system, text_prompt, image_bytes, mime_type, schema, **kwargs):
        vision_calls.append(text_prompt)
        assert mime_type == "image/png"
        assert image_bytes == png
        if "BDT 50,000" in text_prompt:
            return schema.model_validate(
                {
                    "is_job": True,
                    "title": "Probationary Officer",
                    "org": "National Bank PLC",
                    "sector": "private",
                    "deadline": day,
                    "location": "Dhaka",
                    "info": "BDT 50,000 salary, freshers encouraged.",
                    "apply_url": "https://careers.nblbd.example.org/po-2027",
                }
            )
        return schema.model_validate({"is_job": False})

    monkeypatch.setattr(m.net_guard, "safe_fetch", fake_safe_fetch)
    monkeypatch.setattr(m.gateway, "chat_vision_json", fake_vision)
    # Prevent vector_rag reverse matching from making real embed calls in this test
    monkeypatch.setattr(m.vector_rag, "embeddings_url", lambda: None)

    items = [
        # 1. Bangla teaser + poster -> Vision reads National Bank job
        {
            "pageName": "Daily Job Updates",
            "text": "শুরুতেই মাসে BDT 50,000 Salary, তাও কোনো Experience ছাড়াই! বিস্তারিত পোস্টারে।",
            "url": "https://www.facebook.com/TheCVGuy/posts/101",
            "media": [{"photo_image": {"uri": "https://scontent.example.org/nbl-poster.png"}}],
        },
        # 2. Non-job infographic -> Vision returns is_job=False -> skipped
        {
            "pageName": "Daily Job Updates",
            "text": "এক নজরে দেখে নিন আজকের গুরুত্বপূর্ণ তথ্য।",
            "url": "https://www.facebook.com/TheCVGuy/posts/102",
            "media": [{"thumbnail": "https://scontent.example.org/infographic.png"}],
        },
        # 3. Pure CV tips / New Year post -> skipped BEFORE Vision
        {
            "pageName": "Daily Job Updates",
            "text": "Happy New Year 2027! এখানে রইলো ফ্রেশারদের জন্য সেরা CV tips ও রেফারেন্স হিসেবে কাকে রাখবেন।",
            "url": "https://www.facebook.com/TheCVGuy/posts/103",
            "media": [{"thumbnail": "https://scontent.example.org/newyear.png"}],
        },
        # 4. Free media[].ocrText has complete job + deadline -> NO Vision call!
        {
            "pageName": "BD Career Feed",
            "text": "",
            "url": "https://www.facebook.com/bdcareer/posts/104",
            "media": [
                {
                    "ocrText": (
                        f"We are hiring Junior Software Engineer at Brain Station 23. "
                        f"Location: Dhaka. Application Deadline: {day}"
                    ),
                    "photo_image": {"uri": "https://scontent.example.org/bs23.png"},
                }
            ],
        },
    ]

    r = _post_ingest(secret, {"items": items})
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["ok"] is True
    assert body["ingested"] == 2
    assert body["skipped"] == 2
    # Only items #1 and #2 triggered Vision (#3 filtered by non-job regex, #4 solved by free ocrText!)
    assert body["poster_vision"] == 2
    assert len(vision_calls) == 2

    with m.db.Session() as rdb:
        jobs = list(rdb.scalars(m.db.select(m.db.Job).where(m.db.Job.scope == "public")))
        titles = {j.title for j in jobs}
        assert "Probationary Officer" in titles
        assert any("Junior Software Engineer" in t for t in titles)


def test_p1_poster_vision_ssrf_size_mime_and_budget_cap(monkeypatch):
    m = _mods()
    secret = "poster-cap-secret"
    monkeypatch.setenv("INGEST_WEBHOOK_SECRET", secret)
    monkeypatch.setenv("JOB_AI_PROVIDER", "openai")
    monkeypatch.setenv("JOB_AI_URL", "https://api.example.org/v1/chat/completions")
    monkeypatch.setenv("JOB_AI_KEY", "test-key")
    monkeypatch.setenv("JOB_AI_MODEL", "gemini-2.5-flash")
    monkeypatch.setattr(m.vector_rag, "embeddings_url", lambda: None)

    vision_invocations = 0

    def spy_vision(*args, **kwargs):
        nonlocal vision_invocations
        vision_invocations += 1

    monkeypatch.setattr(m.gateway, "chat_vision_json", spy_vision)

    # 1. SSRF private/loopback URL -> blocked before Vision
    assert (
        m.social_capture.extract_poster_job("http://127.0.0.1/poster.jpg", "hiring")
        is None
    )
    assert (
        m.social_capture.extract_poster_job("https://169.254.169.254/latest", "hiring")
        is None
    )
    assert vision_invocations == 0

    # 2. >4 MB image & non-image MIME rejected via real net_guard.safe_fetch
    monkeypatch.setattr(m.net_guard, "resolve_host_ips", lambda host: ["93.184.216.34"])

    def handler(req: httpx.Request) -> httpx.Response:
        if req.url.path == "/huge.png":
            return httpx.Response(
                200,
                content=b"\x89PNG\r\n\x1a\n" + b"0" * 4_100_000,
                headers={"Content-Type": "image/png"},
            )
        if req.url.path == "/html.png":
            return httpx.Response(
                200,
                content=b"<html>not an image</html>",
                headers={"Content-Type": "text/html"},
            )
        return httpx.Response(
            200, content=sample_png_bytes(), headers={"Content-Type": "image/png"}
        )

    with httpx.Client(transport=httpx.MockTransport(handler), trust_env=False) as client:
        assert (
            m.social_capture.extract_poster_job(
                "https://cdn.example.org/huge.png", "teaser", client=client
            )
            is None
        )
        assert (
            m.social_capture.extract_poster_job(
                "https://cdn.example.org/html.png", "teaser", client=client
            )
            is None
        )
    assert vision_invocations == 0

    # 3. Direct gateway.chat_vision_json guards: unsupported MIME, >4MB, loopback endpoint
    monkeypatch.undo()
    monkeypatch.setenv("JOB_AI_PROVIDER", "openai")
    monkeypatch.setenv("JOB_AI_URL", "https://api.example.org/v1/chat/completions")
    monkeypatch.setenv("JOB_AI_KEY", "test-key")
    monkeypatch.setenv("JOB_AI_MODEL", "gemini-2.5-flash")
    monkeypatch.setenv("INGEST_WEBHOOK_SECRET", secret)
    monkeypatch.setattr(m.net_guard, "resolve_host_ips", lambda host: ["93.184.216.34"])
    monkeypatch.setattr(m.vector_rag, "embeddings_url", lambda: None)

    with pytest.raises(ValueError, match="MIME"):
        m.gateway.chat_vision_json(
            "sys", "p", sample_png_bytes(), "image/gif", m.social_capture._PosterJob
        )
    with pytest.raises(ValueError, match="4 MB"):
        m.gateway.chat_vision_json(
            "sys", "p", b"x" * 4_000_001, "image/png", m.social_capture._PosterJob
        )
    monkeypatch.setenv("JOB_AI_URL", "https://127.0.0.1/v1/chat/completions")
    with pytest.raises(ValueError, match="public HTTPS"):
        m.gateway.chat_vision_json(
            "sys", "p", sample_png_bytes(), "image/png", m.social_capture._PosterJob
        )

    # 4. Budget cap: 9 poster-only items in one webhook -> at most 6 Vision calls
    monkeypatch.setenv("JOB_AI_URL", "https://api.example.org/v1/chat/completions")
    cap_calls = 0

    def fake_extract_poster(image_url, caption, source_url=""):
        nonlocal cap_calls
        cap_calls += 1

    monkeypatch.setattr(m.social_capture, "extract_poster_job", fake_extract_poster)
    batch = [
        {
            "text": "বিস্তারিত দেখুন",
            "url": f"https://www.facebook.com/page/posts/{i}",
            "media": [{"photo_image": {"uri": f"https://cdn.example.org/p{i}.png"}}],
        }
        for i in range(9)
    ]
    r = _post_ingest(secret, {"items": batch})
    assert r.status_code == 200, r.text
    assert r.json()["poster_vision"] == 6
    assert cap_calls == 6


def test_p2_pgvector_backfill_semantic_search_cache_and_admin_auth(monkeypatch):
    m = _mods()
    monkeypatch.setenv("JOB_AI_PROVIDER", "openai")
    monkeypatch.setenv(
        "JOB_AI_URL",
        "https://generativelanguage.googleapis.com/v1beta/openai/chat/completions",
    )
    monkeypatch.setenv("JOB_AI_KEY", "embed-key")

    embed_batches: list[list[str]] = []

    def fake_post(self, url, *, headers=None, json=None, **kwargs):
        inputs = json["input"]
        embed_batches.append(list(inputs))
        data = []
        for i, txt in enumerate(inputs):
            low = txt.lower()
            if any(k in low for k in ("bank", "ব্যাংক", "fresher", "ফ্রেশার")):
                vec = unit_vec(10, 11, 0.2)
            elif any(k in low for k in ("python", "django", "remote")):
                vec = unit_vec(20, 21, 0.2)
            else:
                vec = unit_vec(30)
            data.append({"index": i, "embedding": vec})
        return httpx.Response(200, json={"data": data}, request=httpx.Request("POST", url))

    monkeypatch.setattr(httpx.Client, "post", fake_post)

    # Seed 4 open public jobs (2 govt, 2 private) + 1 expired job
    day = future_day(20)
    rows = [
        m.record("BB", "govt", "https://bb.org.bd/j1", "Officer General", "Bangladesh Bank", day, info="Fresher bank job"),
        m.record("Sonali", "govt", "https://sonali.gov.bd/j2", "Senior Officer", "Sonali Bank", day, info="Govt bank recruitment"),
        m.record("Pathao", "private", "https://pathao.example.org/j3", "Remote Python Engineer", "Pathao", day, info="Django backend remote"),
        m.record("ShopUp", "private", "https://shopup.example.org/j4", "Operations Lead", "ShopUp", day, info="Logistics supply chain"),
        m.record("Old", "govt", "https://old.gov.bd/j5", "Closed Bank Officer", "Old Bank", past_day(5), info="Expired bank job"),
    ]
    with m.db.Session.begin() as tx:
        for row in rows:
            tx.add(m.db.Job(**row))

    # First backfill pass capped at 3 jobs (batch_size=2 -> 2 embed batches)
    res1 = m.vector_rag.backfill_open_jobs(batch_size=2, max_jobs=3)
    assert res1 == {"checked": 4, "embedded": 3, "skipped": 0, "remaining": 1}

    # Second pass embeds final 1 job and skips the 3 already-fingerprinted ones
    res2 = m.vector_rag.backfill_open_jobs(batch_size=2, max_jobs=10)
    assert res2 == {"checked": 4, "embedded": 1, "skipped": 3, "remaining": 0}

    # Third pass skips all 4 with ZERO embed API calls
    calls_before = len(embed_batches)
    res3 = m.vector_rag.backfill_open_jobs(batch_size=25, max_jobs=10)
    assert res3 == {"checked": 4, "embedded": 0, "skipped": 4, "remaining": 0}
    assert len(embed_batches) == calls_before

    # Semantic search endpoint: ranked govt hits, excludes expired job, respects sector filter & cache
    c = make_client()
    assert c.get("/api/search/semantic", params={"q": "ab"}).status_code == 400

    r_sem = c.get("/api/search/semantic", params={"q": "ফ্রেশার ব্যাংক জব", "sector": "govt"})
    assert r_sem.status_code == 200, r_sem.text
    d_sem = r_sem.json()
    assert d_sem["enabled"] is True
    assert d_sem["backend"] == "numpy"
    assert len(d_sem["hits"]) == 2
    assert all(h["score"] >= 90 for h in d_sem["hits"])
    assert rows[4]["id"] not in {h["job_id"] for h in d_sem["hits"]}

    # Repeat identical query hits 10-min TTL query cache (0 extra embed API calls!)
    calls_after_first_q = len(embed_batches)
    r_sem2 = c.get("/api/search/semantic", params={"q": "  ফ্রেশার   ব্যাংক জব  ", "sector": "govt"})
    assert r_sem2.status_code == 200
    assert len(embed_batches) == calls_after_first_q

    # Admin backfill endpoint auth check: normal user -> 403, admin -> 200
    uid = signup(c, "normal.bf@example.org", name="Normal")
    assert c.post("/api/admin/vectors/backfill").status_code == 403

    with m.db.Session.begin() as tx:
        tx.get(m.db.User, uid).admin = True
    r_adm = c.post("/api/admin/vectors/backfill")
    assert r_adm.status_code == 200, r_adm.text
    assert r_adm.json()["ok"] is True
    assert r_adm.json()["running"] is True

    # Disabled embeddings -> 400 for admin
    monkeypatch.setenv("JOB_AI_PROVIDER", "off")
    r_off = c.post("/api/admin/vectors/backfill")
    assert r_off.status_code == 400


def test_p3a_pipeline_exam_date_roll_no_and_post_deadline_exam_reminder(monkeypatch):
    m = _mods()
    monkeypatch.setenv("TELEGRAM_BOT_TOKEN", "fake-token")
    monkeypatch.setenv("TELEGRAM_BOT_NAME", "jobwatch_test_bot")
    tg_sent: list[dict] = []

    def fake_bot(method, data):
        tg_sent.append({"method": method, "data": data})
        return {"message_id": 1}

    monkeypatch.setattr(m.messaging, "bot", fake_bot)

    c = make_client()
    uid = signup(c, "exam.tracker@example.org", name="Exam Tracker")
    with m.db.Session.begin() as tx:
        u = tx.get(m.db.User, uid)
        u.plan = "pro"
        u.tg_chat = "555111222"
        u.tg_on = True

    open_dl = future_day(5)
    exam_day = future_day(20)
    row = m.record(
        "BPSC",
        "govt",
        "https://bpsc.teletalk.com.bd/47bcs",
        "Assistant Engineer (Civil)",
        "BPSC",
        open_dl,
        location="Dhaka",
    )
    with m.db.Session.begin() as tx:
        tx.add(m.db.Job(**row))
    jid = row["id"]

    # Reject invalid / too-old exam_date
    assert (
        c.put(
            f"/api/saved/{jid}",
            json={"status": "exam", "exam_date": "2020-01-01"},
        ).status_code
        == 400
    )
    assert (
        c.put(
            f"/api/saved/{jid}",
            json={"status": "exam", "exam_date": "bad-date"},
        ).status_code
        == 400
    )

    # Save with status="exam", exam_date, roll_no -> creates Reminder(origin="exam")
    r_upd = c.put(
        f"/api/saved/{jid}",
        json={
            "status": "exam",
            "note": "Bring original admit card",
            "exam_date": exam_day,
            "roll_no": "ROLL-99421",
        },
    )
    assert r_upd.status_code == 200, r_upd.text
    d_upd = r_upd.json()
    assert d_upd["status"] == "exam"
    assert d_upd["exam_date"] == exam_day
    assert d_upd["roll_no"] == "ROLL-99421"
    assert isinstance(d_upd["exam_reminder_due"], int)

    # Expire job's application deadline into the past!
    with m.db.Session.begin() as tx:
        job = tx.get(m.db.Job, jid)
        job.deadline = past_day(4)
        rem = tx.scalar(
            m.db.select(m.db.Reminder).where(
                m.db.Reminder.user_id == uid,
                m.db.Reminder.job_id == jid,
                m.db.Reminder.origin == "exam",
            )
        )
        assert rem is not None and rem.status == "pending"
        rem_id = rem.id

    # 1. GET /api/state STILL surfaces the post-deadline tracked job with expired=True + exam_date/roll_no
    st = c.get("/api/state").json()
    assert st["saved_meta"][jid]["exam_date"] == exam_day
    assert st["saved_meta"][jid]["roll_no"] == "ROLL-99421"
    matched_jobs = [j for j in st["jobs"] if j["id"] == jid]
    assert len(matched_jobs) == 1
    assert matched_jobs[0]["expired"] is True

    # 2. Updating pipeline on the already-saved post-deadline job succeeds!
    r_post_dl = c.put(
        f"/api/saved/{jid}",
        json={"status": "exam", "roll_no": "ROLL-99421 · Room 302"},
    )
    assert r_post_dl.status_code == 200, r_post_dl.text
    assert r_post_dl.json()["roll_no"] == "ROLL-99421 · Room 302"

    # 3. CRITICAL: Trigger exam reminder AFTER application deadline passed -> MUST deliver!
    with m.db.Session.begin() as tx:
        rem = tx.get(m.db.Reminder, rem_id)
        rem.due = m.db.now() - 30
    m.worker.tick()
    m.messaging.deliver()

    with m.db.Session() as rdb:
        rem = rdb.get(m.db.Reminder, rem_id)
        assert rem.status == "sent"
        notice = rdb.scalar(
            m.db.select(m.db.Notice).where(
                m.db.Notice.user_id == uid, m.db.Notice.kind == "exam"
            )
        )
        assert notice is not None
        assert "Exam Reminder · Assistant Engineer (Civil)" in notice.title
        assert exam_day in notice.body
        assert "ROLL-99421 · Room 302" in notice.body
    assert len(tg_sent) == 1
    assert "ROLL-99421 · Room 302" in tg_sent[0]["data"]["text"]

    # 4. Schedule new exam date, then verify clearing exam_date="" cancels pending exam reminder
    exam_day_2 = future_day(25)
    c.put(f"/api/saved/{jid}", json={"status": "interview", "exam_date": exam_day_2})
    with m.db.Session() as rdb:
        pending_ex = list(
            rdb.scalars(
                m.db.select(m.db.Reminder).where(
                    m.db.Reminder.user_id == uid,
                    m.db.Reminder.job_id == jid,
                    m.db.Reminder.origin == "exam",
                    m.db.Reminder.status == "pending",
                )
            )
        )
        assert len(pending_ex) == 1
    c.put(f"/api/saved/{jid}", json={"status": "offer", "exam_date": ""})
    with m.db.Session() as rdb:
        pending_ex_after = list(
            rdb.scalars(
                m.db.select(m.db.Reminder).where(
                    m.db.Reminder.user_id == uid,
                    m.db.Reminder.job_id == jid,
                    m.db.Reminder.origin == "exam",
                    m.db.Reminder.status == "pending",
                )
            )
        )
        assert pending_ex_after == []


def test_p3b_eligibility_qa_zero_pii_hard_block_override_and_offline_fallback(monkeypatch):
    m = _mods()
    c = make_client()
    uid = signup(c, "topsecret.applicant@example.org", name="TopSecret Person")

    # Save profile with PII fields & low CGPA + over-age birth_date
    r_prof = c.put(
        "/api/profile",
        json={
            "sector": "govt",
            "subjects": ["CSE / IT"],
            "grade": 9,
            "location": "Dhaka",
            "keywords": [],
            "alerts": True,
            "degree": "Computer Science",
            "cgpa": 2.50,
            "experience": 1,
            "review_alerts": False,
            "birth_date": "1985-05-10",
            "age_quota": "general",
            "skills": ["Python"],
        },
    )
    assert r_prof.status_code == 200, r_prof.text
    with m.db.Session.begin() as tx:
        tx.get(m.db.User, uid).tg_chat = "777888999"

    day = future_day(20)
    row = m.record(
        "BITAC · Teletalk",
        "govt",
        "https://bitac.teletalk.com.bd/ap-qa",
        "Assistant Programmer",
        "BITAC",
        day,
        location="Dhaka",
        info="Grade 9 · CSE · Age 18-32 as on 2027-01-01",
        grade=9,
    )
    with m.db.Session.begin() as tx:
        tx.add(m.db.Job(**row))
        tx.flush()
        tx.add(
            m.db.Analysis(
                job_id=row["id"],
                pdf={
                    "status": "evidence",
                    "method": "PDF",
                    "page": 1,
                    "quote": "B.Sc in CSE with minimum CGPA of 3.50 out of 4.00. Age 18-32 years.",
                },
                checked=m.db.now(),
            )
        )
    jid = row["id"]

    # 1. Hosted AI path: assert ZERO PII sent upstream AND deterministic hard-block overrides optimistic LLM!
    monkeypatch.setenv("JOB_AI_PROVIDER", "openai")
    monkeypatch.setenv("JOB_AI_URL", "https://api.example.org/v1/chat/completions")
    monkeypatch.setenv("JOB_AI_KEY", "qa-key")
    monkeypatch.setenv("JOB_AI_MODEL", "gemini-2.5-flash")

    seen_payloads: list[dict] = []

    def fake_chat_json(system, payload, schema, **kwargs):
        seen_payloads.append(payload)
        # Intentionally return optimistic "eligible" to test hard deterministic safety override!
        return schema.model_validate(
            {
                "verdict": "eligible",
                "summary": "আপনি আবেদন করতে পারবেন বলে মনে হচ্ছে।",
                "matched": ["Grade 9", "CSE / IT"],
                "gaps": [],
                "tip": "দ্রুত আবেদন করুন।",
            }
        )

    monkeypatch.setattr(m.gateway, "chat_json", fake_chat_json)

    r_ai = c.post(
        f"/api/jobs/{jid}/eligibility-qa",
        json={
            "lang": "bn",
            "question": "আমার 2.50 CGPA, call +8801712345678 or topsecret.applicant@example.org",
        },
    )
    assert r_ai.status_code == 200, r_ai.text
    d_ai = r_ai.json()
    assert d_ai["source"] == "ai"
    assert d_ai["cached"] is False
    # CRITICAL SAFETY OVERRIDE: blocked=["cgpa", "age"] MUST force verdict="ineligible"!
    assert d_ai["verdict"] == "ineligible"
    assert len(d_ai["gaps"]) >= 1

    # Strict Zero-PII verification on upstream LLM payload
    serialized = json.dumps(seen_payloads[0], ensure_ascii=False)
    for forbidden in (
        "TopSecret Person",
        "topsecret.applicant@example.org",
        "1985-05-10",
        "777888999",
        "01712345678",
    ):
        assert forbidden not in serialized

    # Second identical request hits 10-min LRU cache (0 extra LLM calls)
    r_cached = c.post(
        f"/api/jobs/{jid}/eligibility-qa",
        json={
            "lang": "bn",
            "question": "আমার 2.50 CGPA, call +8801712345678 or topsecret.applicant@example.org",
        },
    )
    assert r_cached.status_code == 200
    assert r_cached.json()["cached"] is True
    assert len(seen_payloads) == 1

    # 2. Offline deterministic fallback when JOB_AI_PROVIDER=off (both en & bn)
    monkeypatch.setenv("JOB_AI_PROVIDER", "off")
    r_en = c.post(
        f"/api/jobs/{jid}/eligibility-qa",
        json={"lang": "en", "question": "Am I eligible?"},
    )
    assert r_en.status_code == 200, r_en.text
    d_en = r_en.json()
    assert d_en["source"] == "deterministic"
    assert d_en["verdict"] == "ineligible"
    assert d_en["score"] == 0

    # 3. Scope isolation: User B gets 404 on User A's personal social capture
    priv_row = m.record(
        "Captured Post",
        "private",
        "",
        "Private Stealth Engineer",
        "Stealth Co",
        day,
    )
    priv_row["scope"] = "personal"
    priv_row["owner_id"] = uid
    with m.db.Session.begin() as tx:
        tx.add(m.db.Job(**priv_row))

    c2 = make_client()
    signup(c2, "other.user@example.org", name="Other User")
    assert (
        c2.post(
            f"/api/jobs/{priv_row['id']}/eligibility-qa",
            json={"lang": "en"},
        ).status_code
        == 404
    )


def test_h1_h2_m2_exam_reminder_reactivation_deadline_change_unsave_and_isolation():
    m = _mods()
    c1 = make_client()
    uid1 = signup(c1, "h1.exam@example.org", name="H1 Exam")
    dl = future_day(10)
    exam_d = future_day(30)
    far_future = future_day(1200)

    row = m.record(
        "BB",
        "govt",
        "https://erecruitment.bb.org.bd/ad-2027",
        "Assistant Director",
        "Bangladesh Bank",
        dl,
        location="Dhaka",
    )
    with m.db.Session.begin() as tx:
        tx.add(m.db.Job(**row))
    jid = row["id"]

    # M2: > 3 years out rejected with 400
    assert (
        c1.put(f"/api/saved/{jid}", json={"status": "exam", "exam_date": far_future}).status_code
        == 400
    )

    # H1: Initial exam_date creates pending exam reminder with days_before=None
    r1 = c1.put(
        f"/api/saved/{jid}",
        json={"status": "exam", "exam_date": exam_d, "roll_no": "R-100"},
    )
    assert r1.status_code == 200
    due1 = r1.json()["exam_reminder_due"]
    assert isinstance(due1, int)
    with m.db.Session() as rdb:
        rem1 = rdb.scalar(
            m.db.select(m.db.Reminder).where(
                m.db.Reminder.user_id == uid1,
                m.db.Reminder.job_id == jid,
                m.db.Reminder.origin == "exam",
            )
        )
        assert rem1 is not None and rem1.status == "pending" and rem1.days_before is None
        rem1_id = rem1.id

    # H1: Sending same exam_date while editing roll_no/note/stage keeps pending reminder alive!
    r2 = c1.put(
        f"/api/saved/{jid}",
        json={
            "status": "interview",
            "note": "Passed written!",
            "exam_date": exam_d,
            "roll_no": "R-100 · Viva Board 2",
        },
    )
    assert r2.status_code == 200
    assert r2.json()["exam_reminder_due"] == due1
    with m.db.Session() as rdb:
        rem2 = rdb.get(m.db.Reminder, rem1_id)
        assert rem2.status == "pending" and rem2.due == due1

    # H2: worker.deadline_changed() does NOT alter or cancel pending origin="exam" reminder!
    with m.db.Session.begin() as tx:
        job = tx.get(m.db.Job, jid)
        old = (job.deadline, job.closes)
        job.deadline = future_day(4)  # Earlier application deadline than exam_d
        m.worker.deadline_changed(tx, job, old)
    with m.db.Session() as rdb:
        rem_after_dl = rdb.get(m.db.Reminder, rem1_id)
        assert rem_after_dl.status == "pending" and rem_after_dl.due == due1

    # H1: Clearing exam_date="" cancels it; re-setting same exam_date reactivates it cleanly!
    r3 = c1.put(f"/api/saved/{jid}", json={"status": "applied", "exam_date": ""})
    assert r3.status_code == 200 and r3.json()["exam_reminder_due"] is None
    with m.db.Session() as rdb:
        assert rdb.get(m.db.Reminder, rem1_id).status == "cancelled"

    r4 = c1.put(f"/api/saved/{jid}", json={"status": "exam", "exam_date": exam_d})
    assert r4.status_code == 200 and r4.json()["exam_reminder_due"] == due1
    with m.db.Session() as rdb:
        rem_re = rdb.get(m.db.Reminder, rem1_id)
        assert rem_re.status == "pending" and rem_re.due == due1

    # Pillar 3A Unsave on post-deadline saved job cancels pending exam reminder
    with m.db.Session.begin() as tx:
        tx.get(m.db.Job, jid).deadline = past_day(2)
    assert c1.post(f"/api/save/{jid}").status_code == 200
    with m.db.Session() as rdb:
        assert rdb.get(m.db.Reminder, rem1_id).status == "cancelled"

    # Pillar 3A Cross-user isolation: User B gets 404 on PUT /api/saved/{user_a_personal_job}
    priv_row = m.record("Captured Post", "private", "", "Private Role", "Secret Co", future_day(12))
    priv_row["scope"] = "personal"
    priv_row["owner_id"] = uid1
    with m.db.Session.begin() as tx:
        tx.add(m.db.Job(**priv_row))
    c2 = make_client()
    signup(c2, "other.saved@example.org", name="Other Saved")
    assert (
        c2.put(
            f"/api/saved/{priv_row['id']}",
            json={"status": "exam", "exam_date": exam_d},
        ).status_code
        == 404
    )


def test_h3_h4_h5_qa_no_db_hold_name_redaction_mismatch_downgrade_and_vision_fallback(
    monkeypatch,
):
    m = _mods()
    # 1. H3 + H5 + LOW 3: Zero DB connection checked out during LLM call, account name redacted,
    #    mismatched job (reasons=[], score=0) downgrades optimistic "eligible" -> "check",
    #    and Analysis.checked bump invalidates cache!
    c = make_client()
    signup(c, "rafiqul.qa@example.org", name="Rafiqul Islam")
    assert (
        c.put(
            "/api/profile",
            json={
                "sector": "govt",  # Profile wants govt ONLY
                "subjects": ["CSE / IT"],
                "grade": 9,
                "location": "Dhaka",
                "keywords": [],
                "alerts": True,
                "degree": "CSE",
                "cgpa": 3.80,
                "experience": 2,
                "review_alerts": False,
                "skills": ["Python"],
            },
        ).status_code
        == 200
    )

    priv_job = m.record(
        "Private Portal",
        "private",  # Sector mismatch with user's govt-only profile -> reasons=[], score=0
        "https://jobs.example.org/private-dev",
        "Frontend Engineer",
        "Acme BD",
        future_day(15),
        location="Dhaka",
        info="React developer needed",
    )
    with m.db.Session.begin() as tx:
        tx.add(m.db.Job(**priv_job))
        tx.flush()
        tx.add(m.db.Analysis(job_id=priv_job["id"], pdf={}, checked=100))
    jid = priv_job["id"]

    monkeypatch.setenv("JOB_AI_PROVIDER", "openai")
    monkeypatch.setenv("JOB_AI_URL", "https://api.example.org/v1/chat/completions")
    monkeypatch.setenv("JOB_AI_KEY", "qa-key")
    monkeypatch.setenv("JOB_AI_MODEL", "gemini-2.5-flash")

    captured_payloads: list[dict] = []
    checkedout_during_llm: list[int] = []

    def fake_chat_json(system, payload, schema, **kwargs):
        checkedout_during_llm.append(m.db.engine.pool.checkedout())
        captured_payloads.append(payload)
        return schema.model_validate(
            {
                "verdict": "eligible",
                "summary": "Looks good.",
                "matched": ["Python"],
                "gaps": [],
                "tip": "Apply now.",
            }
        )

    monkeypatch.setattr(m.gateway, "chat_json", fake_chat_json)

    r1 = c.post(
        f"/api/jobs/{jid}/eligibility-qa",
        json={"lang": "en", "question": "Hi I am Rafiqul Islam, am I eligible?"},
    )
    assert r1.status_code == 200, r1.text
    d1 = r1.json()
    # H3: ZERO SQLAlchemy connections held open during LLM call!
    assert checkedout_during_llm == [0]
    # H5: Account name redacted from question before LLM call!
    assert "Rafiqul" not in json.dumps(captured_payloads[0])
    assert "Islam" not in json.dumps(captured_payloads[0])
    # H5: Mismatched job (reasons=[], score=0) downgrades optimistic "eligible" -> "check"!
    assert d1["score"] == 0
    assert d1["verdict"] == "check"
    assert d1["cached"] is False

    # LOW 3: Bumping Analysis.checked invalidates cached QA response
    with m.db.Session.begin() as tx:
        tx.get(m.db.Analysis, jid).checked = 200
    r2 = c.post(
        f"/api/jobs/{jid}/eligibility-qa",
        json={"lang": "en", "question": "Hi I am Rafiqul Islam, am I eligible?"},
    )
    assert r2.status_code == 200
    assert r2.json()["cached"] is False
    assert len(captured_payloads) == 2

    # 2. H4: Valid hiring caption (no deadline) whose banner image fetch fails still ingests via text fallback!
    secret = "h4-fallback-secret"
    monkeypatch.setenv("INGEST_WEBHOOK_SECRET", secret)
    monkeypatch.setattr(m.net_guard, "resolve_host_ips", lambda host: ["93.184.216.34"])
    monkeypatch.setattr(m.vector_rag, "embeddings_url", lambda: None)

    def failing_fetch(client, url, **kwargs):
        raise httpx.ConnectError("transient banner CDN timeout")

    monkeypatch.setattr(m.net_guard, "safe_fetch", failing_fetch)
    payload = {
        "items": [
            {
                "pageName": "BD Tech Hiring",
                "text": "We are hiring Backend Python Developer at Dhaka Systems! Apply now at https://careers.dhakasys.example.org/apply",
                "url": "https://www.facebook.com/bdtech/posts/999",
                "media": [{"photo_image": {"uri": "https://cdn.example.org/banner.jpg"}}],
            }
        ]
    }
    r_fb = _post_ingest(secret, payload)
    assert r_fb.status_code == 200, r_fb.text
    assert r_fb.json()["ingested"] == 1
    assert r_fb.json()["poster_vision"] == 1

