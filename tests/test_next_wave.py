"""Offline tests for Next-Wave features: BD Govt Age Calc, Match Score, Web Push, CV Auto-Fill, Pro Cover Letter, Password Reset, and Google OAuth2 PKCE."""

import base64
import json
import os
import socket
import sys
import tempfile
from datetime import datetime, timedelta
from email.parser import BytesParser
from email.policy import default
from pathlib import Path
from types import SimpleNamespace
from urllib.parse import parse_qs, urlsplit

import httpx
import pytest
import pywebpush
from aiosmtpd.controller import Controller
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
                Path(_STANDALONE_TMP.name) / "next_wave.db"
            )
            os.environ["WORKERS"] = "0"
            os.environ["PUBLIC_URL"] = HOST
        from app import career_ai, db, main, matching, messaging, net_guard, worker
        from app.sources import DH, record

        _MODS = SimpleNamespace(
            career_ai=career_ai,
            db=db,
            main=main,
            matching=matching,
            messaging=messaging,
            net_guard=net_guard,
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
        "SMTP_PORT",
        "SMTP_SECURITY",
        "SMTP_FROM",
        "SMTP_USER",
        "SMTP_PASSWORD",
        "TELEGRAM_BOT_TOKEN",
        "TELEGRAM_BOT_NAME",
        "VAPID_PUBLIC_KEY",
        "VAPID_PRIVATE_KEY",
        "VAPID_SUBJECT",
        "GOOGLE_CLIENT_ID",
        "GOOGLE_CLIENT_SECRET",
        "JOB_AI_PROVIDER",
        "JOB_AI_URL",
        "JOB_AI_KEY",
        "JOB_AI_MODEL",
    ):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("JOB_AI_PROVIDER", "off")


def make_client():
    return TestClient(_mods().main.app, base_url=HOST, headers=HEADER)


def signup(c, email, name="Test User", password="test-only-passphrase"):
    r = c.post(
        "/api/auth/signup",
        json={"name": name, "email": email, "password": password},
    )
    assert r.status_code == 200, r.text
    return c.get("/api/state").json()["user"]["id"]


def make_pro(uid):
    db = _mods().db
    with db.Session.begin() as tx:
        u = tx.get(db.User, uid)
        u.plan = "pro"
        u.pro_until = None


def future_day(days=15) -> str:
    return (datetime.now(_mods().DH).date() + timedelta(days=days)).isoformat()


def minimal_pdf_with_text(lines: list[str]) -> bytes:
    """Build a valid single-page PDF in memory readable by pypdfium2."""
    escaped = [
        ln.replace("\\", "\\\\").replace("(", "\\(").replace(")", "\\)")
        for ln in lines
    ]
    ops = ["BT", "/F1 11 Tf", "40 760 Td", "15 TL"]
    for idx, ln in enumerate(escaped):
        ops.append(f"({ln}) Tj" if idx == 0 else f"T* ({ln}) Tj")
    ops.append("ET")
    stream = "\n".join(ops).encode("latin-1", errors="ignore")

    objs = [
        b"1 0 obj\n<< /Type /Catalog /Pages 2 0 R >>\nendobj\n",
        b"2 0 obj\n<< /Type /Pages /Kids [3 0 R] /Count 1 >>\nendobj\n",
        b"3 0 obj\n<< /Type /Page /Parent 2 0 R /MediaBox [0 0 612 792] /Contents 4 0 R /Resources << /Font << /F1 5 0 R >> >> >>\nendobj\n",
        b"4 0 obj\n<< /Length "
        + str(len(stream)).encode()
        + b" >>\nstream\n"
        + stream
        + b"\nendstream\nendobj\n",
        b"5 0 obj\n<< /Type /Font /Subtype /Type1 /BaseFont /Helvetica >>\nendobj\n",
    ]
    out = bytearray(b"%PDF-1.4\n")
    offsets = [0]
    for obj in objs:
        offsets.append(len(out))
        out.extend(obj)
    xref_pos = len(out)
    out.extend(f"xref\n0 {len(offsets)}\n0000000000 65535 f \n".encode())
    for off in offsets[1:]:
        out.extend(f"{off:010d} 00000 n \n".encode())
    out.extend(
        f"trailer\n<< /Size {len(offsets)} /Root 1 0 R >>\nstartxref\n{xref_pos}\n%%EOF\n".encode()
    )
    return bytes(out)


