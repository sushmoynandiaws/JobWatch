"""Run against a separate database, with a loopback SMTP mailbox and a fake bot."""

import json
import os
import socket
import sqlite3
import tempfile
import threading
from email.parser import BytesParser
from email.policy import default
from pathlib import Path

import httpx
import pytest
from aiosmtpd.controller import Controller
from fastapi.testclient import TestClient

tmp = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
os.environ["DATABASE_URL"] = "sqlite:///" + str(Path(tmp.name) / "isolated.db")
os.environ["WORKERS"] = "0"
os.environ["PUBLIC_URL"] = "http://127.0.0.1:8765"
from bs4 import BeautifulSoup

from app import attachments, circular, db, enrichment, main, messaging, worker
from app.matching import assess, reasons
from app.sources import date_from_bn, record

HOST = os.environ["PUBLIC_URL"]
HEADER = {"x-jobwatch": "1"}


@pytest.fixture(autouse=True)
def clean(monkeypatch):
    assert tmp.name in str(db.engine.url)
    db.Base.metadata.drop_all(db.engine)
    db.init()
    main.limiter.clear()
    for k in [
        "SMTP_HOST",
        "SMTP_USER",
        "SMTP_PASSWORD",
        "RESEND_API_KEY",
        "BREVO_API_KEY",
        "CRAWLER_QUEUE_ONLY",
        "TELEGRAM_BOT_TOKEN",
        "TELEGRAM_BOT_NAME",
    ]:
        monkeypatch.delenv(k, raising=False)


def client():
    return TestClient(main.app, base_url=HOST, headers=HEADER)


def signup(c, email):
    r = c.post(
        "/api/auth/signup",
        json={"name": "Test", "email": email, "password": "test-only-passphrase"},
    )
    assert r.status_code == 200, r.text
    return c.get("/api/state").json()["user"]["id"]


def add_jobs():
    with db.Session.begin() as tx:
        return worker.save_rows(
            tx,
            [
                record(
                    "test",
                    "govt",
                    "https://example.org/post",
                    "Assistant Programmer",
                    "Ministry",
                    "2098-12-31",
                    "ঢাকা",
                    "CSE",
                    9,
                ),
                record(
                    "test",
                    "private",
                    "https://example.org/sales",
                    "Sales Executive",
                    "Business",
                    "2098-10-20",
                ),
                record(
                    "test",
                    "private",
                    "https://example.org/it",
                    "Software Developer",
                    "IT Co.",
                    "2098-10-20",
                ),
            ],
        )


def test_it_company_links_are_private_and_admin_controlled():
    c = client()
    route = "/api/admin/it-companies"
    assert c.get(route).status_code in (401, 403)
    uid = signup(c, "career-admin@example.org")
    with db.Session.begin() as tx:
        tx.add(
            db.ITCompany(
                id="12-01-901", name="Example Studio", website="https://example.org"
            )
        )
    data = {"url": "https://example.org/careers"}
    link = route + "/12-01-901/links"
    assert c.post(link, json=data).status_code == 403
    with db.Session.begin() as tx:
        tx.get(db.User, uid).admin = True
    assert c.get(route + "?view=missing").json()["total"] == 1
    assert c.post(link, json={"url": "https://127.0.0.1/jobs"}).status_code == 400
    assert c.post(link, json=data).status_code == 200
    assert c.post(link, json=data).status_code == 409
    result = c.get(route + "?q=example&view=linked").json()
    board = result["companies"][0]["boards"][0]
    assert board["enabled"]
    assert not any(
        s["name"] == board["name"] for s in c.get("/api/state").json()["sources"]
    )
    with db.Session.begin() as tx:
        tx.get(db.Source, board["name"]).error = "HTTP 403"
    assert c.get(route + "?view=retry").json()["total"] == 1
    assert (
        c.put(
            "/api/admin/sources/" + board["name"], json={"enabled": False}
        ).status_code
        == 200
    )
    assert not c.get(route).json()["companies"][0]["boards"][0]["enabled"]


def test_accounts_and_ownership():
    a, b = client(), client()
    signup(a, "one@example.org")
    signup(b, "two@example.org")
    j = add_jobs()[0]
    assert a.get("/api/admin").status_code == 403
    assert (
        a.put(
            "/api/admin/plans/pro",
            json={"email": True, "telegram": True, "reminder_limit": 0},
        ).status_code
        == 403
    )
    assert (
        a.post(
            "/api/save/" + j.id, headers={"Origin": "https://example.org"}
        ).status_code
        == 403
    )
    assert a.post("/api/save/" + j.id).is_success
    assert a.post("/api/reminders", json={"job_id": j.id, "days": 1}).is_success
    state = a.get("/api/state").json()
    rid = state["reminders"][0]["id"]
    assert not b.get("/api/state").json()["saved"]
    assert b.delete("/api/reminders/" + str(rid)).status_code == 404
    assert a.delete("/api/reminders/" + str(rid)).is_success
    assert not a.get("/api/state").json()["reminders"]
    assert a.post("/api/logout").is_success
    assert "user" not in a.get("/api/state").json()
    assert a.post("/api/save/" + j.id).status_code == 401
    assert a.post(
        "/api/auth/login",
        json={"email": "one@example.org", "password": "test-only-passphrase"},
    ).is_success
    assert a.get("/api/state").json()["saved"] == [j.id]


