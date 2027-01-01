"""Offline automated tests for Omnichannel AI Discovery, Global Radar, Scam Guard, Dedup, Clipper, Employer Portal, and Webhooks."""

import hashlib
import hmac
import io
import json
import os
import sqlite3
import sys
import tempfile
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest
from fastapi.testclient import TestClient
from PIL import Image, ImageDraw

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
                Path(_STANDALONE_TMP.name) / "omnichannel.db"
            )
            os.environ["WORKERS"] = "0"
            os.environ["PUBLIC_URL"] = HOST
        from app import (
            circular,
            db,
            dedup,
            dynamic_sources,
            main,
            net_guard,
            radar,
            scam_guard,
            search_providers,
            structured_jobs,
            worker,
        )
        from app.sources import DH, record

        _MODS = SimpleNamespace(
            circular=circular,
            db=db,
            dedup=dedup,
            dynamic_sources=dynamic_sources,
            main=main,
            net_guard=net_guard,
            radar=radar,
            scam_guard=scam_guard,
            search_providers=search_providers,
            structured_jobs=structured_jobs,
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
        "SEARCH_PROVIDER",
        "SEARCH_PROVIDERS",
        "SEARCH_API_KEY",
        "EXA_API_KEY",
        "SERPER_API_KEY",
        "TAVILY_API_KEY",
        "BRAVE_API_KEY",
        "GOOGLE_CSE_API_KEY",
        "GOOGLE_CSE_ID",
        "SEARCH_DAILY_BUDGET",
        "INGEST_WEBHOOK_SECRET",
        "JOB_AI_PROVIDER",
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


def future_day(days=14) -> str:
    return (datetime.now(_mods().DH).date() + timedelta(days=days)).isoformat()


def synthetic_png_bytes(label="CIRCULAR") -> bytes:
    img = Image.new("RGB", (320, 120), color=(255, 255, 255))
    draw = ImageDraw.Draw(img)
    draw.text((16, 40), label, fill=(0, 0, 0))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


# ---------------------------------------------------------------------------
# Phase 1: JSON-LD JobPosting & Public ATS Connectors
# ---------------------------------------------------------------------------


def test_jsonld_jobposting_extraction_graph_remote_salary_and_expiry():
    m = _mods()
    structured_jobs, dynamic_sources = m.structured_jobs, m.dynamic_sources
    d_open = future_day(20)
    html = f"""
    <html><head>
      <script type="application/ld+json">
      {{
        "@context": "https://schema.org",
        "@graph": [
          {{"@type": "Organization", "name": "Ignored Org"}},
          {{
            "@type": ["JobPosting"],
            "title": "Staff Backend Engineer",
            "hiringOrganization": {{"@type": "Organization", "name": "Dhaka Cloud Corp"}},
            "validThrough": "{d_open}T23:59:59+06:00",
            "jobLocationType": "TELECOMMUTE",
            "jobLocation": {{"@type": "Place", "address": {{"addressLocality": "Dhaka", "addressCountry": "Bangladesh"}}}},
            "baseSalary": {{"@type": "MonetaryAmount", "currency": "BDT", "value": {{"minValue": 120000, "maxValue": 180000, "unitText": "MONTH"}}}},
            "description": "<p>Build distributed <b>Python</b> APIs in Dhaka.</p>",
            "url": "https://careers.dhakacloud.example/jobs/staff-be"
          }},
          {{
            "@type": "JobPosting",
            "title": "Expired Role",
            "hiringOrganization": {{"name": "Old Co"}},
            "validThrough": "2020-01-01"
          }}
        ]
      }}
      </script>
    </head><body><p>Minimal JS shell</p></body></html>
    """
    rows = structured_jobs.extract_jsonld_jobs(
        html, "https://careers.dhakacloud.example/jobs", "Dhaka Cloud"
    )
    assert len(rows) == 1
    job = rows[0]
    assert job["title"] == "Staff Backend Engineer"
    assert job["org"] == "Dhaka Cloud Corp"
    assert job["deadline"] == d_open
    assert "Remote" in job["location"] and "Dhaka" in job["location"]
    assert "BDT 120000–180000 / MONTH" in job["info"]
    assert job["url"] == "https://careers.dhakacloud.example/jobs/staff-be"

    # dynamic_sources.extract_from_html_page uses JSON-LD first without needing AI
    page_rows, warns = dynamic_sources.extract_from_html_page(
        "https://careers.dhakacloud.example/jobs",
        html.encode("utf-8"),
        "Dhaka Cloud",
        "private",
    )
    assert len(page_rows) == 1 and page_rows[0]["title"] == "Staff Backend Engineer"
    assert warns == []


def test_ats_connectors_all_providers_filtering_and_validation(monkeypatch):
    m = _mods()
    net_guard, structured_jobs = m.net_guard, m.structured_jobs
    monkeypatch.setattr(net_guard, "resolve_host_ips", lambda host: ["93.184.216.34"])

    # Invalid board tokens rejected strictly
    for bad_token in ("../evil", "bad token", "a", "foo/bar"):
        with pytest.raises(ValueError):
            structured_jobs.fetch_ats_jobs(
                None, "greenhouse", bad_token, source_name="Bad"
            )
    with pytest.raises(ValueError):
        structured_jobs.fetch_ats_jobs(None, "unknown_ats", "acme", source_name="Bad")

    d_future = future_day(25)
    responses = {
        "https://boards-api.greenhouse.io/v1/boards/acme/jobs?content=true": {
            "jobs": [
                {
                    "title": "Remote Python Engineer",
                    "absolute_url": "https://boards.greenhouse.io/acme/jobs/1",
                    "location": {"name": "Remote - Bangladesh"},
                    "content": f"<p>Apply by {d_future}</p>",
                },
                {
                    "title": "Berlin Office Manager",
                    "absolute_url": "https://boards.greenhouse.io/acme/jobs/2",
                    "location": {"name": "Berlin, Germany"},
                    "content": "<p>Onsite Berlin only</p>",
                },
            ]
        },
        "https://api.lever.co/v0/postings/leverco?mode=json": [
            {
                "text": "Frontend Engineer",
                "hostedUrl": "https://jobs.lever.co/leverco/abc",
                "categories": {"location": "Dhaka, Bangladesh"},
                "workplaceType": "remote",
                "descriptionPlain": "React TypeScript role",
            }
        ],
        "https://api.ashbyhq.com/posting-api/job-board/ashco": {
            "jobs": [
                {
                    "title": "AI Engineer",
                    "jobUrl": "https://jobs.ashbyhq.com/ashco/123",
                    "location": "Global",
                    "isRemote": True,
                    "descriptionPlain": "Remote anywhere",
                }
            ]
        },
        "https://apply.workable.com/api/v1/widget/accounts/workco": {
            "jobs": [
                {
                    "title": "Product Designer",
                    "url": "https://apply.workable.com/workco/j/999/",
                    "city": "Dhaka",
                    "country": "Bangladesh",
                    "telecommuting": True,
                    "department": "Design",
                }
            ]
        },
    }

    def fake_safe_fetch(client, url, *, allowed_types=None, **kwargs):
        assert allowed_types == ("application/json",)
        return url, json.dumps(responses[url]).encode("utf-8"), "application/json"

    monkeypatch.setattr(net_guard, "safe_fetch", fake_safe_fetch)

    gh_rows, _ = structured_jobs.fetch_ats_jobs(
        None, "greenhouse", "acme", source_name="Acme"
    )
    assert len(gh_rows) == 1
    assert gh_rows[0]["title"] == "Remote Python Engineer"
    assert gh_rows[0]["deadline"] == d_future
    assert gh_rows[0]["trust_tier"] == "official"

    lv_rows, _ = structured_jobs.fetch_ats_jobs(
        None, "lever", "leverco", source_name="LeverCo"
    )
    assert len(lv_rows) == 1 and lv_rows[0]["title"] == "Frontend Engineer"

    ash_rows, _ = structured_jobs.fetch_ats_jobs(
        None, "ashby", "ashco", source_name="AshCo"
    )
    assert len(ash_rows) == 1 and ash_rows[0]["title"] == "AI Engineer"

    wk_rows, _ = structured_jobs.fetch_ats_jobs(
        None, "workable", "workco", source_name="WorkCo"
    )
    assert len(wk_rows) == 1 and wk_rows[0]["title"] == "Product Designer"


# ---------------------------------------------------------------------------
# Phase 1: Telegram Channel Reader + Google Alerts RSS Unwrapping
# ---------------------------------------------------------------------------


def test_telegram_channel_source_cursor_scam_and_ocr(monkeypatch):
    m = _mods()
    circular, dynamic_sources, net_guard = m.circular, m.dynamic_sources, m.net_guard
    monkeypatch.setattr(net_guard, "resolve_host_ips", lambda host: ["93.184.216.34"])

    d = future_day(15)
    png_bytes = synthetic_png_bytes("Circular")
    tg_html = f"""
    <html><body>
      <div class="tgme_widget_message_wrap">
        <div class="tgme_widget_message" data-post="bdjobhub/100">
          <div class="tgme_widget_message_text">Good morning everyone! Stay motivated today.</div>
        </div>
      </div>
      <div class="tgme_widget_message_wrap">
        <div class="tgme_widget_message" data-post="bdjobhub/101">
          <div class="tgme_widget_message_text">
            Position: Assistant Engineer
            Company: Power Grid Bangladesh
            Location: Dhaka
            Deadline: {d}
            <a href="https://pgcb.gov.bd/careers/ae">Apply online</a>
          </div>
        </div>
      </div>
      <div class="tgme_widget_message_wrap">
        <div class="tgme_widget_message" data-post="bdjobhub/102">
          <div class="tgme_widget_message_text">
            Urgent Hiring Typing Job! Pay registration fee via bKash 500 tk to personal number. Deadline: {d}
          </div>
        </div>
      </div>
      <div class="tgme_widget_message_wrap">
        <div class="tgme_widget_message" data-post="bdjobhub/103">
          <a class="tgme_widget_message_photo_wrap" style="background-image:url('https://cdn4.telesco.pe/file/circular103.png')"></a>
          <div class="tgme_widget_message_text">New circular</div>
        </div>
      </div>
    </body></html>
    """.encode()

    def fake_safe_fetch(client, url, **kwargs):
        url = net_guard.validate_public_url(url)
        if url == "https://t.me/s/bdjobhub":
            return url, tg_html, "text/html"
        if url == "https://cdn4.telesco.pe/file/circular103.png":
            return url, png_bytes, "image/png"
        raise AssertionError(f"Unexpected URL {url}")

    monkeypatch.setattr(net_guard, "safe_fetch", fake_safe_fetch)
    monkeypatch.setattr(
        circular,
        "read_pdf",
        lambda data: {
            "pages": [
                {
                    "method": "OCR",
                    "confidence": 88,
                    "text": f"পদের নাম: Office Assistant\nপ্রতিষ্ঠানের নাম: BRTA\nDeadline: {d}",
                }
            ],
            "truncated": False,
        },
    )

    cfg = {"channel": "@bdjobhub"}
    rows, warns = dynamic_sources.fetch_custom_source(
        None,
        {"name": "BD Job Hub TG", "kind": "telegram_channel", "sector": "govt", "config": cfg},
    )
    titles = {r["title"] for r in rows}
    assert titles == {"Assistant Engineer", "Office Assistant"}
    assert all(r["trust_tier"] == "social" for r in rows)
    assert any("scam" in w.lower() for w in warns)
    assert cfg["last_message_id"] == 103

    # Re-running with updated cursor must skip already processed messages
    rows2, _ = dynamic_sources.fetch_custom_source(
        None,
        {"name": "BD Job Hub TG", "kind": "telegram_channel", "sector": "govt", "config": cfg},
    )
    assert rows2 == []


def test_google_alerts_rss_unwrapping_and_ssrf_block(monkeypatch):
    m = _mods()
    dynamic_sources, net_guard = m.dynamic_sources, m.net_guard
    monkeypatch.setattr(net_guard, "resolve_host_ips", lambda host: ["93.184.216.34"])

    d = future_day(18)
    atom = f"""<?xml version="1.0" encoding="UTF-8"?>
    <feed xmlns="http://www.w3.org/2005/Atom">
      <title>Google Alert - Bangladesh jobs</title>
      <entry>
        <title>Senior DevOps Engineer | ShopUp</title>
        <link href="https://www.google.com/url?rct=j&amp;sa=t&amp;url=https%3A%2F%2Fcareers.shopup.example%2Fdevops&amp;ct=ga"/>
        <content>Hiring DevOps in Dhaka. Deadline: {d}</content>
      </entry>
      <entry>
        <title>SSRF Attempt</title>
        <link href="https://www.google.com/url?url=http%3A%2F%2F127.0.0.1%2Fadmin"/>
        <content>Deadline: {d}</content>
      </entry>
    </feed>""".encode()

    monkeypatch.setattr(
        net_guard,
        "safe_fetch",
        lambda client, url, **kw: (url, atom, "application/atom+xml"),
    )

    rows, warns = dynamic_sources.fetch_custom_source(
        None,
        {
            "name": "Google Alerts BD",
            "kind": "rss",
            "url": "https://www.google.com/alerts/feeds/12345/67890",
            "sector": "private",
        },
    )
    assert len(rows) == 1
    assert rows[0]["url"] == "https://careers.shopup.example/devops"
    assert rows[0]["title"] == "Senior DevOps Engineer"
    assert any("unsafe unwrapped redirect" in w.lower() for w in warns)


# ---------------------------------------------------------------------------
# Phase 2: Exa Provider, Serper Hourly Freshness & Multi-Provider Failover
# ---------------------------------------------------------------------------


def test_exa_serper_freshness_and_multi_provider_failover(monkeypatch):
    m = _mods()
    db, search_providers = m.db, m.search_providers

    monkeypatch.setenv("SEARCH_PROVIDERS", "exa,serper")
    monkeypatch.setenv("EXA_API_KEY", "exa-key")
    monkeypatch.setenv("SERPER_API_KEY", "serper-key")
    assert search_providers.active_providers() == ["exa", "serper"]
    assert search_providers.configured() == (True, "exa")

    # Verify Serper tbs mapping for hourly recency
    assert search_providers._serper_tbs(14, 1) == "qdr:h"
    assert search_providers._serper_tbs(14, 3) == "qdr:h3"
    assert search_providers._serper_tbs(14, 24) == "qdr:d"

    calls = []

    def fake_post(url, **kwargs):
        calls.append((url, kwargs.get("json")))
        if "api.exa.ai" in url:
            if len(calls) == 1:
                # Simulate Exa 429 rate limit -> router must automatically fail over to Serper!
                return httpx.Response(429, request=httpx.Request("POST", url), text="quota")
            return httpx.Response(
                200,
                request=httpx.Request("POST", url),
                json={
                    "results": [
                        {
                            "title": "ML Engineer Dhaka",
                            "url": "https://startup.example/ml",
                            "highlights": ["Apply by 2098-12-01"],
                            "text": "Full Exa bundled page text: ML Engineer at StartupBD. Deadline: 2098-12-01.",
                            "publishedDate": "2026-12-30",
                        }
                    ]
                },
            )
        if "google.serper.dev" in url:
            assert kwargs["json"]["tbs"] == "qdr:h"
            return httpx.Response(
                200,
                request=httpx.Request("POST", url),
                json={
                    "organic": [
                        {
                            "title": "Serper Fallback Hit",
                            "link": "https://fallback.example/job",
                            "snippet": "Deadline: 2098-11-11",
                        }
                    ]
                },
            )
        raise AssertionError(f"Unexpected URL {url}")

    monkeypatch.setattr(httpx, "post", fake_post)

    # First query: Exa 429 -> fails over seamlessly to Serper with recency_hours=1 (qdr:h)!
    with db.Session.begin() as tx:
        hits, cached, used_prov = search_providers.search_routed(
            tx, "python dhaka", recency_hours=1
        )
    assert not cached and used_prov == "serper"
    assert hits[0]["url"] == "https://fallback.example/job"

    # Second query: Exa succeeds and returns bundled `content`
    with db.Session.begin() as tx:
        hits2, cached2, used_prov2 = search_providers.search_routed(
            tx, "ml engineer dhaka", recency_hours=6
        )
    assert not cached2 and used_prov2 == "exa"
    assert "Full Exa bundled page text" in hits2[0]["content"]

    # Single SEARCH_PROVIDERS entry may reuse generic SEARCH_API_KEY
    monkeypatch.delenv("EXA_API_KEY", raising=False)
    monkeypatch.setenv("SEARCH_PROVIDERS", "exa")
    monkeypatch.setenv("SEARCH_PROVIDER", "off")
    monkeypatch.setenv("SEARCH_API_KEY", "exa-via-generic")
    assert search_providers.configured() == (True, "exa")
    assert search_providers.active_providers() == ["exa"]


# ---------------------------------------------------------------------------
# Phase 3: Bangladesh Scam Guard & Canonical Cross-Source Dedup
# ---------------------------------------------------------------------------


def test_scam_guard_blocks_scams_and_allows_legitimate_teletalk():
    scam_guard = _mods().scam_guard

    # Hard block bKash personal fee demand
    v_bkash = scam_guard.evaluate(
        "Data Entry Operator",
        "Fast Earn BD",
        info="Send registration fee 500 tk via bKash personal 01700000000",
    )
    assert v_bkash["blocked"] is True
    assert "payment_fee_demand" in v_bkash["flags"]

    # Hard block Bangla daily income spam
    v_spam = scam_guard.evaluate(
        "ঘরে বসে দৈনিক ৫০০০ টাকা আয়",
        "Online Work",
        info="Part time typing job whatsapp 01800000000",
    )
    assert v_spam["blocked"] is True
    assert "unrealistic_income_spam" in v_spam["flags"]

    # Flag shortlink + WhatsApp
    v_short = scam_guard.evaluate(
        "Sales Executive",
        "Shop BD",
        info="Contact on WhatsApp https://bit.ly/applynow",
    )
    assert "shady_shortlink" in v_short["flags"]

    # Legitimate Teletalk official government circular fee MUST NOT be blocked!
    v_govt = scam_guard.evaluate(
        "Assistant Programmer",
        "BITAC",
        info="আবেদন ফি ২০০ টাকা টেলিটক প্রিপেইড সিমের মাধ্যমে জমা দিতে হবে।",
        url="https://bitac.teletalk.com.bd/bitac2026/",
    )
    assert v_govt["blocked"] is False
    assert v_govt["trust_tier"] == "official"
    assert "payment_fee_demand" not in v_govt["flags"]


def test_canonical_dedup_merges_promotes_official_and_isolates_personal():
    m = _mods()
    db, dedup, record = m.db, m.dedup, m.record
    d = future_day(20)

    c = make_client()
    uid = signup(c, "dedup-owner@example.org", "Owner")

    with db.Session.begin() as tx:
        # 1. Social Facebook post arrives first
        fb_row = record(
            "AI Job Radar",
            "govt",
            "https://www.facebook.com/groups/bdgovt/posts/555",
            "Lecturer in Computer Science",
            "DU",
            d,
            location="Dhaka",
        )
        fb_row.update(scope="public", origin_kind="agent_search", trust_tier="social")
        j1, is_new1, merged1 = dedup.upsert_canonical_job(tx, fb_row)
        assert is_new1 and not merged1 and j1.trust_tier == "social"

        # 2. Telegram channel mirror arrives with same role (1 day deadline diff)
        tg_row = record(
            "BD Govt TG",
            "govt",
            "https://t.me/bdgovt/777",
            "Lecturer Computer Science",
            "Dhaka University",
            future_day(21),
        )
        tg_row.update(scope="public", origin_kind="admin_source", trust_tier="social")
        j2, is_new2, merged2 = dedup.upsert_canonical_job(tx, tg_row)
        assert not is_new2 and merged2 and j2.id == j1.id
        assert any("t.me/bdgovt/777" in x["url"] for x in j2.also_seen_on)

        # 3. Official jobs.du.ac.bd posting arrives -> promotes official URL & trust_tier!
        off_row = record(
            "University of Dhaka",
            "govt",
            "https://jobs.du.ac.bd/job_details/999",
            "Lecturer in Computer Science",
            "University of Dhaka",
            d,
            grade=9,
        )
        off_row.update(scope="public", origin_kind="feed", trust_tier="official")
        j3, is_new3, merged3 = dedup.upsert_canonical_job(tx, off_row)
        assert not is_new3 and merged3 and j3.id == j1.id
        assert j3.url == "https://jobs.du.ac.bd/job_details/999"
        assert j3.trust_tier == "official"
        assert j3.grade == 9
        seen_urls = {x["url"] for x in j3.also_seen_on}
        assert "https://www.facebook.com/groups/bdgovt/posts/555" in seen_urls
        assert "https://t.me/bdgovt/777" in seen_urls

        # 4. Personal capture with exact same title/org MUST NOT merge with public job!
        pers_row = record(
            "Captured Post",
            "govt",
            "https://www.facebook.com/groups/private/posts/1",
            "Lecturer in Computer Science",
            "University of Dhaka",
            d,
        )
        pers_row["id"] = "personal-du-1234567890"
        pers_row.update(scope="personal", owner_id=uid, origin_kind="social_capture", trust_tier="social")
        jp, is_new_p, merged_p = dedup.upsert_canonical_job(tx, pers_row)
        assert is_new_p and not merged_p and jp.id != j1.id and jp.scope == "personal"


# ---------------------------------------------------------------------------
# Phase 2: Global Radar CRUD + Non-Blocking Run + Live Search
# ---------------------------------------------------------------------------


def test_global_radar_seed_crud_nonblocking_run_and_live_search(monkeypatch):
    m = _mods()
    db, net_guard = m.db, m.net_guard
    monkeypatch.setattr(net_guard, "resolve_host_ips", lambda host: ["93.184.216.34"])
    monkeypatch.setenv("SEARCH_PROVIDERS", "exa")
    monkeypatch.setenv("EXA_API_KEY", "exa-key")

    admin_c, free_c, pro_c = make_client(), make_client(), make_client()
    aid = signup(admin_c, "admin-rad@example.org", "Admin")
    make_admin(aid)
    signup(free_c, "free-rad@example.org", "Free")
    pid = signup(pro_c, "pro-rad@example.org", "Pro")
    make_pro(pid)

    # Default Bangladesh radar topics seeded automatically
    radar_list = admin_c.get("/api/admin/radar").json()["topics"]
    assert len(radar_list) == len(db.DEFAULT_RADAR_TOPICS)
    assert any("Teletalk" in t["name"] for t in radar_list)

    # Presets endpoint works for admin, 403 for non-admin
    assert free_c.get("/api/admin/presets").status_code == 403
    presets = admin_c.get("/api/admin/presets").json()["presets"]
    assert any("weworkremotely.com" in p["url"] for p in presets)

    # Create / update / delete custom radar topic
    cr = admin_c.post(
        "/api/admin/radar",
        json={"name": "BD Fintech Radar", "query": "fintech developer dhaka", "sector": "private"},
    )
    assert cr.status_code == 200, cr.text
    tid = cr.json()["topic"]["id"]
    assert admin_c.put(f"/api/admin/radar/{tid}", json={"cadence_hours": 4}).status_code == 200

    d = future_day(16)
    concurrent_write_ok = []

    def fake_exa_post(url, **kwargs):
        # Probe SQLite with BEGIN IMMEDIATE during external search I/O to verify non-blocking lock discipline
        db_file = str(db.engine.url).replace("sqlite:///", "")
        with sqlite3.connect(db_file, timeout=0.05) as probe:
            probe.execute("BEGIN IMMEDIATE")
            probe.execute("INSERT INTO audit (actor, action, created) VALUES ('probe', 'radar-ok', 1)")
            probe.commit()
            concurrent_write_ok.append(True)
        return httpx.Response(
            200,
            request=httpx.Request("POST", url),
            json={
                "results": [
                    {
                        "title": "Backend Engineer at bKash",
                        "url": "https://careers.bkash.example/be",
                        "highlights": [f"Deadline: {d}"],
                        "text": f"Position: Backend Engineer\nCompany: bKash\nLocation: Dhaka\nDeadline: {d}",
                    },
                    {
                        "title": "Fake Typing Job",
                        "url": "https://spam.example/typing",
                        "highlights": [f"Deadline: {d}"],
                        "text": f"Position: Typing Job\nCompany: Scam\nPay registration fee via bKash 500 tk. Deadline: {d}",
                    },
                ]
            },
        )

    monkeypatch.setattr(httpx, "post", fake_exa_post)
    # Simulate 403 on destination fetch so Exa bundled `content` fallback is verified!
    def fake_fetch_403(client, url, **kwargs):
        req = httpx.Request("GET", url)
        raise httpx.HTTPStatusError("Forbidden", request=req, response=httpx.Response(403, request=req))

    monkeypatch.setattr(net_guard, "safe_fetch", fake_fetch_403)

    run_res = admin_c.post(f"/api/admin/radar/{tid}/run")
    assert run_res.status_code == 200, run_res.text
    r_data = run_res.json()["result"]
    assert r_data["status"] == "ok"
    assert r_data["found"] == 1
    assert r_data["blocked_scams"] == 1
    assert concurrent_write_ok and all(concurrent_write_ok)

    # Delete custom topic
    assert admin_c.delete(f"/api/admin/radar/{tid}").status_code == 200

    # Live Explore Search: Free user gets 403, Pro user gets 200 with verified jobs
    assert free_c.post("/api/search/live", json={"query": "fintech developer"}).status_code == 403
    live_res = pro_c.post("/api/search/live", json={"query": "fintech developer", "include_social": False})
    assert live_res.status_code == 200, live_res.text
    live_data = live_res.json()
    assert live_data["ok"] is True
    assert live_data["found"] >= 1
    assert live_data["providers_used"] == ["exa"]
    assert any(j["title"] == "Backend Engineer" for j in live_data["jobs"])


# ---------------------------------------------------------------------------
# Phase 4 & 5: Clipper Token + Extension CORS, Employer Portal, HMAC Webhook
# ---------------------------------------------------------------------------


def test_clipper_token_bearer_auth_and_extension_cors():
    c = make_client()
    signup(c, "clipper@example.org", "Clipper User")
    assert c.get("/api/state").json()["clipper_configured"] is False

    tok_res = c.post("/api/clipper/token")
    assert tok_res.status_code == 200, tok_res.text
    token = tok_res.json()["token"]
    assert tok_res.json()["expires"] > 0
    assert c.get("/api/state").json()["clipper_configured"] is True

    # Unauthenticated client representing Chrome Extension
    ext = TestClient(_mods().main.app, base_url=HOST)
    ext_origin = "chrome-extension://abcdefghijklmnop"

    # Preflight OPTIONS succeeds with strict CORS headers (NO Access-Control-Allow-Credentials)
    pre = ext.options("/api/capture", headers={"Origin": ext_origin})
    assert pre.status_code == 204
    assert pre.headers["access-control-allow-origin"] == ext_origin
    assert "access-control-allow-credentials" not in pre.headers

    # POST /api/capture with valid Bearer token + X-JobWatch header works without session cookie!
    d = future_day(10)
    cap = ext.post(
        "/api/capture",
        headers={
            "Origin": ext_origin,
            "X-JobWatch": "1",
            "Authorization": f"Bearer {token}",
        },
        json={"text": f"Position: React Engineer\nCompany: Dhaka App Co\nDeadline: {d}"},
    )
    assert cap.status_code == 200, cap.text
    assert cap.headers["access-control-allow-origin"] == ext_origin
    assert cap.json()["job"]["title"] == "React Engineer"

    # Invalid bearer token returns 401
    bad_cap = ext.post(
        "/api/capture",
        headers={
            "Origin": ext_origin,
            "X-JobWatch": "1",
            "Authorization": "Bearer invalid-token-xyz",
        },
        json={"text": f"Position: Test\nDeadline: {d}"},
    )
    assert bad_cap.status_code == 401

    # Revoking clipper token invalidates it immediately
    assert c.delete("/api/clipper/token").status_code == 200
    assert c.get("/api/state").json()["clipper_configured"] is False
    revoked_cap = ext.post(
        "/api/capture",
        headers={
            "Origin": ext_origin,
            "X-JobWatch": "1",
            "Authorization": f"Bearer {token}",
        },
        json={"text": f"Position: After Revoke\nDeadline: {d}"},
    )
    assert revoked_cap.status_code == 401


def test_employer_post_portal_scam_block_and_admin_approval(monkeypatch):
    net_guard = _mods().net_guard
    monkeypatch.setattr(net_guard, "resolve_host_ips", lambda host: ["93.184.216.34"])

    anon_c, admin_c = make_client(), make_client()
    aid = signup(admin_c, "admin-emp@example.org", "Admin")
    make_admin(aid)
    d = future_day(15)

    # Scam blocked with 400
    scam_res = anon_c.post(
        "/api/employer/post",
        json={
            "contact_email": "scam@example.org",
            "title": "Easy Typing Job",
            "org": "Quick Money",
            "deadline": d,
            "info": "Pay registration fee via bKash 500 tk to confirm seat",
        },
    )
    assert scam_res.status_code == 400

    # SSRF URL blocked with 400
    assert anon_c.post(
        "/api/employer/post",
        json={
            "contact_email": "hr@example.org",
            "title": "Software Engineer",
            "org": "Dhaka Startup",
            "deadline": d,
            "url": "https://127.0.0.1/careers",
        },
    ).status_code == 400

    # Valid submission queued
    ok_res = anon_c.post(
        "/api/employer/post",
        json={
            "contact_email": "hr@dhakastartup.example",
            "title": "Full Stack Engineer",
            "org": "Dhaka Startup Ltd",
            "sector": "private",
            "deadline": d,
            "url": "https://dhakastartup.example/careers/fullstack",
            "location": "Dhaka",
            "info": "Python + React, 2+ years experience",
        },
    )
    assert ok_res.status_code == 200, ok_res.text
    sid = ok_res.json()["submission_id"]

    # Visible in Admin Console submissions with kind="employer"
    adm = admin_c.get("/api/admin").json()
    emp_sub = next(s for s in adm["submissions"] if s["kind"] == "employer" and s["id"] == sid)
    assert emp_sub["submitter"] == "hr@dhakastartup.example"
    assert emp_sub["status"] == "pending"

    # Admin approves -> publishes public Employer Verified job
    app_res = admin_c.post(f"/api/admin/employer-submissions/{sid}/approve")
    assert app_res.status_code == 200, app_res.text
    pub_id = app_res.json()["public_job_id"]

    pub_jobs = anon_c.get("/api/state").json()["jobs"]
    pub = next(j for j in pub_jobs if j["id"] == pub_id)
    assert pub["source"] == "Employer Verified"
    assert pub["origin_kind"] == "employer_post"
    assert pub["trust_tier"] == "portal"


def test_hmac_webhook_ingest(monkeypatch):
    net_guard = _mods().net_guard
    monkeypatch.setattr(net_guard, "resolve_host_ips", lambda host: ["93.184.216.34"])

    raw_c = TestClient(_mods().main.app, base_url=HOST)
    d = future_day(14)
    body = json.dumps(
        {
            "title": "Cloud DevOps Engineer",
            "org": "Chaldal Engineering",
            "sector": "private",
            "deadline": d,
            "url": "https://chaldal.tech/jobs/devops",
            "location": "Dhaka",
            "info": "Kubernetes & Terraform",
            "source": "External Monitor",
        }
    ).encode("utf-8")

    # Unconfigured INGEST_WEBHOOK_SECRET -> 503
    assert raw_c.post(
        "/api/webhooks/ingest",
        content=body,
        headers={"Content-Type": "application/json", "X-JobWatch-Signature": "sha256=deadbeef"},
    ).status_code == 503

    secret = "super-secret-webhook-key-2026"
    monkeypatch.setenv("INGEST_WEBHOOK_SECRET", secret)

    # Invalid signature -> 401
    assert raw_c.post(
        "/api/webhooks/ingest",
        content=body,
        headers={"Content-Type": "application/json", "X-JobWatch-Signature": "sha256=wrong"},
    ).status_code == 401

    # Valid HMAC signature succeeds WITHOUT X-JobWatch CSRF header!
    sig = "sha256=" + hmac.new(secret.encode("utf-8"), body, hashlib.sha256).hexdigest()
    res1 = raw_c.post(
        "/api/webhooks/ingest",
        content=body,
        headers={"Content-Type": "application/json", "X-JobWatch-Signature": sig},
    )
    assert res1.status_code == 200, res1.text
    assert res1.json()["ok"] is True
    assert res1.json()["merged"] is False

    # Second identical push merges cleanly
    res2 = raw_c.post(
        "/api/webhooks/ingest",
        content=body,
        headers={"Content-Type": "application/json", "X-JobWatch-Signature": sig},
    )
    assert res2.status_code == 200
    assert res2.json()["merged"] is True
    assert res2.json()["job_id"] == res1.json()["job_id"]


# ---------------------------------------------------------------------------
# Code-Review Audit Regression Tests (H1, H2, H4, H5, M2-M5, LOW3)
# ---------------------------------------------------------------------------


def test_h1_scam_guard_negation_and_govbd_mobile_money_bypass():
    scam_guard = _mods().scam_guard

    # Negated fee statements MUST NOT be falsely blocked!
    for legit in (
        "No application fee is required for this role.",
        "There is no registration fee. Apply freely online.",
        "Application fee is not required for candidates.",
        "কোনো আবেদন ফি নেই, সম্পূর্ণ বিনামূল্যে আবেদন করুন।",
    ):
        verdict = scam_guard.evaluate(
            "Software Engineer",
            "Dhaka Tech Ltd",
            info=legit,
            url="https://dhakatech.example/careers",
        )
        assert verdict["blocked"] is False, (legit, verdict)
        assert "payment_fee_demand" not in verdict["flags"]

    # Spoofed .gov.bd mention paired with bKash personal fee demand MUST STILL BE BLOCKED!
    spoof = scam_guard.evaluate(
        "Office Assistant",
        "Fake Portal",
        info="Like .gov.bd! Send 500 tk via bKash personal 01700000000 to register.",
    )
    assert spoof["blocked"] is True
    assert "payment_fee_demand" in spoof["flags"]


def test_h2_m3_exa_utc_timestamp_not_in_future_and_trust_env_false(monkeypatch):

    m = _mods()
    db, search_providers = m.db, m.search_providers
    monkeypatch.setenv("SEARCH_PROVIDERS", "exa")
    monkeypatch.setenv("EXA_API_KEY", "exa-key")

    # Verify upstream client disables ambient proxy env & redirects
    c = search_providers._make_upstream_client()
    try:
        assert c._trust_env is False
        assert c.follow_redirects is False
    finally:
        c.close()

    seen_start = []

    def fake_exa(url, **kwargs):
        seen_start.append(kwargs["json"]["startPublishedDate"])
        return httpx.Response(
            200, request=httpx.Request("POST", url), json={"results": []}
        )

    monkeypatch.setattr(httpx, "post", fake_exa)
    with db.Session.begin() as tx:
        search_providers.search_routed(tx, "python dhaka", recency_hours=2)

    assert len(seen_start) == 1
    parsed = datetime.strptime(seen_start[0], "%Y-%m-%dT%H:%M:%SZ").replace(
        tzinfo=UTC
    )
    now_utc = datetime.now(UTC)
    # Must NOT be in the future (catches Asia/Dhaka +06:00 formatted with 'Z' bug!)
    assert parsed <= now_utc
    assert (now_utc - parsed).total_seconds() >= 3600


def test_h4_presets_all_have_valid_source_sectors():
    dynamic_sources = _mods().dynamic_sources
    for preset in dynamic_sources.RECOMMENDED_PRESETS:
        assert preset["sector"] in ("govt", "private"), preset
        assert "/" not in preset["name"] and "\\" not in preset["name"], preset


def test_h5_dedup_same_source_revises_deadline_and_triggers_notice():
    m = _mods()
    db, dedup, record = m.db, m.dedup, m.record
    c = make_client()
    signup(c, "watcher-dedup@example.org", "Watcher")

    d1 = future_day(10)
    d2 = future_day(18)
    with db.Session.begin() as tx:
        row1 = record(
            "Tech Portal",
            "private",
            "https://portal.example.org/jobs/42",
            "Backend Developer",
            "Dhaka Soft",
            d1,
        )
        row1.update(scope="public", origin_kind="admin_source", trust_tier="portal")
        j, is_new, _ = dedup.upsert_canonical_job(tx, row1)
        assert is_new

    # User saves job & schedules reminder so deadline_changed triggers revision update
    assert c.post(f"/api/save/{j.id}").status_code == 200
    assert c.post("/api/reminders", json={"job_id": j.id, "days": 2}).status_code == 200

    # Same-URL / same-tier re-sync arrives with extended deadline d2
    with db.Session.begin() as tx:
        row2 = record(
            "Tech Portal",
            "private",
            "https://portal.example.org/jobs/42",
            "Backend Developer",
            "Dhaka Soft",
            d2,
        )
        row2.update(scope="public", origin_kind="admin_source", trust_tier="portal")
        j_upd, is_new2, merged2 = dedup.upsert_canonical_job(tx, row2)
        assert not is_new2 and merged2 and j_upd.id == j.id
        assert j_upd.deadline == d2

    st = c.get("/api/state").json()
    assert any(n["kind"] == "update" and n["job_id"] == j.id for n in st["notices"])


def test_m2_extension_origin_with_cookie_and_bad_bearer_returns_401():
    c = make_client()
    signup(c, "cookie-ext@example.org", "Cookie User")
    d = future_day(12)

    # Even though `c` holds a valid session cookie, chrome-extension:// origin with bad Bearer MUST return 401!
    res = c.post(
        "/api/capture",
        headers={
            "Origin": "chrome-extension://maliciousid",
            "X-JobWatch": "1",
            "Authorization": "Bearer wrong-token",
        },
        json={"text": f"Position: Test\nCompany: Co\nDeadline: {d}"},
    )
    assert res.status_code == 401


def test_m4_live_search_two_letter_query_and_503_when_unconfigured():
    pro_c = make_client()
    pid = signup(pro_c, "live-short@example.org", "Pro Short")
    make_pro(pid)

    # 2-letter query "AI" must NOT fail validation (422); with no search provider configured, returns 503!
    res = pro_c.post("/api/search/live", json={"query": "AI"})
    assert res.status_code == 503


def test_low3_jsonld_rejects_embedded_credentials_in_url():
    structured_jobs = _mods().structured_jobs
    d = future_day(14)
    html = f"""
    <script type="application/ld+json">
    {{
      "@type": "JobPosting",
      "title": "Security Engineer",
      "hiringOrganization": {{"name": "SafeCorp"}},
      "validThrough": "{d}",
      "url": "https://user:pass@evil.example/phish"
    }}
    </script>
    """
    rows = structured_jobs.extract_jsonld_jobs(
        html, "https://safecorp.example/careers", "SafeCorp"
    )
    assert len(rows) == 1
    assert rows[0]["url"] == "https://safecorp.example/careers"


def test_apify_and_meta_graph_webhook_ingest(monkeypatch):
    m = _mods()
    db, main, net_guard = m.db, m.main, m.net_guard
    monkeypatch.setenv("INGEST_WEBHOOK_SECRET", "apify-secret-xyz")
    d = future_day(15)

    apify_items = [
        {
            "pageName": "SujogNow Jobs",
            "url": "https://www.facebook.com/sujognowjobs/posts/1001",
            "text": (
                f"HIRING | Management Trainee Officer (MTO) | Shahjalal Islami Bank PLC\n"
                f"Location: Dhaka\nApplication Deadline: {d}"
            ),
        },
        {
            "pageName": "SujogNow Jobs",
            "url": "https://www.facebook.com/sujognowjobs/posts/1002",
            "text": f"Urgent Hiring! Typing Job! Send 500 tk via bKash personal to register. Deadline: {d}",
        },
        {
            "pageName": "SujogNow Jobs",
            "url": "https://www.facebook.com/sujognowjobs/posts/1003",
            "text": "2026 just popped. Hello, 2027! New goals. New internships. Happy New Year from Team Fresherz!",
        },
        {
            "pageName": "SujogNow Jobs",
            "url": "https://www.facebook.com/sujognowjobs/posts/1004",
            "text": "পলাশের CV-র প্রথম পাতার অর্ধেকটাই ছিল বাবার নাম। জব পোস্টে চাইলে তবেই দাও, খালি জায়গায় প্রজেক্ট তোলো।",
        },
    ]

    def fake_safe_fetch(client, url, **kwargs):
        assert "api.apify.com/v2/datasets/ds_fb_12345/items" in url
        return url, json.dumps(apify_items).encode(), "application/json"

    monkeypatch.setattr(net_guard, "safe_fetch", fake_safe_fetch)

    raw_client = TestClient(main.app, base_url=HOST)
    bad = raw_client.post(
        "/api/webhooks/ingest",
        headers={"X-JobWatch-Secret": "wrong"},
        json={"resource": {"defaultDatasetId": "ds_fb_12345"}},
    )
    assert bad.status_code == 401

    ok = raw_client.post(
        "/api/webhooks/ingest",
        headers={"X-JobWatch-Secret": "apify-secret-xyz"},
        json={"resource": {"defaultDatasetId": "ds_fb_12345"}},
    )
    assert ok.status_code == 200, ok.text
    body = ok.json()
    assert body["ingested"] == 1
    assert body["scams_blocked"] == 1
    assert body["skipped"] == 2

    with db.Session() as s:
        job = s.get(db.Job, body["job_ids"][0])
        assert job is not None
        assert job.title == "Management Trainee Officer (MTO)"
        assert job.org == "Shahjalal Islami Bank PLC"
        assert job.source == "SujogNow Jobs"
        assert job.trust_tier == "social"
        assert job.deadline == d

    meta_ok = raw_client.post(
        "/api/webhooks/ingest",
        headers={"X-JobWatch-Secret": "apify-secret-xyz"},
        json={
            "data": [
                {
                    "source": "JobWatch Official Page",
                    "permalink_url": "https://www.facebook.com/jobwatchbd/posts/555",
                    "message": (
                        f"Position: Junior Backend Engineer\nCompany: Dhaka Cloud\n"
                        f"Location: Dhaka\nDeadline: {d}"
                    ),
                }
            ]
        },
    )
    assert meta_ok.status_code == 200, meta_ok.text
    assert meta_ok.json()["ingested"] == 1