# ---------------------------------------------------------------------------
# Phase 1 & 3: Govt Age Calculator, Match Score (0-100%) & Missing Skills
# ---------------------------------------------------------------------------


def test_govt_age_calculator_quotas_bangla_cutoff_and_match_score():
    m = _mods()
    db, matching = m.db, m.matching

    job_en = db.Job(
        title="Assistant Programmer",
        org="BITAC",
        sector="govt",
        grade=9,
        location="Dhaka",
        info="CSE degree · Python, Django, Docker, Kubernetes · 18–32 on 1 Dec 2026",
    )
    base_profile = {
        "sector": "govt",
        "subjects": ["CSE / IT"],
        "grade": 9,
        "location": "Dhaka",
        "keywords": [],
        "alerts": True,
        "degree": "CSE",
        "birth_date": "1996-06-01",
        "age_quota": "general",
        "skills": ["Python", "Django"],
    }

    # 1. Eligible applicant (30y 6m on 2026-12-01 <= 32y) + skills overlap + missing_skills
    res_ok = matching.assess(job_en, base_profile)
    assert res_ok["age_status"] == {
        "eligible": True,
        "age_years": 30,
        "age_months": 6,
        "min_age": 18,
        "max_age": 32,
        "under_min": False,
        "cutoff": "2026-12-01",
    }
    assert "Age 30y 6m ≤ 32y" in res_ok["reasons"]
    assert not res_ok["blocked"]
    assert 70 <= res_ok["score"] <= 100
    assert set(res_ok["missing_skills"]) >= {"Docker", "Kubernetes"}

    # 2. Over-age applicant blocked (33y 6m > 32y -> score 0)
    res_old = matching.assess(job_en, {**base_profile, "birth_date": "1993-06-01"})
    assert res_old["age_status"]["eligible"] is False
    assert "age" in res_old["blocked"]
    assert res_old["score"] == 0

    # 3. Freedom fighter quota extends parsed 18-30 limit to 32
    job_30 = db.Job(
        title="Sub Assistant Engineer (CSE)",
        org="Ministry",
        sector="govt",
        grade=10,
        location="Dhaka",
        info="CSE · Age 18-30 on 1 Dec 2026",
    )
    res_gen = matching.assess(
        job_30,
        {**base_profile, "grade": 10, "birth_date": "1995-06-01", "age_quota": "general"},
    )
    assert "age" in res_gen["blocked"]
    res_ff = matching.assess(
        job_30,
        {
            **base_profile,
            "grade": 10,
            "birth_date": "1995-06-01",
            "age_quota": "freedom_fighter",
        },
    )
    assert res_ff["age_status"]["eligible"] is True
    assert res_ff["age_status"]["max_age"] == 32
    assert "age" not in res_ff["blocked"]

    # 4. Bangla cutoff date & age phrasing
    job_bn = db.Job(
        title="প্রোগ্রামার",
        org="অধিদপ্তর",
        sector="govt",
        grade=9,
        location="ঢাকা",
        info="০১ ডিসেম্বর ২০২৬ তারিখে বয়স অনূর্ধ্ব ৩২ বছর। CSE",
    )
    res_bn = matching.assess(job_bn, base_profile)
    assert res_bn["age_status"]["cutoff"] == "2026-12-01"
    assert res_bn["age_status"]["eligible"] is True
    assert res_bn["score"] > 50


# ---------------------------------------------------------------------------
# Phase 2: Closed-Browser Web Push (Subscribe, SSRF, Deliver, 410 Auto-Cleanup)
# ---------------------------------------------------------------------------