def test_plans_expiry_suspension():
    a, b = client(), client()
    uid = signup(a, "admin@example.org")
    other = signup(b, "normal@example.org")
    with db.Session.begin() as tx:
        tx.get(db.User, uid).admin = True
    assert a.get("/api/admin").is_success
    assert a.put(
        "/api/admin/plans/free",
        json={"reminder_limit": 1, "email": False, "telegram": True},
    ).is_success
    j = add_jobs()[0]
    assert b.post("/api/reminders", json={"job_id": j.id, "days": 1}).is_success
    assert b.post("/api/reminders", json={"job_id": j.id, "days": 2}).status_code == 403
    path = f"/api/admin/users/{other}"
    assert a.put(path, json={"plan": "pro", "days": 30, "active": True}).is_success
    expires = b.get("/api/state").json()["user"]["pro_until"]
    assert expires
    assert a.put(path, json={"plan": "pro", "days": None, "active": True}).is_success
    assert b.get("/api/state").json()["user"]["pro_until"] == expires
    assert b.post("/api/reminders", json={"job_id": j.id, "days": 2}).is_success
    with db.Session.begin() as tx:
        tx.get(db.User, other).pro_until = db.now() - 1
    assert b.get("/api/state").json()["user"]["plan"] == "free"
    assert a.put(path, json={"plan": "free", "active": False}).is_success
    assert b.post("/api/test").status_code == 401


def test_all_subjects_and_custom_fields():
    c = client()
    signup(c, "any-field@example.org")
    prefs = {
        "sector": "all",
        "grade": 0,
        "location": "",
        "keywords": [],
        "alerts": True,
    }
    assert c.put("/api/profile", json=prefs).is_success
    with db.Session.begin() as tx:
        worker.save_rows(
            tx,
            [
                record(
                    "test",
                    "govt",
                    "https://example.org/museum",
                    "Museum Curator",
                    "Museum",
                    "2099-12-01",
                    info="Zoology degree",
                ),
                record(
                    "test",
                    "private",
                    "https://example.org/farm",
                    "Agriculture Officer",
                    "Farm",
                    "2099-12-02",
                ),
                record(
                    "test",
                    "private",
                    "https://example.org/arts",
                    "Ceramic Artist",
                    "Gallery",
                    "2099-12-03",
                ),
                record(
                    "test",
                    "govt",
                    "https://example.org/rare",
                    "Archivist",
                    "Archive",
                    "2099-12-04",
                    info="Palaeography",
                ),
            ],
        )
    worker.match_all()
    worker.match_all()
    state = c.get("/api/state").json()
    assert state["user"]["profile"]["subjects"] == []
    assert len([j for j in state["jobs"] if j["reasons"]]) == 4
    assert len([n for n in state["notices"] if n["kind"] == "match"]) == 4
    assert c.put(
        "/api/profile",
        json={**prefs, "subjects": ["Agriculture", "প্রাণিবিজ্ঞান", "Palaeography"]},
    ).is_success
    matches = {j["title"] for j in c.get("/api/state").json()["jobs"] if j["reasons"]}
    assert matches == {"Agriculture Officer", "Museum Curator", "Archivist"}
    assert (
        c.put("/api/profile", json={**prefs, "subjects": ["a" * 71]}).status_code == 400
    )
    assert c.put("/api/profile", json={**prefs, "subjects": [" "]}).status_code == 400


@pytest.mark.parametrize(
    ("subject", "title"),
    [
        ("নার্সিং", "Senior Nurse - Midwife"),
        ("ফার্মেসি", "Pharmacist"),
        ("সাংবাদিকতা", "Journalist"),
        ("পরিসংখ্যান", "Statistician"),
    ],
)
def test_occupation_aliases_do_not_establish_a_degree(subject, title):
    j = db.Job(title=title, info="", org="Employer", sector="private", location="")
    p = main.Profile(
        subjects=[subject], sector="all", grade=0, location="", keywords=[], alerts=True
    ).model_dump()
    assert subject in reasons(j, p)
    assert assess(j, {**p, "degree": subject})["review"] == ["degree"]


def test_profile_and_deadline_change():
    c = client()
    signup(c, "match@example.org")
    jobs = add_jobs()
    prefs = {
        "sector": "all",
        "subjects": ["CSE / IT"],
        "keywords": [],
        "location": "",
        "grade": 9,
        "alerts": True,
    }
    for _ in range(2):
        assert c.put("/api/profile", json=prefs).is_success
    s = c.get("/api/state").json()
    assert len(s["notices"]) == 2
    assert {j["title"] for j in s["jobs"] if j["reasons"]} == {
        "Assistant Programmer",
        "Software Developer",
    }
    assert c.put(
        "/api/profile", json={**prefs, "subjects": ["Business / Marketing"]}
    ).is_success
    assert len([j for j in c.get("/api/state").json()["jobs"] if j["reasons"]]) == 1
    assert c.post("/api/reminders", json={"job_id": jobs[0].id, "days": 1}).is_success
    with db.Session.begin() as tx:
        job = tx.get(db.Job, jobs[0].id)
        before = job.deadline
        job.deadline = "2099-01-03"
        worker.deadline_changed(tx, job, before)
        new_time = worker.before_day(job, 1)
    r = c.get("/api/state").json()
    assert r["reminders"][0]["due"] == new_time and r["notices"][0]["kind"] == "update"
    assert c.post("/api/read").is_success
    assert all(n["seen"] for n in c.get("/api/state").json()["notices"])
    assert date_from_bn("১৪ জানুয়ারি ২০২৭ বিকাল ৫:০০ ঘটিকা") == ("2027-01-14", 1799924400)