def test_web_push_subscribe_ssrf_deliver_and_410_cleanup(monkeypatch):
    m = _mods()
    db, messaging, net_guard = m.db, m.messaging, m.net_guard
    monkeypatch.setattr(net_guard, "resolve_host_ips", lambda host: ["93.184.216.34"])

    c1, c2 = make_client(), make_client()
    uid1 = signup(c1, "push1@example.org", "Push One")
    signup(c2, "push2@example.org", "Push Two")

    ep1 = "https://fcm.googleapis.com/fcm/send/device-token-1"
    keys = {"p256dh": "BNcRdreALRFXTkOOUHK1EtK2wtaz5Ry4YfY_0", "auth": "tBHItJI5svbpez7KI4CCXg"}

    # Unconfigured VAPID -> 400
    assert c1.post("/api/push/subscribe", json={"endpoint": ep1, "keys": keys}).status_code == 400
    assert c1.get("/api/state").json()["config"]["push"] is False

    # Enable VAPID
    monkeypatch.setenv("VAPID_PUBLIC_KEY", "BPublicVapidTestKey123456")
    monkeypatch.setenv("VAPID_PRIVATE_KEY", "PrivateVapidTestKey123456")
    monkeypatch.setenv("VAPID_SUBJECT", "mailto:alerts@example.org")

    # SSRF endpoint blocked with 400
    assert c1.post(
        "/api/push/subscribe",
        json={"endpoint": "http://127.0.0.1/push", "keys": keys},
    ).status_code == 400

    # Valid subscribe succeeds & exposes config + push_devices
    sub_res = c1.post("/api/push/subscribe", json={"endpoint": ep1, "keys": keys})
    assert sub_res.status_code == 200, sub_res.text
    assert sub_res.json()["push_devices"] == 1
    st = c1.get("/api/state").json()
    assert st["config"]["push"] is True
    assert st["config"]["vapid_public_key"] == "BPublicVapidTestKey123456"
    assert st["user"]["push_on"] is True
    assert st["user"]["push_devices"] == 1

    # Another user trying to hijack the same endpoint gets 409
    assert c2.post("/api/push/subscribe", json={"endpoint": ep1, "keys": keys}).status_code == 409

    # Mock pywebpush.webpush delivery through existing outbox
    sent_pushes = []

    def fake_webpush(**kwargs):
        sent_pushes.append(kwargs)
        return SimpleNamespace(status_code=201)

    monkeypatch.setattr(pywebpush, "webpush", fake_webpush)
    assert c1.post("/api/test").status_code == 200
    messaging.deliver()
    assert len(sent_pushes) == 1
    payload = json.loads(sent_pushes[0]["data"])
    assert "Test notification" in payload["title"]
    assert payload["url"] == "/#inbox"
    assert c1.get("/api/state").json()["notices"][0]["delivery"]["push"] == "accepted"

    # Dead subscription HTTP 410 auto-deletes PushSubscription and turns push_on=False
    def fake_webpush_410(**kwargs):
        raise pywebpush.WebPushException(
            "Gone", response=SimpleNamespace(status_code=410)
        )

    monkeypatch.setattr(pywebpush, "webpush", fake_webpush_410)
    with db.Session.begin() as tx:
        messaging.notify(
            tx, tx.get(db.User, uid1), "push-410-test", "test", "Ping", "Body"
        )
    messaging.deliver()
    st_after = c1.get("/api/state").json()
    assert st_after["user"]["push_devices"] == 0
    assert st_after["user"]["push_on"] is False

    # Re-subscribe & test DELETE /api/push/subscribe
    assert c1.post("/api/push/subscribe", json={"endpoint": ep1, "keys": keys}).status_code == 200
    del_res = c1.delete("/api/push/subscribe")
    assert del_res.status_code == 200 and del_res.json()["push_devices"] == 0
    assert c1.get("/api/state").json()["user"]["push_on"] is False


# ---------------------------------------------------------------------------
# Phase 3: Privacy-First CV PDF Auto-Fill & Pro Bilingual Cover Letter
# ---------------------------------------------------------------------------


def test_cv_pdf_autofill_pii_redaction_and_pro_cover_letter(monkeypatch):
    m = _mods()
    db, worker, record = m.db, m.worker, m.record

    free_c, pro_c = make_client(), make_client()
    signup(free_c, "free-ai@example.org", "Free Person")
    pid = signup(pro_c, "pro.secret@example.org", "Secret FullName")
    make_pro(pid)

    # Reject non-PDF upload
    assert pro_c.post(
        "/api/profile/parse-cv",
        json={"pdf_base64": base64.b64encode(b"NOT_A_PDF_FILE_CONTENT").decode()},
    ).status_code == 400

    # Valid PDF with CV data + PII that must NEVER enter LLM prompt
    pdf_bytes = minimal_pdf_with_text(
        [
            "Secret FullName",
            "Email: pro.secret@example.org | Phone: +8801712345678",
            "Portfolio: https://linkedin.com/in/secret-profile",
            "Education: BSc in Computer Science and Engineering",
            "CGPA: 3.72 out of 4.00 | Location: Dhaka, Bangladesh",
            "3 years of experience building Python, Django, PostgreSQL, Docker APIs.",
        ]
    )

    monkeypatch.setenv("JOB_AI_PROVIDER", "openai")
    monkeypatch.setenv("JOB_AI_URL", "https://llm.invalid/v1/chat/completions")
    monkeypatch.setenv("JOB_AI_KEY", "test-key")
    monkeypatch.setenv("JOB_AI_MODEL", "mini")

    captured_prompts = []

    def fake_llm(url, **kwargs):
        msg = kwargs["json"]["messages"][-1]["content"]
        captured_prompts.append(msg)
        parsed = json.loads(msg)
        if "cv_excerpt" in parsed:
            out = {"degree": "BSc in CSE", "skills": ["FastAPI"]}
        else:
            out = {
                "subject": "Application for Backend Engineer — Dhaka Labs",
                "body": "Dear Hiring Team, I am excited to apply for Backend Engineer with Python and Django experience. Sincerely, [Your Name]",
            }
        return httpx.Response(
            200,
            request=httpx.Request("POST", url),
            json={"choices": [{"message": {"content": json.dumps(out)}}]},
        )

    monkeypatch.setattr(httpx, "post", fake_llm)

    cv_res = pro_c.post(
        "/api/profile/parse-cv",
        json={"pdf_base64": base64.b64encode(pdf_bytes).decode()},
    )
    assert cv_res.status_code == 200, cv_res.text
    sug = cv_res.json()["suggested"]
    assert sug["cgpa"] == 3.72
    assert sug["experience"] == 3
    assert sug["location"] == "Dhaka"
    assert "Python" in sug["skills"] and "Django" in sug["skills"]
    assert "FastAPI" in sug["skills"]
    assert cv_res.json()["pages_read"] == 1

    # PII redaction check on CV LLM call
    cv_prompt = captured_prompts[-1]
    for pii in ("pro.secret@example.org", "01712345678", "linkedin.com"):
        assert pii not in cv_prompt

    # Save profile with skills & add open job
    assert pro_c.put(
        "/api/profile",
        json={
            "sector": "all",
            "subjects": ["CSE / IT"],
            "grade": 0,
            "location": "Dhaka",
            "keywords": [],
            "alerts": True,
            "degree": "BSc in CSE",
            "cgpa": 3.72,
            "experience": 3,
            "skills": ["Python", "Django", "PostgreSQL"],
        },
    ).status_code == 200

    with db.Session.begin() as tx:
        job = worker.save_rows(
            tx,
            [
                record(
                    "test",
                    "private",
                    "https://dhakalabs.example/be",
                    "Backend Engineer",
                    "Dhaka Labs",
                    future_day(14),
                    "Dhaka",
                    "Python, Django, PostgreSQL",
                )
            ],
        )[0]

    # Free user blocked (403)
    assert free_c.post(
        f"/api/jobs/{job.id}/cover-letter", json={"lang": "en"}
    ).status_code == 403

    # Pro user AI cover letter succeeds AND leaks zero PII (even when note includes email/phone!)
    captured_prompts.clear()
    cl_ai = pro_c.post(
        f"/api/jobs/{job.id}/cover-letter",
        json={"lang": "en", "note": "Reach me at pro.secret@example.org or 01712345678"},
    )
    assert cl_ai.status_code == 200, cl_ai.text
    assert cl_ai.json()["mode"] == "ai"
    cl_prompt = captured_prompts[-1]
    for pii in ("Secret FullName", "pro.secret@example.org", "01712345678"):
        assert pii not in cl_prompt

    # Template fallback works cleanly in both English and Bangla when gateway is off
    monkeypatch.setenv("JOB_AI_PROVIDER", "off")
    cl_bn = pro_c.post(f"/api/jobs/{job.id}/cover-letter", json={"lang": "bn"})
    assert cl_bn.status_code == 200
    assert cl_bn.json()["mode"] == "template"
    assert "Backend Engineer" in cl_bn.json()["body"]
    assert "বরাবর" in cl_bn.json()["body"]

    cl_en = pro_c.post(f"/api/jobs/{job.id}/cover-letter", json={"lang": "en"})
    assert cl_en.status_code == 200 and cl_en.json()["mode"] == "template"
    assert "Dhaka Labs" in cl_en.json()["body"]


# ---------------------------------------------------------------------------
# Phase 4: Forgot/Reset Password & Google OAuth2 + PKCE
# ---------------------------------------------------------------------------