@pytest.mark.parametrize("provider,receipt", [("RESEND_API_KEY", "id"), ("BREVO_API_KEY", "messageId")])
def test_https_mail_requires_receipt(monkeypatch, provider, receipt):
    monkeypatch.setenv("SMTP_FROM", "Alerts <alerts@example.org>")
    monkeypatch.setenv(provider, "test-key")
    response = {}

    def post(url, *, headers, json, **kwargs):
        assert url.startswith("https://") and kwargs["follow_redirects"] is False
        assert json["subject"] == "Message"
        assert "test-key" not in str(json)
        if provider == "BREVO_API_KEY":
            assert json["sender"]["email"] == "alerts@example.org"
            assert json["to"] == [{"email": "to@example.org"}]
            assert headers["api-key"] == "test-key"
        else:
            assert json["to"] == ["to@example.org"]
            assert headers["Authorization"] == "Bearer test-key"
        return httpx.Response(201, json=response, request=httpx.Request("POST", url))

    monkeypatch.setattr(messaging.httpx, "post", post)
    assert messaging.configured()["email"]
    with pytest.raises(RuntimeError):
        messaging.mail("to@example.org", "Message", "Test")
    response[receipt] = "accepted-id"
    messaging.mail("to@example.org", "Message", "Test")


def test_cloud_crawler_hands_off_to_dispatcher_without_bot_secrets(monkeypatch):
    uid = signup(client(), "cloud@example.org")
    monkeypatch.setenv("CRAWLER_QUEUE_ONLY", "1")
    with db.Session.begin() as tx:
        u = tx.get(db.User, uid)
        u.tg_chat, u.tg_on, u.mail_on = "123", True, True
        messaging.notify(tx, u, "one", "test", "Test", "Match")
        messaging.notify(tx, u, "one", "test", "Test", "Match")
    messaging.deliver()
    with db.Session() as tx:
        item = tx.query(db.Delivery).one()
        assert item.channel == "telegram" and item.attempts == 0
    monkeypatch.delenv("CRAWLER_QUEUE_ONLY")
    calls = []
    monkeypatch.setattr(messaging, "bot", lambda method, data: calls.append(method))
    messaging.deliver()
    messaging.deliver()
    assert calls == ["sendMessage"]


def test_delivery(monkeypatch):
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
        for k, v in {
            "SMTP_HOST": "127.0.0.1",
            "SMTP_FROM": "jobs@example.org",
            "SMTP_SECURITY": "local",
            "SMTP_PORT": str(port),
            "TELEGRAM_BOT_NAME": "test",
            "TELEGRAM_BOT_TOKEN": "fake",
        }.items():
            monkeypatch.setenv(k, v)
        sent = []
        events = []

        class Reply:
            def __init__(self, data):
                self.data = data

            def raise_for_status(self):
                pass

            def json(self):
                return {"ok": True, "result": self.data}

        def fake_telegram(url, json, timeout):
            if url.endswith("getUpdates"):
                return Reply(events)
            assert url.endswith("sendMessage")
            sent.append(json)
            return Reply({})

        monkeypatch.setattr(messaging.httpx, "post", fake_telegram)
        c = client()
        uid = signup(c, "alerts@example.org")
        assert c.post("/api/channels/email", json={"enabled": True}).json()["verify"]
        code = captured[0].get_content().strip().splitlines()[-1]
        assert c.post("/api/verify", json={"code": code}).is_success
        assert c.post("/api/verify", json={"code": code}).status_code == 400
        token = (
            c.post("/api/channels/telegram", json={"enabled": True})
            .json()["connect"]
            .split("=")[-1]
        )
        events.append(
            {
                "update_id": 1,
                "message": {
                    "chat": {"type": "private", "id": 123},
                    "text": "/start " + token,
                },
            }
        )
        assert messaging.telegram_updates(0) == 2
        assert c.get("/api/state").json()["user"]["tg_on"]
        c.put(
            "/api/profile",
            json={
                "sector": "govt",
                "subjects": ["CSE / IT"],
                "keywords": [],
                "location": "",
                "grade": 9,
                "alerts": True,
            },
        )
        if os.getenv("TEST_LIVE_CATALOG") == "1":
            with sqlite3.connect(
                (db.ROOT / "data" / "jobwatch.db").as_uri() + "?mode=ro", uri=True
            ) as live:
                live.row_factory = sqlite3.Row
                bitac = live.execute(
                    "SELECT * FROM jobs WHERE org='BITAC' AND grade=9"
                ).fetchone()
                assert bitac and bitac["source"] == "BITAC · Teletalk"
                print(
                    "Replaying actual listing",
                    bitac["title"],
                    bitac["url"],
                    bitac["deadline"],
                )
                with db.Session.begin() as tx:
                    j = worker.save_rows(tx, [dict(bitac)])[0]
        else:
            j = add_jobs()[0]
        for _ in range(2):
            with db.Session.begin() as tx:
                worker.alert_matches(tx, tx.get(db.User, uid), worker.open_jobs(tx))
        assert c.post(
            "/api/reminders", json={"job_id": j.id, "due": db.now() + 60}
        ).is_success
        monkeypatch.setattr(worker, "now", lambda: db.now() + 61)
        for _ in range(2):
            worker.tick()
            messaging.deliver()
        state = c.get("/api/state").json()
        assert [n["kind"] for n in state["notices"]] == ["reminder", "match"]
        assert all(
            n["delivery"] == {"email": "accepted", "telegram": "accepted"}
            for n in state["notices"]
        )
        assert len(captured) == 3 and len(sent) == 2
        assert (
            sent[-1]["chat_id"] == "123" and "Assistant Programmer" in sent[-1]["text"]
        )
        assert "Reminder" in captured[-1]["Subject"]
        assert j.url in captured[-1].get_content() and j.url in sent[-1]["text"]
        print("Loopback SMTP and mock Bot API each accepted one match and one reminder")
        assert c.post("/api/test").is_success
        monkeypatch.setattr(messaging, "bot", lambda *a: 1 / 0)
        messaging.deliver()
        assert (
            c.get("/api/state").json()["notices"][0]["delivery"]["telegram"]
            == "pending"
        )
        assert c.post("/api/channels/telegram", json={"enabled": False}).is_success
        with db.Session.begin() as tx:
            tx.query(db.Delivery).update({db.Delivery.next_try: 0})
        messaging.deliver()
        assert (
            c.get("/api/state").json()["notices"][0]["delivery"]["telegram"]
            == "cancelled"
        )
    finally:
        smtp.stop()