def test_forgot_and_reset_password_invalidates_old_sessions(monkeypatch):
    captured = []

    class Mailbox:
        async def handle_DATA(self, server, session, envelope):
            captured.append(BytesParser(policy=default).parsebytes(envelope.content))
            return "250 OK"

    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        port = sock.getsockname()[1]
    smtp = Controller(Mailbox(), hostname="127.0.0.1", port=port)
    smtp.start()
    try:
        monkeypatch.setenv("SMTP_HOST", "127.0.0.1")
        monkeypatch.setenv("SMTP_PORT", str(port))
        monkeypatch.setenv("SMTP_SECURITY", "local")
        monkeypatch.setenv("SMTP_FROM", "noreply@example.org")

        c = make_client()
        signup(c, "reset-me@example.org", "Reset User", password="old-secret-password")
        assert c.get("/api/state").json()["user"]["email"] == "reset-me@example.org"

        # Non-existent email still returns generic 200 (no account enumeration!)
        anon = make_client()
        res_ghost = anon.post(
            "/api/auth/forgot", json={"email": "nobody@example.org"}
        )
        assert res_ghost.status_code == 200 and res_ghost.json() == {"ok": True}
        assert len(captured) == 0

        # Registered user receives reset link email
        res_ok = anon.post("/api/auth/forgot", json={"email": "reset-me@example.org"})
        assert res_ok.status_code == 200
        assert len(captured) == 1
        mail_body = captured[0].get_content()
        link = next(ln.strip() for ln in mail_body.splitlines() if "#reset?token=" in ln)
        token = link.split("token=", 1)[1]

        # Reset password updates hash and revokes ALL old sessions!
        rst = anon.post(
            "/api/auth/reset",
            json={"token": token, "password": "brand-new-secret-password"},
        )
        assert rst.status_code == 200, rst.text

        # Token cannot be reused
        assert anon.post(
            "/api/auth/reset",
            json={"token": token, "password": "another-secret-password"},
        ).status_code == 400

        # Old session cookie is revoked immediately!
        assert "user" not in c.get("/api/state").json()
        assert c.post("/api/read").status_code == 401

        # Old password rejected; new password succeeds
        assert anon.post(
            "/api/auth/login",
            json={"email": "reset-me@example.org", "password": "old-secret-password"},
        ).status_code == 401
        assert anon.post(
            "/api/auth/login",
            json={"email": "reset-me@example.org", "password": "brand-new-secret-password"},
        ).status_code == 200
    finally:
        smtp.stop()


def test_google_oauth2_pkce_flow_and_state_guard(monkeypatch):
    main = _mods().main
    c = make_client()

    # Unconfigured -> 503 and config.google_auth is False
    assert c.get("/api/state").json()["config"]["google_auth"] is False
    assert c.get("/api/auth/google", follow_redirects=False).status_code == 503

    monkeypatch.setenv("GOOGLE_CLIENT_ID", "test-google-client-id")
    monkeypatch.setenv("GOOGLE_CLIENT_SECRET", "test-google-client-secret")
    assert c.get("/api/state").json()["config"]["google_auth"] is True

    # Start OAuth sets PKCE challenge & HTTP-only state cookie
    start = c.get("/api/auth/google", follow_redirects=False)
    assert start.status_code == 302
    loc = start.headers["location"]
    assert loc.startswith("https://accounts.google.com/o/oauth2/v2/auth?")
    qs = parse_qs(urlsplit(loc).query)
    assert qs["code_challenge_method"] == ["S256"]
    assert qs["code_challenge"][0]
    assert qs["state"][0]

    # Bad state redirects to /?auth_error=1#explore without setting session cookie
    bad_cb = c.get(
        "/api/auth/google/callback?code=abc&state=wrong-state",
        follow_redirects=False,
    )
    assert bad_cb.status_code == 302
    assert bad_cb.headers["location"] == "/?auth_error=1#explore"
    assert "user" not in c.get("/api/state").json()

    # Restart flow & mock Google token + userinfo endpoints
    start2 = c.get("/api/auth/google", follow_redirects=False)
    state2 = parse_qs(urlsplit(start2.headers["location"]).query)["state"][0]

    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "oauth2.googleapis.com":
            return httpx.Response(200, json={"access_token": "google-access-tok"})
        if request.url.host == "openidconnect.googleapis.com":
            assert request.headers["authorization"] == "Bearer google-access-tok"
            return httpx.Response(
                200,
                json={
                    "email": "oauth.user@example.org",
                    "email_verified": True,
                    "name": "OAuth User",
                },
            )
        return httpx.Response(404)

    monkeypatch.setattr(
        main,
        "_oauth_client",
        lambda: httpx.Client(transport=httpx.MockTransport(handler)),
    )

    ok_cb = c.get(
        f"/api/auth/google/callback?code=valid-code&state={state2}",
        follow_redirects=False,
    )
    assert ok_cb.status_code == 302
    assert ok_cb.headers["location"] == "/#explore"

    # Session cookie is now active and user is verified!
    user = c.get("/api/state").json()["user"]
    assert user["email"] == "oauth.user@example.org"
    assert user["name"] == "OAuth User"
    assert user["verified"] is True


# ---------------------------------------------------------------------------
# Code-Review Audit Regression Tests (H1, H3, H4, H5, M1, M2, M5)
# ---------------------------------------------------------------------------


def test_h1_push_multidevice_cap_hardened_session_and_unsafe_cleanup(monkeypatch):
    m = _mods()
    db, messaging, net_guard = m.db, m.messaging, m.net_guard
    monkeypatch.setattr(net_guard, "resolve_host_ips", lambda host: ["93.184.216.34"])
    monkeypatch.setenv("VAPID_PUBLIC_KEY", "BPublicVapidTestKey123456")
    monkeypatch.setenv("VAPID_PRIVATE_KEY", "PrivateVapidTestKey123456")
    monkeypatch.setenv("VAPID_SUBJECT", "mailto:alerts@example.org")

    c = make_client()
    uid = signup(c, "push-cap@example.org", "Push Cap")
    keys = {"p256dh": "BNcRdreALRFXTkOOUHK1EtK2wtaz5Ry4YfY_0", "auth": "tBHItJI5svbpez7KI4CCXg"}

    # Add 10 distinct endpoints -> all succeed; 11th rejected with 400
    for i in range(10):
        r = c.post(
            "/api/push/subscribe",
            json={"endpoint": f"https://fcm.googleapis.com/fcm/send/dev-{i}", "keys": keys},
        )
        assert r.status_code == 200, r.text
    assert c.post(
        "/api/push/subscribe",
        json={"endpoint": "https://fcm.googleapis.com/fcm/send/dev-10", "keys": keys},
    ).status_code == 400

    # Multi-device selective unsubscribe keeps other devices active
    ep0 = "https://fcm.googleapis.com/fcm/send/dev-0"
    res_del = c.delete("/api/push/subscribe", params={"endpoint": ep0})
    assert res_del.status_code == 200 and res_del.json()["push_devices"] == 9
    assert c.get("/api/state").json()["user"]["push_on"] is True

    # Remove remaining except one, then test hardened requests_session & UnsafeURL auto-cleanup
    assert c.delete("/api/push/subscribe").status_code == 200
    ep_ok = "https://fcm.googleapis.com/fcm/send/good-dev"
    assert c.post("/api/push/subscribe", json={"endpoint": ep_ok, "keys": keys}).status_code == 200

    seen_sessions = []

    def fake_webpush(**kwargs):
        seen_sessions.append(kwargs.get("requests_session"))
        return SimpleNamespace(status_code=201)

    monkeypatch.setattr(pywebpush, "webpush", fake_webpush)
    assert c.post("/api/test").status_code == 200
    messaging.deliver()
    assert len(seen_sessions) == 1
    sess = seen_sessions[0]
    assert isinstance(sess, messaging._SafePushSession)
    assert sess.trust_env is False
    # Hardened session rejects non-public URL and forces allow_redirects=False
    with pytest.raises(net_guard.UnsafeURL):
        sess.request("POST", "https://127.0.0.1/steal")

    # Insert an unsafe subscription directly (simulating DNS rebinding at delivery time) -> cleaned up!
    monkeypatch.setattr(net_guard, "resolve_host_ips", lambda host: ["169.254.169.254"])
    with db.Session.begin() as tx:
        messaging.notify(
            tx, tx.get(db.User, uid), "push-ssrf-rebind", "test", "Rebind", "Body"
        )
    messaging.deliver()
    st_after = c.get("/api/state").json()
    assert st_after["user"]["push_devices"] == 0
    assert st_after["user"]["push_on"] is False