@pytest.mark.parametrize("mode", ["openai", "anthropic"])
def test_gateway_evidence(monkeypatch, mode):
    monkeypatch.setenv("JOB_AI_PROVIDER", mode)
    for name in (
        "JOB_AI_KEY",
        "JOB_AI_MODEL",
        "ANTHROPIC_AUTH_TOKEN",
        "ANTHROPIC_MODEL",
    ):
        monkeypatch.setenv(name, "test")
    monkeypatch.setenv("JOB_AI_URL", "https://test.invalid/chat/completions")
    monkeypatch.setenv("ANTHROPIC_BASE_URL", "https://test.invalid")
    job = db.Job(title="Lecturer, Department of Science")
    requirement = "Candidates must hold an Economics degree."
    doc = {
        "pages": [
            {
                "method": "PDF",
                "text": "Qualifications for Assistant Professor: previous research in Geography. Qualifications for Lecturer: "
                + requirement,
            }
        ],
        "truncated": False,
    }
    monkeypatch.setattr(circular, "read_pdf", lambda data: doc)
    proposal = {"role": "Lecturer", "page": 1, "qualification": requirement}

    def respond(url, **kwargs):
        assert url.startswith("https://test.invalid/")
        user = json.loads(kwargs["json"]["messages"][-1]["content"])
        assert (
            set(user) == {"pages", "position"} and "Geography" not in user["pages"]["1"]
        )
        output = json.dumps(proposal)
        return httpx.Response(
            200,
            request=httpx.Request("POST", url),
            json=(
                {"content": [{"type": "text", "text": output}]}
                if mode == "anthropic"
                else {"choices": [{"message": {"content": output}}]}
            ),
        )

    monkeypatch.setattr(httpx, "post", respond)

    def run():
        return circular.analyze(
            "https://jobs.du.ac.bd/storage/circular/test.pdf", b"", job, allow_ai=True
        )

    assert run()["gateway"] == "verified"
    proposal["qualification"] = "previous research in Geography."
    result = run()
    assert result["gateway"] == "rejected" and "Geography" not in result["quote"]

    def outage(*args, **kwargs):
        raise httpx.ReadTimeout("timeout")

    monkeypatch.setattr(httpx, "post", outage)
    result = run()
    assert result["gateway"] == "unavailable" and requirement in result["quote"]
    doc["pages"][0].update(method="OCR", confidence=45)
    assert run()["status"] == "review"
    doc["pages"][0]["text"] += " Qualifications for Lecturer (other): unrelated"
    assert "quote" not in run()


def test_pdf_origin_and_grade(monkeypatch):
    for url in (
        "http://jobs.du.ac.bd/storage/circular/a.pdf",
        "https://jobs.du.ac.bd.fake.org/storage/circular/a.pdf",
        "https://jobs.du.ac.bd/storage/circular/../a.pdf",
        "https://127.0.0.1/a.pdf",
    ):
        assert not circular.permitted(url)
    job = db.Job(title="Assistant Programmer", grade=9)
    doc = {
        "pages": [
            {
                "text": "(০২) অ্যাসিস্ট্যান্ট প্রোগ্রামার গ্রেড-১০ কম্পিউটার সায়েন্স\n(০৩) Accounting",
                "method": "OCR",
                "confidence": 90,
            }
        ],
        "truncated": False,
    }
    monkeypatch.setattr(circular, "read_pdf", lambda data: doc)
    result = circular.analyze(circular.BITAC + "docs/20261213.pdf", b"", job)
    assert (
        result["conflict"]
        and result["status"] == "review"
        and "Accounting" not in result["quote"]
    )


def test_generic_attachment_and_blocked_gateway(monkeypatch):
    link = "https://jobs.actionaidbd.org/uploads/circular/notice.pdf"
    job = db.Job(
        source="ActionAid Bangladesh",
        title="Outreach Officer",
        url="https://jobs.actionaidbd.org/job-details/ABC",
        sector="private",
    )
    html = BeautifulSoup(
        f'<a href="{link}">Job circular</a><iframe src="{link}#page=1"></iframe><a href="https://other.example/cv.pdf">unknown</a>',
        "html.parser",
    )
    listing = attachments.discover(None, job, html)
    assert listing["links"] == [link] and listing["unsupported"]
    assert not attachments.permitted(
        "https://jobs.actionaidbd.org/uploads/circular/%2e%2e/test.pdf"
    )
    pages = [
        {"text": "Position: Outreach Officer", "method": "PDF"},
        {
            "text": "Educational Qualification and Experience Master’s degree in Journalism.",
            "method": "PDF",
        },
    ]
    monkeypatch.setattr(
        circular, "read_pdf", lambda _: {"pages": pages, "truncated": False}
    )
    monkeypatch.setattr(enrichment, "download", lambda client, url: b"fake")
    for k, v in {
        "JOB_AI_PROVIDER": "openai",
        "JOB_AI_KEY": "test",
        "JOB_AI_MODEL": "test",
        "JOB_AI_URL": "https://gateway.invalid/chat/completions",
    }.items():
        monkeypatch.setenv(k, v)
    monkeypatch.setattr(
        httpx,
        "post",
        lambda url, **kwargs: httpx.Response(
            400,
            request=httpx.Request("POST", url),
            json={"error": {"message": "content-blocked"}},
        ),
    )
    out, remaining = enrichment.process(job, listing, {}, None, 3, threading.Event())
    assert out["gateway"] == "content-blocked" and out["page"] == 2 and remaining == 0
    assert "Journalism" in out["quote"] and out["partial"]
    monkeypatch.setattr(circular.gateway, "provider", lambda: "local")
    monkeypatch.setattr(
        circular.gateway.local_ai, "extract_fact", lambda text: "Master's degree"
    )
    result = circular.analyze(link, b"", job, allow_ai=True)
    assert result["gateway"] == "verified" and result["ai_fact"] == "Master’s degree"
    assert not circular.verified_fact("BDT 15,000", "BDT 15,000")
    assert not circular.verified_fact("Graduate degree", "Graduate assistant")
    pages[0]["text"] = "Position: Another Officer"
    assert circular.analyze(link, b"", job)["status"] == "review"