def test_h4_cv_pii_redaction_strips_name_address_nid_dob_keeps_years(monkeypatch):
    pro_c = make_client()
    pid = signup(pro_c, "pii.cv@example.org", "Secret FullName")
    make_pro(pid)

    pdf_bytes = minimal_pdf_with_text(
        [
            "Secret FullName",
            "Father's Name: Private Father",
            "DOB: 1996-05-12 | NID: 1234567890123",
            "Present Address: House 12, Road 5, Dhanmondi, Dhaka",
            "Portfolio: linkedin.com/in/secret-profile",
            "Education: BSc in Computer Science (2018 - 2022)",
            "CGPA: 3.80 | 3 years experience in Python, Django, SQL.",
        ]
    )

    monkeypatch.setenv("JOB_AI_PROVIDER", "openai")
    monkeypatch.setenv("JOB_AI_URL", "https://llm.invalid/v1/chat/completions")
    monkeypatch.setenv("JOB_AI_KEY", "test-key")
    monkeypatch.setenv("JOB_AI_MODEL", "mini")
    sent_payloads = []

    def fake_llm(url, **kwargs):
        sent_payloads.append(kwargs["json"]["messages"][-1]["content"])
        return httpx.Response(
            200,
            request=httpx.Request("POST", url),
            json={"choices": [{"message": {"content": json.dumps({"degree": "BSc in CSE"})}}]},
        )

    monkeypatch.setattr(httpx, "post", fake_llm)
    res = pro_c.post(
        "/api/profile/parse-cv",
        json={"pdf_base64": base64.b64encode(pdf_bytes).decode()},
    )
    assert res.status_code == 200, res.text
    prompt = sent_payloads[0]
    for leaked in (
        "Secret FullName",
        "Private Father",
        "1996-05-12",
        "1234567890123",
        "House 12",
        "Road 5",
        "Dhanmondi",
        "linkedin.com/in/secret-profile",
    ):
        assert leaked not in prompt, f"PII leaked into LLM prompt: {leaked}"
    # Year range (8 digits) MUST be preserved!
    assert "2018 - 2022" in prompt


def test_h5_govt_age_edge_cases_leap_underage_quotas_and_cutoff_priority():
    m = _mods()
    db, matching = m.db, m.matching

    job_priority = db.Job(
        title="Assistant Programmer",
        org="Ministry",
        sector="govt",
        grade=9,
        location="Dhaka",
        info="CSE · Apply by 20 Nov 2026. Age 18-30 as on 1 Dec 2026",
    )
    base = {
        "sector": "govt",
        "subjects": ["CSE / IT"],
        "grade": 9,
        "location": "Dhaka",
        "keywords": [],
        "alerts": True,
        "birth_date": "1996-02-29",
        "age_quota": "general",
    }

    # 1. Cutoff priority picks 'as on 1 Dec 2026' instead of 'Apply by 20 Nov 2026' + Feb 29 leap year safe
    res_leap = matching.assess(job_priority, base)
    assert res_leap["age_status"]["cutoff"] == "2026-12-01"
    assert res_leap["age_status"]["eligible"] is False
    assert "age" in res_leap["blocked"]

    # 2. Disabled quota extends 30 -> 32
    res_dis = matching.assess(job_priority, {**base, "age_quota": "disabled"})
    assert res_dis["age_status"]["max_age"] == 32
    assert res_dis["age_status"]["eligible"] is True
    assert not res_dis["blocked"]

    # 3. Departmental quota when over max_age (<= 40y) routes to review instead of blocked
    res_dept = matching.assess(
        job_priority,
        {**base, "birth_date": "1990-01-01", "age_quota": "departmental"},
    )
    assert res_dept["age_status"]["eligible"] is None
    assert "age" in res_dept["review"]
    assert "age" not in res_dept["blocked"]

    # 4. Underage 16y -> under_min=True and blocked=["age"] (even when circular only states max age!)
    job_max_only = db.Job(
        title="Assistant Programmer",
        org="Ministry",
        sector="govt",
        grade=9,
        location="Dhaka",
        info="CSE · অনূর্ধ্ব ৩২ বছর on 1 Dec 2026",
    )
    res_young = matching.assess(
        job_max_only, {**base, "birth_date": "2010-06-01"}
    )
    assert res_young["age_status"]["min_age"] == 18
    assert res_young["age_status"]["under_min"] is True
    assert res_young["age_status"]["eligible"] is False
    assert "age" in res_young["blocked"]

    # 5. Post-cutoff / future birth_date returns age_status=None without crashing
    res_future = matching.assess(
        job_priority, {**base, "birth_date": "2030-01-01"}
    )
    assert res_future["age_status"] is None