def test_detail_html_and_ocr():
    j = db.Job(
        title="Researcher",
        org="Example Institute",
        url="https://www.bdjobslive.com/bdjobs-details/post",
        source="BDJobs Live",
        sector="private",
        info="",
        location="",
    )
    d = BeautifulSoup(
        '<main><div id="section-education">Education Degree in Zoology</div></main><a href="/media/v1/job_files/a.pdf">Other jobs</a>',
        "html.parser",
    )
    listing = attachments.discover(None, j, d)
    assert not listing["links"]
    j.analysis = db.Analysis(pdf=attachments.html_result(j, listing))
    p = main.Profile(
        sector="all",
        subjects=[],
        keywords=["Zoology"],
        alerts=True,
        location="",
        grade=0,
    ).model_dump()
    assert "HTML" in reasons(j, p)
    p.update(subjects=["CSE / IT"], keywords=[])
    j.analysis.pdf.update(
        quote="Education Bachelor/Honors · Skills CRM software and dealer network"
    )
    assert not reasons(j, p)
    p.update(subjects=["Education"])
    assert not reasons(j, p)
    j.analysis.pdf.update(quote="Education Bachelor of Education · Experience 2 years")
    assert reasons(j, p)
    p.update(subjects=["CSE / IT"])
    j.analysis.pdf.update(quote="Education Bachelor in Computer Science · Skills Sales")
    assert "HTML" in reasons(j, p)
    assert attachments.permitted(
        "https://www.bdjobslive.com/media/v1/job_files/test.pdf"
    )
    text = "০১। স্বাস্থ্য সহকারী গ্রেড-১৬ এইচএসসি বা সমমান\n০২। চালক অষ্টম শ্রেণি পাস"
    row = circular.gov_row(text, "স্বাস্থ্য সহকারী")
    assert "সমমান" in row and "চালক" not in row
    first = record(
        "ActionAid Bangladesh",
        "private",
        "https://jobs.actionaidbd.org/job-details/AA",
        "Officer",
        "ActionAid",
        "2098-01-01",
    )
    second = record(
        "ActionAid Bangladesh",
        "private",
        "https://jobs.actionaidbd.org/job-details/BB",
        "Officer",
        "ActionAid",
        "2098-01-01",
    )
    assert first["id"] == second["id"]


def test_shared_listing_cannot_mix_roles():
    html = BeautifulSoup(
        '<div class="job-card"><div class="job-title">Teacher</div><h4>Requirements</h4><p>Physics degree</p></div>'
        '<div class="job-card"><div class="job-title">Director</div><h4>Requirements</h4><p>Economics degree</p></div>',
        "html.parser",
    )
    j = db.Job(title="Director", url=attachments.PRESIDENCY)
    extracted = attachments.discover(None, j, html)
    assert "Economics" in extracted["text"] and "Physics" not in extracted["text"]
    assert not circular.permitted(
        "https://www.bdjobslive.com@attacker.invalid/media/v1/job_files/f.pdf"
    )
    assert not circular.permitted(
        "https://www.bdjobslive.com/media/v1/job_files/../f.pdf"
    )


def test_all_sites_have_detail_readers():
    from urllib.parse import urlsplit

    from app.sources import FEEDS

    assert {urlsplit(url).netloc for url, _ in FEEDS.values()} == set(attachments.PAGES)
    assert set(attachments.PAGES) <= set(attachments.FILES)


def test_scan_budget_and_caching(monkeypatch):
    with db.Session.begin() as tx:
        worker.save_rows(
            tx,
            [
                record(
                    "University of Dhaka",
                    "govt",
                    f"https://jobs.du.ac.bd/job_details/{n}",
                    "Lecturer",
                    "DU",
                    "2098-12-31",
                )
                for n in (1, 2, 3)
            ],
        )
    calls = []

    def fake_analyze(url, data, job, allow_ai=False):
        calls.append(allow_ai)
        return {"status": "evidence", "gateway": "verified" if allow_ai else "off"}

    monkeypatch.setattr(enrichment, "detail", lambda client, url: object())
    monkeypatch.setattr(
        enrichment,
        "discover",
        lambda client, job, doc: {"links": [job.url], "text": ""},
    )
    monkeypatch.setattr(enrichment, "download", lambda client, url: url.encode())
    monkeypatch.setattr(enrichment, "analyze", fake_analyze)
    monkeypatch.setattr(enrichment.time, "sleep", lambda _: None)
    monkeypatch.setattr(enrichment.gateway, "provider", lambda: "off")
    stop = threading.Event()
    enrichment.documents(stop)
    enrichment.documents(stop)
    assert calls == [False, False, False]
    calls.clear()
    monkeypatch.setattr(enrichment.gateway, "provider", lambda: "openai")
    monkeypatch.setenv("JOB_AI_LIMIT", "1")
    for count in (1, 2, 3, 3):
        enrichment.documents(stop)
        assert calls == [True] * count


def test_review_and_hard_filters():
    job = db.Job(
        sector="govt",
        title="Technology Specialist",
        info="3 Year Experience",
        location="",
    )
    job.analysis = db.Analysis(topics=[["CSE / IT", 0.95], ["Science", 0.80]])
    p = main.Profile(
        sector="govt",
        subjects=["CSE / IT"],
        grade=9,
        alerts=True,
        keywords=[],
        location="Dhaka",
        degree="ICT",
        experience=1,
    ).model_dump()
    result = assess(job, p)
    assert set(result["review"]) == {"semantic", "location", "grade", "degree"}
    assert result["blocked"] == ["experience"]
    p.update(review_alerts=True)
    assert not reasons(job, p)
    p.update(experience=3)
    assert reasons(job, p)
    p.update(review_alerts=False)
    assert not reasons(job, p)


def test_experience_in_circular():
    p = main.Profile(
        sector="all",
        subjects=[],
        grade=0,
        alerts=True,
        keywords=[],
        location="",
        experience=2,
    ).model_dump()
    job = db.Job(sector="govt", title="Director", info="", location="")
    d = {
        "page": 1,
        "status": "evidence",
        "method": "PDF",
        "quote": "At least 3 years of experience.",
    }
    job.analysis = db.Analysis(pdf=d)
    assert assess(job, p)["blocked"] == ["experience"]
    d.update(quote="কমপক্ষে ১৫ (পনের) বৎসরের প্রশাসনিক অভিজ্ঞতা", method="OCR")
    assert assess(job, p)["review"] == ["experience", "ocr"]


def test_pdf_only_alert_and_grade_filter():
    c = client()
    uid = signup(c, "economics@example.org")
    p = {
        "sector": "govt",
        "subjects": [],
        "grade": 9,
        "alerts": True,
        "keywords": ["Economics"],
        "degree": "Economics",
        "location": "",
        "cgpa": 3.6,
    }
    assert c.put("/api/profile", json={**p, "cgpa": 4.9}).status_code == 422
    assert c.put("/api/profile", json=p).is_success
    with db.Session.begin() as tx:
        post = worker.save_rows(
            tx,
            [
                record(
                    "test",
                    "govt",
                    "https://example.org/lecturer",
                    "Lecturer",
                    "IBA",
                    "2098-01-03",
                    grade=9,
                )
            ],
        )[0]
        worker.alert_matches(tx, tx.get(db.User, uid), [post])
    assert not c.get("/api/state").json()["notices"]
    proof = {
        "status": "evidence",
        "method": "PDF",
        "page": 1,
        "quote": "Economics with a minimum CGPA of 3.50 (on a 4.00-point scale).",
    }
    with db.Session.begin() as tx:
        tx.add(db.Analysis(job_id=post.id, pdf=proof))
    for _ in range(2):
        with db.Session.begin() as tx:
            worker.alert_matches(tx, tx.get(db.User, uid), worker.open_jobs(tx))
    state = c.get("/api/state").json()
    assert len(state["notices"]) == 1
    assert "PDF · p.1" in state["jobs"][0]["reasons"] and not state["jobs"][0]["review"]
    assert c.put("/api/profile", json={**p, "cgpa": 3.1}).is_success
    assert c.get("/api/state").json()["jobs"][0]["blocked"] == ["cgpa"]


def test_missing_cgpa_does_not_suppress_alerts():
    p = main.Profile(
        sector="all",
        subjects=["CSE / IT"],
        grade=0,
        alerts=True,
        keywords=[],
        location="",
        cgpa=3.5,
        review_alerts=False,
    ).model_dump()
    no_cgpa_job = db.Job(
        sector="private",
        title="Software Engineer",
        info="Python and FastAPI backend role.",
        location="Dhaka",
    )
    res = assess(no_cgpa_job, p)
    assert res["review"] == [] and res["blocked"] == [] and reasons(no_cgpa_job, p)

    strict_high = db.Job(
        sector="private",
        title="Software Engineer",
        info="Minimum CGPA of 3.75 out of 4.00 required.",
        location="Dhaka",
    )
    assert assess(strict_high, p)["blocked"] == ["cgpa"] and not reasons(strict_high, p)

    met_floor = db.Job(
        sector="private",
        title="Software Engineer",
        info="Minimum CGPA of 3.25 out of 4.00 required.",
        location="Dhaka",
    )
    assert "CGPA ≥ 3.25" in reasons(met_floor, p)