def test_security_negatives_cover_letter_inactive_reset_pkce_and_prehijack(monkeypatch):
    import hashlib

    m = _mods()
    db, main, messaging = m.db, m.main, m.messaging

    user_a, user_b = make_client(), make_client()
    uid_a = signup(user_a, "owner-cl@example.org", "Owner CL")
    uid_b = signup(user_b, "other-cl@example.org", "Other CL")
    make_pro(uid_a)
    make_pro(uid_b)

    # User A captures a private personal job; User B MUST get 404 on cover letter!
    cap = user_a.post(
        "/api/capture",
        json={"text": f"Position: Private Dev\nCompany: Stealth\nDeadline: {future_day(10)}"},
    )
    assert cap.status_code == 200
    pjid = cap.json()["job"]["id"]
    assert user_b.post(f"/api/jobs/{pjid}/cover-letter", json={"lang": "en"}).status_code == 404

    # Inactive user rejected on /api/auth/reset
    with db.Session.begin() as tx:
        ua = tx.get(db.User, uid_a)
        reset_tok = messaging.secret(tx, ua, "reset", lifetime=1800)
        ua.active = False
    assert user_b.post(
        "/api/auth/reset",
        json={"token": reset_tok, "password": "new-valid-password-123"},
    ).status_code == 400

    # Google OAuth negative checks: PKCE verifier matches S256 challenge, unverified email rejected,
    # inactive user rejected, and unverified local pre-hijacked account session/password revoked!
    monkeypatch.setenv("GOOGLE_CLIENT_ID", "cid")
    monkeypatch.setenv("GOOGLE_CLIENT_SECRET", "csec")

    # 1. Pre-hijack setup: attacker signs up with victim@example.org (unverified) and holds a live session
    attacker = make_client()
    signup(attacker, "victim@example.org", "Attacker", password="attacker-password-123")
    assert attacker.get("/api/state").json()["user"]["verified"] is False

    victim = make_client()
    start = victim.get("/api/auth/google", follow_redirects=False)
    qs = parse_qs(urlsplit(start.headers["location"]).query)
    state_val = qs["state"][0]
    challenge = qs["code_challenge"][0]

    # Verify S256(code_verifier) == code_challenge
    seen_verifiers = []
    userinfo_payload = {"email": "victim@example.org", "email_verified": False, "name": "Victim"}

    def oauth_handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "oauth2.googleapis.com":
            form = parse_qs(request.content.decode())
            seen_verifiers.append(form["code_verifier"][0])
            return httpx.Response(200, json={"access_token": "tok"})
        return httpx.Response(200, json=userinfo_payload)

    monkeypatch.setattr(
        main,
        "_oauth_client",
        lambda: httpx.Client(transport=httpx.MockTransport(oauth_handler)),
    )

    # 2. email_verified=False MUST be rejected!
    cb_unver = victim.get(
        f"/api/auth/google/callback?code=c1&state={state_val}",
        follow_redirects=False,
    )
    assert cb_unver.status_code == 302 and cb_unver.headers["location"] == "/?auth_error=1#explore"
    computed_challenge = (
        base64.urlsafe_b64encode(hashlib.sha256(seen_verifiers[-1].encode("ascii")).digest())
        .rstrip(b"=")
        .decode("ascii")
    )
    assert computed_challenge == challenge

    # 3. Inactive user MUST be rejected on Google callback!
    start_inact = victim.get("/api/auth/google", follow_redirects=False)
    state_inact = parse_qs(urlsplit(start_inact.headers["location"]).query)["state"][0]
    userinfo_payload.update(email="owner-cl@example.org", email_verified=True)
    cb_inact = victim.get(
        f"/api/auth/google/callback?code=c2&state={state_inact}",
        follow_redirects=False,
    )
    assert cb_inact.status_code == 302 and cb_inact.headers["location"] == "/?auth_error=1#explore"

    # 4. Real verified victim signs in via Google -> attacker's old session & password are REVOKED!
    start_ok = victim.get("/api/auth/google", follow_redirects=False)
    state_ok = parse_qs(urlsplit(start_ok.headers["location"]).query)["state"][0]
    userinfo_payload.update(email="victim@example.org", email_verified=True)
    cb_ok = victim.get(
        f"/api/auth/google/callback?code=c3&state={state_ok}",
        follow_redirects=False,
    )
    assert cb_ok.status_code == 302 and cb_ok.headers["location"] == "/#explore"
    assert victim.get("/api/state").json()["user"]["verified"] is True
    # Attacker's old session cookie AND old password no longer work!
    assert "user" not in attacker.get("/api/state").json()
    assert attacker.post(
        "/api/auth/login",
        json={"email": "victim@example.org", "password": "attacker-password-123"},
    ).status_code == 401