@pytest.mark.skipif(
    os.getenv("TEST_LIVE_CATALOG") != "1", reason="requires current catalogue"
)
def test_real_circular_matches():
    with sqlite3.connect(
        (db.ROOT / "data/jobwatch.db").as_uri() + "?mode=ro", uri=True
    ) as src:
        src.row_factory = sqlite3.Row
        jobs = []
        for row in src.execute(
            "SELECT j.*,a.pdf FROM jobs j JOIN analysis a ON j.id=a.job_id WHERE j.org='BITAC' OR j.url LIKE '%jobs.du.ac.bd/job_details/401'"
        ):
            raw = dict(row)
            doc = json.loads(raw.pop("pdf"))
            jobs.append(db.Job(**raw, analysis=db.Analysis(pdf=doc)))
    bitac = next(j for j in jobs if j.org == "BITAC")
    assert bitac.analysis.pdf["method"] == "OCR" and bitac.analysis.pdf["grade"] == 9
    iba = next(j for j in jobs if j.org == "University of Dhaka")
    p = main.Profile(
        sector="govt",
        subjects=[],
        grade=9,
        alerts=True,
        keywords=["Economics"],
        location="Dhaka",
        degree="Economics",
        cgpa=3.6,
    ).model_dump()
    assert "economics" not in (iba.title + iba.info).lower()
    assert "CGPA ≥ 3.50" in reasons(iba, p) and not reasons(bitac, p)
    p.update(cgpa=3)
    assert "cgpa" in assess(iba, p)["review"] and not reasons(iba, p)
    with sqlite3.connect(
        (db.ROOT / "data/jobwatch.db").as_uri() + "?mode=ro", uri=True
    ) as src:
        src.row_factory = sqlite3.Row
        row = dict(
            src.execute(
                "SELECT j.*,a.pdf FROM jobs j JOIN analysis a ON j.id=a.job_id WHERE j.source='ActionAid Bangladesh' AND j.title LIKE '%Youth-hub%'"
            ).fetchone()
        )
    proof = json.loads(row.pop("pdf"))
    assert (
        proof["gateway"] == "verified"
        and proof["ai_fact"] in proof["quote"]
        and proof["page"] == 2
    )
    p.update(
        sector="private",
        grade=0,
        location="",
        keywords=["International Relations"],
        degree="",
        cgpa=None,
    )
    c = client()
    signup(c, "ngo@example.org")
    assert c.put("/api/profile", json=p).is_success
    with db.Session.begin() as tx:
        tx.add(db.Job(**row, analysis=db.Analysis(pdf=proof)))
    worker.match_all()
    worker.match_all()
    s = c.get("/api/state").json()
    assert len(s["notices"]) == 1 and "PDF · p.2" in s["jobs"][0]["reasons"]
    print("Real circulars verified: BITAC OCR and DU IBA PDF-only subject + CGPA.")


def test_sponsorship_lifecycle_and_private_requests(monkeypatch):
    from app import sponsorship

    admin, visitor = client(), client()
    uid = signup(admin, "publisher@example.org")
    with db.Session.begin() as tx:
        tx.get(db.User, uid).admin = True
    base = "/api/admin/sponsorship"
    request_url = "/api/sponsorship/requests"
    assert visitor.get(base).status_code == 401
    initial = visitor.get("/api/state")
    assert len(initial.json()["sponsorship"]) == 4
    assert all(s["status"] == "open" for s in initial.json()["sponsorship"])
    assert (
        visitor.put(base + "/banner", json={"version": 0, "status": "open"}).status_code
        == 401
    )
    assert admin.put(
        base + "/banner", json={"version": 0, "status": "open", "price": 2500}
    ).is_success
    proposal = {
        "position": "banner",
        "brand": "Example College",
        "contact": "agent@example.org",
        "message": "Learn design this summer",
        "url": "https://example.org/courses",
        "price": 2500,
    }
    assert (
        visitor.post(request_url, json={**proposal, "price": None}).status_code == 409
    )
    assert visitor.post(request_url, json=proposal).status_code == 201
    assert (
        visitor.post(
            request_url, json={**proposal, "contact": "other@example.org"}
        ).status_code
        == 201
    )
    state = visitor.get(
        "/api/state", headers={"If-None-Match": initial.headers["etag"]}
    )
    assert state.status_code == 200
    assert "Example College" not in state.text and "agent@example.org" not in state.text
    pending = admin.get(base).json()["requests"]
    assert len(pending) == 2 and pending[0]["contact"] == "agent@example.org"
    edit = {
        "version": 1,
        "status": "live",
        "request_id": pending[0]["id"],
        "price": 2500,
        "brand": proposal["brand"],
        "url": proposal["url"],
        "message": proposal["message"],
        "until": "2099-01-01",
    }
    assert admin.put(base + "/left", json={**edit, "version": 0}).status_code == 409
    assert admin.put(base + "/banner", json=edit).is_success
    assert admin.put(base + "/banner", json=edit).status_code == 409
    assert (
        admin.put(
            base + "/banner",
            json={**edit, "version": 2, "request_id": pending[1]["id"]},
        ).status_code
        == 409
    )
    assert visitor.post(request_url, json=proposal).status_code == 409
    public = visitor.get("/api/state")
    slot = public.json()["sponsorship"][0]
    assert (
        slot["brand"] == "Example College"
        and "contact" not in slot
        and "request_id" not in slot
    )
    assert admin.post(base + f"/requests/{pending[1]['id']}/decline").is_success
    assert not admin.get(base).json()["requests"]
    edit.pop("request_id")
    assert admin.put(
        base + "/banner", json={**edit, "version": 2, "status": "paused"}
    ).is_success
    assert "Example College" not in visitor.get("/api/state").text
    assert admin.put(base + "/banner", json={**edit, "version": 3}).is_success
    monkeypatch.setattr(sponsorship, "today", lambda: "2099-01-02")
    expired = visitor.get("/api/state").json()["sponsorship"][0]
    assert expired["status"] == "open" and "brand" not in expired
    assert admin.put(
        base + "/banner", json={"version": 4, "status": "closed"}
    ).is_success
    assert visitor.post(request_url, json=proposal).status_code == 409


def test_sponsorship_only_admin_can_publish_safe_links_and_images():
    from base64 import b64encode
    from io import BytesIO

    from PIL import Image

    admin = client()
    uid = signup(admin, "publisher@example.org")
    base = "/api/admin/sponsorship"
    assert admin.get(base).status_code == 403
    with db.Session.begin() as tx:
        tx.get(db.User, uid).admin = True
    draft = {
        "brand": "Art school",
        "version": 0,
        "message": "Classes for graduates",
        "status": "live",
        "url": "https://example.org",
    }
    for url in [
        "javascript:alert(1)",
        "https://localhost/",
        "https://test:pass@site.example.org",
        "http://example.org",
    ]:
        assert admin.put(base + "/left", json={**draft, "url": url}).status_code == 422
    assert (
        admin.put(
            base + "/left", json={**draft, "logo": "data:image/svg+xml;base64,PHN2Zy8+"}
        ).status_code
        == 422
    )
    assert (
        admin.put(base + "/left", json={**draft, "until": "2000-01-01"}).status_code
        == 422
    )
    buf = BytesIO()
    Image.new("RGB", (30, 30), "blue").save(buf, "PNG")
    too_large = (
        "data:image/png;base64," + b64encode(buf.getvalue().ljust(200_001)).decode()
    )
    assert (
        admin.put(base + "/left", json={**draft, "logo": too_large}).status_code == 422
    )
    draft["logo"] = "data:image/png;base64," + b64encode(buf.getvalue()).decode()
    assert admin.put(base + "/left", json=draft).is_success
    assert (
        client()
        .get("/api/state")
        .json()["sponsorship"][2]["logo"]
        .startswith("data:image/png;")
    )


def test_traffic_window_dedup_and_campaign_history(monkeypatch):
    from uuid import uuid4

    from app import traffic

    ts = db.now()
    monkeypatch.setattr(traffic, "now", lambda: ts)
    guest, owner = client(), client()
    uid = signup(owner, "owner@example.org")
    with db.Session.begin() as tx:
        tx.get(db.User, uid).admin = True
    stats = "/api/sponsorship/traffic"
    board = "/api/admin/sponsorship"
    site = {"kind": "view", "view": str(uuid4()), "visitor": str(uuid4())}
    assert guest.get(stats).json() == dict(visitors=0, views=0, first=None)
    assert guest.post(stats, json=site, headers={"DNT": "1"}).status_code == 204
    assert (
        guest.post(
            stats, json=site, headers={"User-Agent": "Googlebot/2.1"}
        ).status_code
        == 204
    )
    assert owner.post(stats, json=site).status_code == 204
    assert guest.get(stats).json()["views"] == 0
    assert guest.post(stats, json={**site, "created": ts}).status_code == 422
    for data in (
        site,
        site,
        {**site, "view": str(uuid4())},
        {**site, "view": str(uuid4()), "visitor": str(uuid4())},
    ):
        assert guest.post(stats, json=data).status_code == 204
    assert guest.get(stats).json() == dict(visitors=2, views=3, first=ts)
    with db.Session() as tx:
        assert tx.get(db.PageView, site["view"]).visitor != site["visitor"]
    draft = {
        "brand": "Studio",
        "message": "Try a class",
        "url": "https://example.org",
        "status": "live",
    }

    def publish(version, **change):
        assert owner.put(
            board + "/banner", json={**draft, "version": version, **change}
        ).is_success
        return owner.get(board).json()["slots"][0].get("campaign")

    campaign = publish(0)
    event = {"view": site["view"], "campaign": campaign, "kind": "impression"}
    assert guest.post(stats, json={**event, "view": str(uuid4())}).status_code == 409
    for kind in ["impression", "click"] * 2:
        assert guest.post(stats, json={**event, "kind": kind}).status_code == 204
    assert publish(1, status="paused") == campaign
    assert guest.post(stats, json=event).status_code == 409
    assert publish(2, price=600) == campaign
    new_id = publish(3, brand="Other")
    assert new_id != campaign
    assert guest.post(stats, json=event).status_code == 409
    data = owner.get(board).json()
    assert data["traffic"] == guest.get(stats).json()
    counts = {c["id"]: (c["impressions"], c["clicks"]) for c in data["campaigns"]}
    assert counts == {campaign: (1, 1), new_id: (0, 0)}
    assert campaign not in guest.get("/api/state").text
    ts += traffic.WINDOW + 1
    assert guest.get(stats).json() == dict(visitors=0, views=0, first=None)
    assert all(
        not row["impressions"] and not row["clicks"]
        for row in owner.get(board).json()["campaigns"]
    )
    monkeypatch.setattr(worker, "now", lambda: ts)
    worker.prune_stale_data()
    with db.Session() as tx:
        assert tx.query(db.PageView).count() == tx.query(db.AdEvent).count() == 0


def test_poll_query_skips_future_configs_and_preserves_priority():
    from app import crawl

    ts = db.now()
    with db.Session.begin() as tx:
        for name, checked, due in [
            ("b", ts - 500, None),
            ("c", ts - 1000, ts + 90),
            ("d", ts - 10, None),
            ("a", ts, ts - 700),
            ("f", None, None),
            ("e", ts - 500, None),
        ]:
            cfg = {"_bandit": {"next_due": due}} if due else {}
            tx.add(
                db.Source(
                    name=name, custom=True, interval_min=4, checked=checked, config=cfg
                )
            )
    with db.Session() as tx:

        def boards(limit=None, force=False, names=None):
            query = crawl._eligible_boards({}, True, names, ts, force, limit)
            return [s.name for s in tx.scalars(query)]

        assert boards() == ["f", "a", "b", "e"]
        assert boards(2) == ["f", "a"]
        assert boards(force=True, names=["c", "d"]) == ["c", "d"]
