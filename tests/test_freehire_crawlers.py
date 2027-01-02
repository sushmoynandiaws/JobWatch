"""Offline mocked unit tests for Freehire Pillars 1 & 2 (ATS adapters, catalog, Teletalk, bandit, swarm CLI)."""

import json
import os
import sys
import tempfile
from datetime import datetime, timedelta
from pathlib import Path
from types import SimpleNamespace

import httpx
import pytest

_STANDALONE_TMP = None
_MODS: SimpleNamespace | None = None


def _mods() -> SimpleNamespace:
    global _STANDALONE_TMP, _MODS
    if _MODS is None:
        if "app.db" not in sys.modules:
            _STANDALONE_TMP = tempfile.TemporaryDirectory(ignore_cleanup_errors=True)
            os.environ["DATABASE_URL"] = "sqlite:///" + str(
                Path(_STANDALONE_TMP.name) / "freehire_crawlers.db"
            )
            os.environ["WORKERS"] = "0"
        from app import (
            bandit_poller,
            crawler_cli,
            db,
            dedup,
            dynamic_sources,
            net_guard,
            structured_jobs,
            teletalk_harvester,
            vector_rag,
            worker,
        )
        from app.sources import DH

        _MODS = SimpleNamespace(
            bandit_poller=bandit_poller,
            crawler_cli=crawler_cli,
            db=db,
            dedup=dedup,
            dynamic_sources=dynamic_sources,
            net_guard=net_guard,
            structured_jobs=structured_jobs,
            teletalk_harvester=teletalk_harvester,
            vector_rag=vector_rag,
            worker=worker,
            DH=DH,
        )
    return _MODS


def _future_day(days: int = 20) -> str:
    m = _mods()
    return (datetime.now(m.DH).date() + timedelta(days=days)).isoformat()


def _past_day(days: int = 10) -> str:
    m = _mods()
    return (datetime.now(m.DH).date() - timedelta(days=days)).isoformat()


@pytest.fixture(autouse=True)
def clean_db(monkeypatch):
    m = _mods()
    assert "sqlite" in str(m.db.engine.url)
    m.db.Base.metadata.drop_all(m.db.engine)
    m.db.init()
    monkeypatch.setattr(m.net_guard, "resolve_host_ips", lambda host: ["93.184.216.34"])
    monkeypatch.setattr(m.teletalk_harvester, "POLITE_DELAY_SEC", 0.0)
    monkeypatch.delenv("JOB_AI_PROVIDER", raising=False)
    monkeypatch.delenv("JOB_AI_KEY", raising=False)


# ---------------------------------------------------------------------------
# 1. Workable v3 + v1 fallback + SSRF checks
# ---------------------------------------------------------------------------


def test_workable_v3_and_v1_fallback(monkeypatch):
    m = _mods()
    sj = m.structured_jobs
    seen_reqs: list[tuple[str, str, bytes]] = []

    def handler_v3(request: httpx.Request) -> httpx.Response:
        seen_reqs.append((request.method, str(request.url), request.content))
        assert request.method == "POST"
        assert str(request.url) == "https://apply.workable.com/api/v3/accounts/acme/jobs"
        assert json.loads(request.content) == {
            "query": "",
            "location": [],
            "department": [],
            "worktype": [],
            "remote": [],
        }
        return httpx.Response(
            200,
            headers={"content-type": "application/json"},
            json={
                "results": [
                    {
                        "shortcode": "BD123",
                        "title": "Senior Backend Engineer",
                        "remote": True,
                        "workplace": "remote",
                        "location": {"city": "Dhaka", "country": "Bangladesh"},
                        "department": ["Engineering"],
                    },
                    {
                        "shortcode": "US999",
                        "title": "Account Executive",
                        "remote": True,
                        "location": {"city": "Austin", "country": "United States Only"},
                        "department": ["Sales"],
                    },
                ]
            },
        )

    with httpx.Client(transport=httpx.MockTransport(handler_v3)) as client:
        rows, warns = sj.fetch_ats_jobs(client, "workable", "acme", source_name="Acme")
    assert len(rows) == 1
    assert rows[0]["title"] == "Senior Backend Engineer"
    assert rows[0]["url"] == "https://apply.workable.com/acme/j/BD123/"
    assert rows[0]["trust_tier"] == "official"
    assert warns == []

    # Fallback to v1 widget GET when v3 fails (500) or returns empty
    def handler_fallback(request: httpx.Request) -> httpx.Response:
        if "/api/v3/" in str(request.url):
            return httpx.Response(503, text="unavailable")
        assert request.method == "GET"
        assert str(request.url) == "https://apply.workable.com/api/v1/widget/accounts/acme"
        return httpx.Response(
            200,
            headers={"content-type": "application/json"},
            json={
                "jobs": [
                    {
                        "title": "QA Automation Engineer",
                        "url": "https://apply.workable.com/acme/j/QA42/",
                        "city": "Dhaka",
                        "country": "Bangladesh",
                        "telecommuting": True,
                        "department": "QA",
                    }
                ]
            },
        )

    with httpx.Client(transport=httpx.MockTransport(handler_fallback)) as client:
        fb_rows, _ = sj.fetch_ats_jobs(client, "workable", "acme", source_name="Acme")
    assert len(fb_rows) == 1
    assert fb_rows[0]["title"] == "QA Automation Engineer"
    assert fb_rows[0]["url"] == "https://apply.workable.com/acme/j/QA42/"

    # Empty v3 also falls back to v1
    def handler_empty_v3(request: httpx.Request) -> httpx.Response:
        if "/api/v3/" in str(request.url):
            return httpx.Response(
                200, headers={"content-type": "application/json"}, json={"results": []}
            )
        return httpx.Response(
            200,
            headers={"content-type": "application/json"},
            json={
                "jobs": [
                    {
                        "title": "DevOps Engineer",
                        "shortlink": "https://apply.workable.com/j/DEV99",
                        "city": "Remote",
                        "country": "Worldwide",
                        "telecommuting": True,
                    }
                ]
            },
        )

    with httpx.Client(transport=httpx.MockTransport(handler_empty_v3)) as client:
        fb2_rows, _ = sj.fetch_ats_jobs(client, "workable", "acme", source_name="Acme")
    assert len(fb2_rows) == 1 and fb2_rows[0]["title"] == "DevOps Engineer"

    # SSRF guard on POST rejects redirects and private resolved IPs
    def handler_redirect(request: httpx.Request) -> httpx.Response:
        return httpx.Response(302, headers={"location": "https://127.0.0.1/secret"})

    with (
        httpx.Client(transport=httpx.MockTransport(handler_redirect)) as client,
        pytest.raises(m.net_guard.UnsafeURL),
    ):
        sj._safe_json_request(
            client,
            "POST",
            "https://apply.workable.com/api/v3/accounts/acme/jobs",
            payload={"query": ""},
        )

    monkeypatch.setattr(m.net_guard, "resolve_host_ips", lambda host: ["127.0.0.1"])
    with (
        httpx.Client(transport=httpx.MockTransport(handler_v3)) as client,
        pytest.raises(m.net_guard.UnsafeURL),
    ):
        sj._safe_json_request(
            client,
            "POST",
            "https://apply.workable.com/api/v3/accounts/acme/jobs",
            payload={"query": ""},
        )


# ---------------------------------------------------------------------------
# 2. All 6 new zero-LLM JSON adapters
# ---------------------------------------------------------------------------


def test_new_ats_adapters_workday_smartrecruiters_bamboohr_recruitee_breezy():
    m = _mods()
    sj = m.structured_jobs
    d_future = _future_day(18)
    d_past = _past_day(5)

    # Workday strict token validation
    for bad in ("acme|wd1", "acme|wd999|site", "../x|wd1|site", "acme|xx1|site"):
        with pytest.raises(ValueError):
            sj.fetch_ats_jobs(None, "workday", bad, source_name="BadWD")

    bamboohr_accept_seen: list[str] = []

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url == "https://unilever.wd3.myworkdayjobs.com/wday/cxs/unilever/External/jobs":
            assert request.method == "POST"
            assert json.loads(request.content) == {
                "appliedFacets": {},
                "limit": 20,
                "offset": 0,
                "searchText": "",
            }
            return httpx.Response(
                200,
                headers={"content-type": "application/json"},
                json={
                    "jobPostings": [
                        {
                            "title": "Supply Chain Analyst",
                            "externalPath": "/job/Dhaka/Supply-Chain_R1",
                            "locationsText": "Dhaka, Bangladesh",
                            "postedOn": "Posted Today",
                        },
                        {
                            "title": "London Manager",
                            "externalPath": "/job/London/Mgr_R2",
                            "locationsText": "London, UK",
                        },
                    ]
                },
            )
        if url == "https://api.smartrecruiters.com/v1/companies/Wise/postings?limit=50":
            return httpx.Response(
                200,
                headers={"content-type": "application/json"},
                json={
                    "content": [
                        {
                            "id": "SR100",
                            "name": "Compliance Officer",
                            "company": {"identifier": "Wise", "name": "Wise"},
                            "location": {
                                "city": "Dhaka",
                                "country": "bd",
                                "remote": False,
                                "fullLocation": "Dhaka, , Bangladesh",
                            },
                            "department": {"label": "Risk"},
                        },
                        {
                            "id": "SR101",
                            "name": "US Only Recruiter",
                            "company": {"identifier": "Wise", "name": "Wise"},
                            "location": {
                                "city": "Austin",
                                "country": "us",
                                "remote": True,
                                "fullLocation": "Austin, US only",
                            },
                        },
                    ]
                },
            )
        if url == "https://beehiiv.bamboohr.com/careers/list":
            bamboohr_accept_seen.append(request.headers.get("accept", ""))
            return httpx.Response(
                200,
                headers={"content-type": "application/json"},
                json={
                    "result": [
                        {
                            "id": "77",
                            "jobOpeningName": "Full Stack Engineer",
                            "departmentLabel": "Engineering",
                            "employmentStatusLabel": "Full-Time",
                            "atsLocation": {"country": "Worldwide"},
                            "isRemote": True,
                            "locationType": "1",
                        }
                    ]
                },
            )
        if url == "https://mailerlite.recruitee.com/api/offers":
            return httpx.Response(
                200,
                headers={"content-type": "application/json"},
                json={
                    "offers": [
                        {
                            "title": "Python Backend Developer",
                            "slug": "python-backend",
                            "careers_url": "https://mailerlite.recruitee.com/o/python-backend",
                            "location": "Remote",
                            "remote": True,
                            "department": "Engineering",
                            "salary": {"min": "60000", "max": "80000", "currency": "USD"},
                            "close_at": f"{d_future}T12:00:00Z",
                        },
                        {
                            "title": "Expired Offer",
                            "slug": "expired",
                            "location": "Remote",
                            "remote": True,
                            "close_at": f"{d_past}T00:00:00Z",
                        },
                    ]
                },
            )
        if url == "https://telus.breezy.hr/json":
            return httpx.Response(
                200,
                headers={"content-type": "application/json"},
                json=[
                    {
                        "id": "bz1",
                        "name": "AI Data Evaluator",
                        "url": "https://telus.breezy.hr/p/bz1-ai-data",
                        "location": {
                            "name": "Dhaka",
                            "country": {"name": "Bangladesh"},
                            "is_remote": True,
                        },
                        "department": "AI Ops",
                        "company": {"name": "TELUS Digital"},
                    }
                ],
            )
        raise AssertionError(f"Unexpected URL: {url}")

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        wd_rows, _ = sj.fetch_ats_jobs(
            client, "workday", "unilever|wd3|External", source_name="Unilever"
        )
        sr_rows, _ = sj.fetch_ats_jobs(
            client, "smartrecruiters", "Wise", source_name="Wise"
        )
        bb_rows, _ = sj.fetch_ats_jobs(
            client, "bamboohr", "beehiiv", source_name="beehiiv"
        )
        rc_rows, _ = sj.fetch_ats_jobs(
            client, "recruitee", "mailerlite", source_name="MailerLite"
        )
        bz_rows, _ = sj.fetch_ats_jobs(
            client, "breezy", "telus", source_name="TELUS Digital"
        )

    assert len(wd_rows) == 1
    assert wd_rows[0]["title"] == "Supply Chain Analyst"
    assert wd_rows[0]["url"] == "https://unilever.wd3.myworkdayjobs.com/External/job/Dhaka/Supply-Chain_R1"
    assert wd_rows[0]["trust_tier"] == "official"

    assert len(sr_rows) == 1
    assert sr_rows[0]["title"] == "Compliance Officer"
    assert sr_rows[0]["url"] == "https://jobs.smartrecruiters.com/Wise/SR100"

    assert bamboohr_accept_seen == ["application/json"]
    assert len(bb_rows) == 1
    assert bb_rows[0]["url"] == "https://beehiiv.bamboohr.com/careers/77"

    assert len(rc_rows) == 1
    assert rc_rows[0]["title"] == "Python Backend Developer"
    assert rc_rows[0]["deadline"] == d_future
    assert "60000" in rc_rows[0]["info"]

    assert len(bz_rows) == 1
    assert bz_rows[0]["title"] == "AI Data Evaluator"
    assert bz_rows[0]["org"] == "TELUS Digital"


def test_json_feed_remotive_jobicy_and_bd_remote_filter():
    m = _mods()
    sj = m.structured_jobs

    # Unit matrix for matches_location_filter
    for accepted in (
        "Bangladesh",
        "Dhaka, Bangladesh",
        "Chattogram",
        "Chittagong",
        "Sylhet",
        "Khulna",
        "Rajshahi",
        "Worldwide",
        "Anywhere",
        "Global",
        "APAC",
        "Asia",
        "GMT+6",
        "UTC+6",
        "Remote",
        "Home Based - Americas; Home based - Worldwide",
    ):
        assert sj.matches_location_filter(accepted, None), f"Expected match: {accepted}"

    for rejected in (
        "US only",
        "USA only",
        "United States only",
        "UK only",
        "EU only",
        "Canada only",
        "North America only",
        "Remote - US Only",
        "Remote (USA only)",
        "Remote - US",
        "Remote, United Kingdom",
        "USA",
        "Berlin, Germany",
        "",
    ):
        assert not sj.matches_location_filter(rejected, None), f"Expected reject: {rejected}"

    assert sj.matches_location_filter("Berlin, Germany", "*")

    # Invalid json_feed token rejected
    with pytest.raises(ValueError):
        sj.fetch_ats_jobs(None, "json_feed", "unknown_feed", source_name="BadFeed")

    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        if url == "https://remotive.com/api/remote-jobs?limit=60":
            return httpx.Response(
                200,
                headers={"content-type": "application/json"},
                json={
                    "jobs": [
                        {
                            "title": "Staff SRE",
                            "url": "https://remotive.com/remote-jobs/devops/staff-sre-1",
                            "company_name": "CloudCo",
                            "candidate_required_location": "Worldwide",
                            "salary": "$110k-$140k",
                            "category": "DevOps",
                            "description": "<p>Async global team</p>",
                        },
                        {
                            "title": "US Tax Specialist",
                            "url": "https://remotive.com/remote-jobs/finance/us-tax-2",
                            "company_name": "TaxCo",
                            "candidate_required_location": "USA Only",
                            "description": "<p>US only</p>",
                        },
                    ]
                },
            )
        if url == "https://jobicy.com/api/v2/remote-jobs?count=50":
            return httpx.Response(
                200,
                headers={"content-type": "application/json"},
                json={
                    "jobs": [
                        {
                            "jobTitle": "ML Platform Engineer",
                            "url": "https://jobicy.com/jobs/10-ml-platform",
                            "companyName": "OpenAI Labs",
                            "jobGeo": "APAC",
                            "jobLevel": "Senior",
                            "annualSalaryMin": 90000,
                            "annualSalaryMax": 120000,
                            "salaryCurrency": "USD",
                            "jobExcerpt": "Remote across APAC & GMT+6",
                        },
                        {
                            "jobTitle": "US Account Exec",
                            "url": "https://jobicy.com/jobs/11-us-ae",
                            "companyName": "SalesCo",
                            "jobGeo": "USA",
                            "jobExcerpt": "United States only",
                        },
                    ]
                },
            )
        raise AssertionError(f"Unexpected URL: {url}")

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        rem_rows, _ = sj.fetch_ats_jobs(
            client, "json_feed", "remotive", source_name="Remotive"
        )
        job_rows, _ = sj.fetch_ats_jobs(
            client, "json_feed", "jobicy", source_name="Jobicy"
        )

    assert len(rem_rows) == 1 and rem_rows[0]["title"] == "Staff SRE"
    assert rem_rows[0]["org"] == "CloudCo"
    assert len(job_rows) == 1 and job_rows[0]["title"] == "ML Platform Engineer"
    assert job_rows[0]["org"] == "OpenAI Labs"


# ---------------------------------------------------------------------------
# 3. detect_board URL classification + SSRF rejection
# ---------------------------------------------------------------------------


def test_detect_board_all_patterns_and_ssrf_rejection():
    sj = _mods().structured_jobs

    cases = [
        ("https://boards.greenhouse.io/gitlab", "ats", "greenhouse", "gitlab", "private"),
        ("https://job-boards.greenhouse.io/cloudflare/jobs/123", "ats", "greenhouse", "cloudflare", "private"),
        ("https://jobs.lever.co/kinsta", "ats", "lever", "kinsta", "private"),
        ("https://jobs.ashbyhq.com/supabase", "ats", "ashby", "supabase", "private"),
        ("https://apply.workable.com/brain-station-23/", "ats", "workable", "brain-station-23", "private"),
        (
            "https://unilever.wd3.myworkdayjobs.com/en-US/Unilever_Experienced_Professionals",
            "ats",
            "workday",
            "unilever|wd3|Unilever_Experienced_Professionals",
            "private",
        ),
        ("https://careers.smartrecruiters.com/DeliveryHero", "ats", "smartrecruiters", "DeliveryHero", "private"),
        ("https://beehiiv.bamboohr.com/careers", "ats", "bamboohr", "beehiiv", "private"),
        ("https://mailerlite.recruitee.com", "ats", "recruitee", "mailerlite", "private"),
        ("https://telus.breezy.hr", "ats", "breezy", "telus", "private"),
        ("https://t.me/s/bdjobcirculars", "telegram_channel", "telegram", "bdjobcirculars", "private"),
        ("https://t.me/bdjobcirculars", "telegram_channel", "telegram", "bdjobcirculars", "private"),
        ("https://bitac.teletalk.com.bd/", "html_jsonld", "teletalk", "bitac", "govt"),
        ("https://example.org/jobs.xml", "rss", "rss", "example.org", "private"),
        ("https://example.org/careers/rss", "rss", "rss", "example.org", "private"),
        ("https://example.org/feed", "rss", "rss", "example.org", "private"),
        ("https://example.org/atom", "rss", "rss", "example.org", "private"),
        ("https://careers.example.com/openings", "html_jsonld", "html_jsonld", "careers.example.com", "private"),
    ]
    for url, kind, provider, board, sector in cases:
        res = sj.detect_board(url)
        assert res is not None, f"Failed to detect: {url}"
        assert res["kind"] == kind, url
        assert res["provider"] == provider, url
        assert res["board"] == board, url
        assert res["sector"] == sector, url
        assert isinstance(res["config"], dict) and res["name"]

    for unsafe in (
        "http://boards.greenhouse.io/gitlab",
        "https://127.0.0.1/careers",
        "https://localhost/careers",
        "https://169.254.169.254/latest/meta-data",
        "https://internal.local/jobs",
        "file:///etc/passwd",
        "javascript:alert(1)",
    ):
        assert sj.detect_board(unsafe) is None, f"Should reject unsafe URL: {unsafe}"


# ---------------------------------------------------------------------------
# 4. boards_catalog.json schema & sync_board_catalog idempotency
# ---------------------------------------------------------------------------


def test_boards_catalog_schema_and_sync_idempotency():
    m = _mods()
    catalog_path = m.dynamic_sources.BOARD_CATALOG_PATH
    assert catalog_path.is_file()
    entries = json.loads(catalog_path.read_text(encoding="utf-8"))
    assert len(entries) >= 51
    assert {"Brain Station 23", "Therap (BD) Ltd.", "Optimizely", "Kaz Software"} <= {
        item["name"] for item in entries
    }

    names = set()
    for item in entries:
        assert set(item.keys()) == {"name", "kind", "url", "sector", "interval_min", "config"}
        assert "/" not in item["name"] and "\\" not in item["name"]
        assert not any(ord(c) < 32 for c in item["name"])
        assert item["name"] not in names
        names.add(item["name"])
        assert item["sector"] in ("govt", "private")
        assert isinstance(item["interval_min"], int) and item["interval_min"] >= 5
        assert m.net_guard.validate_public_url(item["url"], resolve_dns=False)
        if item["kind"] == "ats":
            prov = item["config"]["provider"]
            tok = item["config"]["board_token"]
            assert prov in m.structured_jobs.ATS_PROVIDERS
            assert m.structured_jobs.validate_ats_token(prov, tok)

    with m.db.Session.begin() as s:
        added_first = m.dynamic_sources.sync_board_catalog(s)
    assert added_first == len(entries)

    # Admin disables one board and edits another -> second sync must NOT overwrite either
    first_name = entries[0]["name"]
    second_name = entries[1]["name"]
    with m.db.Session.begin() as s:
        s1 = s.get(m.db.Source, first_name)
        s2 = s.get(m.db.Source, second_name)
        assert s1.custom is True and s1.enabled is True and s1.created_by == "catalog"
        s1.enabled = False
        s2.interval_min = 180

    with m.db.Session.begin() as s:
        added_second = m.dynamic_sources.sync_board_catalog(s)
    assert added_second == 0

    with m.db.Session() as s:
        assert s.get(m.db.Source, first_name).enabled is False
        assert s.get(m.db.Source, second_name).interval_min == 180


def test_dynamic_sources_routes_html_jsonld_and_json_feed():
    m = _mods()
    d_future = _future_day(15)
    jsonld_html = f"""
    <html><head>
      <script type="application/ld+json">
      {{
        "@context": "https://schema.org",
        "@type": "JobPosting",
        "title": "Assistant Programmer",
        "hiringOrganization": {{"@type": "Organization", "name": "BITAC"}},
        "validThrough": "{d_future}",
        "url": "https://bitac.teletalk.com.bd/circular-2027.pdf"
      }}
      </script>
    </head><body>BITAC Circular</body></html>
    """

    def handler(request: httpx.Request) -> httpx.Response:
        if "bitac.teletalk.com.bd" in str(request.url):
            return httpx.Response(
                200, headers={"content-type": "text/html"}, text=jsonld_html
            )
        return httpx.Response(
            200,
            headers={"content-type": "application/json"},
            json={
                "jobs": [
                    {
                        "title": "Remote Rust Engineer",
                        "url": "https://remotive.com/remote-jobs/dev/rust-1",
                        "company_name": "RustCo",
                        "candidate_required_location": "Worldwide",
                        "description": "Async remote",
                    }
                ]
            },
        )

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        rows_html, _ = m.dynamic_sources.fetch_custom_source(
            client,
            {
                "name": "BITAC Teletalk",
                "kind": "html_jsonld",
                "url": "https://bitac.teletalk.com.bd/",
                "sector": "govt",
                "config": {},
            },
        )
        rows_jf, _ = m.dynamic_sources.fetch_custom_source(
            client,
            {
                "name": "Remotive",
                "kind": "json_feed",
                "url": "https://remotive.com/remote-jobs",
                "sector": "private",
                "config": {"board_token": "remotive"},
            },
        )
    assert len(rows_html) == 1 and rows_html[0]["sector"] == "govt"
    assert len(rows_jf) == 1 and rows_jf[0]["title"] == "Remote Rust Engineer"


# ---------------------------------------------------------------------------
# 5. Teletalk crt.sh harvester
# ---------------------------------------------------------------------------


def test_teletalk_harvester_crtsh_filtering_portal_and_harvest(monkeypatch):
    m = _mods()
    th = m.teletalk_harvester
    d_future = _future_day(22)
    d_past = _past_day(15)

    crt_payload = [
        {"name_value": "oldagency.teletalk.com.bd", "entry_timestamp": "2026-01-01T00:00:00"},
        {"name_value": "*.teletalk.com.bd\nwww.teletalk.com.bd\nmail.teletalk.com.bd", "entry_timestamp": "2026-12-30T00:00:00"},
        {"name_value": "alljobs.teletalk.com.bd\nvas.teletalk.com.bd\ndev.teletalk.com.bd\ntest.teletalk.com.bd\nstaging.teletalk.com.bd", "entry_timestamp": "2026-12-30T01:00:00"},
        {"name_value": "smtp.teletalk.com.bd\nftp.teletalk.com.bd\nns1.teletalk.com.bd\nns2.teletalk.com.bd\ncpanel.teletalk.com.bd\nwebmail.teletalk.com.bd", "entry_timestamp": "2026-12-30T02:00:00"},
        {"name_value": "demo.dpe.teletalk.com.bd\nevil.com", "entry_timestamp": "2026-12-30T03:00:00"},
        {"name_value": "dpe.teletalk.com.bd\ndpe.teletalk.com.bd", "entry_timestamp": "2026-12-31T10:00:00"},
        {"name_value": "bpsc.teletalk.com.bd", "entry_timestamp": "2026-12-29T08:00:00"},
    ]

    dpe_html = f"""
    <html>
      <head><title>Directorate of Primary Education (DPE) | Powered By Teletalk</title></head>
      <body>
        <h2>Ongoing Circular</h2>
        <p><a href="/circular_2027.pdf">Assistant Teacher Recruitment Circular 2027</a>
        — Last date of application: {d_future}</p>
        <p><a href="/old_2025.pdf">Old Circular Dated: {d_past}</a></p>
      </body>
    </html>
    """
    bpsc_expired_html = f"""
    <html>
      <head><title>BPSC | Powered By Teletalk</title></head>
      <body><a href="/expired.pdf">45th BCS Circular</a> Deadline: {d_past}</body>
    </html>
    """

    def fake_safe_fetch(client, url, **kwargs):
        if url == th.CRT_SH_URL:
            return url, json.dumps(crt_payload).encode("utf-8"), "application/json"
        if url == "https://dpe.teletalk.com.bd/":
            return url, dpe_html.encode("utf-8"), "text/html"
        if url == "https://bpsc.teletalk.com.bd/":
            return url, bpsc_expired_html.encode("utf-8"), "text/html"
        raise httpx.ConnectError("unreachable")

    monkeypatch.setattr(m.net_guard, "safe_fetch", fake_safe_fetch)

    # Discovery order (newest entry_timestamp first) + filtering + cap
    discovered = th.discover_teletalk_subdomains(max_hosts=2)
    assert discovered == ["dpe.teletalk.com.bd", "bpsc.teletalk.com.bd"]

    all_discovered = th.discover_teletalk_subdomains(max_hosts=10)
    assert all_discovered == [
        "dpe.teletalk.com.bd",
        "bpsc.teletalk.com.bd",
        "oldagency.teletalk.com.bd",
    ]

    # Invalid/excluded hosts rejected cleanly without calling fetch
    for bad_host in ("www.teletalk.com.bd", "*.teletalk.com.bd", "evil.com", "demo.dpe.teletalk.com.bd", "alljobs.teletalk.com.bd"):
        assert th.probe_teletalk_portal(bad_host) == []

    # Active portal extraction
    dpe_rows = th.probe_teletalk_portal("dpe.teletalk.com.bd")
    assert len(dpe_rows) == 1
    assert dpe_rows[0]["title"] == "Assistant Teacher Recruitment Circular 2027"
    assert dpe_rows[0]["org"] == "Directorate of Primary Education (DPE)"
    assert dpe_rows[0]["deadline"] == d_future
    assert dpe_rows[0]["url"] == "https://dpe.teletalk.com.bd/circular_2027.pdf"
    assert dpe_rows[0]["sector"] == "govt"
    assert dpe_rows[0]["trust_tier"] == "official"
    assert dpe_rows[0]["origin_kind"] == "teletalk_harvest"

    # Expired portal returns empty
    assert th.probe_teletalk_portal("bpsc.teletalk.com.bd") == []
    # Unreachable portal returns empty cleanly
    assert th.probe_teletalk_portal("oldagency.teletalk.com.bd") == []

    # Full harvest: first pass ingests, second pass merges
    res1 = th.harvest_teletalk(max_hosts=10)
    assert res1["discovered"] == 3
    assert res1["probed"] == 3
    assert res1["ingested"] == 1
    assert len(res1["new_ids"]) == 1

    res2 = th.harvest_teletalk(max_hosts=10)
    assert res2["ingested"] == 0
    assert res2["merged"] == 1


# ---------------------------------------------------------------------------
# 6. Bandit poller fast floor & sort_due_sources
# ---------------------------------------------------------------------------


def test_bandit_poller_fast_floor_and_sort_due_sources():
    bp = _mods().bandit_poller

    assert bp.is_fast_source("ats") is True
    assert bp.is_fast_source("telegram_channel") is True
    assert bp.is_fast_source("rss") is True
    assert bp.is_fast_source("ai_page", {"provider": "json_feed"}) is True
    assert bp.is_fast_source("ai_page") is False
    assert bp.is_fast_source("sitemap") is False
    assert bp.is_fast_source("html_jsonld") is False

    assert bp.min_interval_for(60, fast=True) == 3
    assert bp.min_interval_for(60, fast=False) == 15
    assert bp.min_interval_for(15, fast=False) == 5

    ts = int(datetime(2027, 1, 3, 12, 0, tzinfo=_mods().DH).timestamp())
    fast_cfg: dict = {}
    slow_cfg: dict = {}
    for _ in range(15):
        fast_cfg = bp.record_outcome(
            fast_cfg, new_jobs=2, base_interval_min=30, current_ts=ts, fast=True
        )
        slow_cfg = bp.record_outcome(
            slow_cfg, new_jobs=2, base_interval_min=30, current_ts=ts, fast=False
        )
    fast_intervals = sorted(
        bp.record_outcome(
            fast_cfg, new_jobs=2, base_interval_min=30, current_ts=ts, fast=True
        )["_bandit"]["interval_min"]
        for _ in range(15)
    )
    slow_intervals = sorted(
        bp.record_outcome(
            slow_cfg, new_jobs=2, base_interval_min=30, current_ts=ts, fast=False
        )["_bandit"]["interval_min"]
        for _ in range(15)
    )
    assert fast_intervals[0] == 3
    assert slow_intervals[0] >= 5

    # sort_due_sources filters future next_due, orders oldest first (never-checked=0 first), caps [:limit]
    sources = [
        SimpleNamespace(name="not_due", interval_min=60, checked=ts - 10, config={"_bandit": {"next_due": ts + 500}}),
        SimpleNamespace(name="due_newer", interval_min=60, checked=ts - 4000, config={"_bandit": {"next_due": ts - 100}}),
        SimpleNamespace(name="never_checked", interval_min=60, checked=None, config={}),
        SimpleNamespace(name="due_oldest", interval_min=60, checked=ts - 9000, config={"_bandit": {"next_due": ts - 800}}),
        SimpleNamespace(name="due_mid", interval_min=60, checked=ts - 5000, config={"_bandit": {"next_due": ts - 300}}),
        SimpleNamespace(name="due_extra", interval_min=60, checked=ts - 4000, config={"_bandit": {"next_due": ts - 50}}),
    ]
    picked = bp.sort_due_sources(sources, current_ts=ts, limit=4)
    assert [s.name for s in picked] == ["never_checked", "due_oldest", "due_mid", "due_newer"]


# ---------------------------------------------------------------------------
# 7. Crawler CLI run-once execution & 10-failure auto-retire
# ---------------------------------------------------------------------------


def test_crawler_cli_run_once_and_10_failure_auto_retire(monkeypatch, capsys):
    m = _mods()
    d_future = _future_day(25)

    with m.db.Session.begin() as s:
        s.add(
            m.db.Source(
                name="Healthy ATS",
                kind="ats",
                url="https://boards.greenhouse.io/healthy",
                sector="private",
                interval_min=30,
                config={"provider": "greenhouse", "board_token": "healthy"},
                custom=True,
                enabled=True,
                created_by="catalog",
            )
        )
        s.add(
            m.db.Source(
                name="Broken ATS",
                kind="ats",
                url="https://boards.greenhouse.io/broken",
                sector="private",
                interval_min=30,
                config={"provider": "greenhouse", "board_token": "broken"},
                custom=True,
                enabled=True,
                created_by="catalog",
            )
        )

    def fake_fetch_custom(client, src_payload, db=None):
        if src_payload["name"] == "Broken ATS":
            raise httpx.ConnectError("dead host")
        row = m.structured_jobs.record(
            "Healthy ATS",
            "private",
            "https://boards.greenhouse.io/healthy/jobs/1",
            "Remote Platform Engineer",
            "HealthyCo",
            d_future,
            location="Remote - Bangladesh",
            info="Python + PostgreSQL",
        )
        row["scope"] = "public"
        row["owner_id"] = None
        row["trust_tier"] = "official"
        return [row], []

    match_calls = []
    monkeypatch.setattr(m.dynamic_sources, "fetch_custom_source", fake_fetch_custom)
    monkeypatch.setattr(m.worker, "match_all", lambda: match_calls.append(1))
    monkeypatch.setattr(
        m.teletalk_harvester,
        "harvest_teletalk",
        lambda max_hosts=25: {
            "discovered": 2,
            "probed": 2,
            "ingested": 0,
            "merged": 0,
            "new_ids": [],
        },
    )
    try:
        from app import liveness as liveness_mod

        monkeypatch.setattr(
            liveness_mod,
            "check_open_jobs",
            lambda max_urls=60: {"checked": 1, "alive": 1, "dead": 0, "stale": 0},
        )
    except ImportError:
        pass

    # First run: Healthy ATS ingests 1 job, Broken ATS fails (streak=1, still enabled)
    summary = m.crawler_cli.run_crawl(
        group="ats,teletalk,liveness", max_boards=10, workers=2, sync_catalog=False
    )
    assert summary["ok"] is True
    assert summary["boards_checked"] == 2
    assert summary["boards_failed"] == 1
    assert summary["jobs_ingested"] == 1
    assert summary["matched_ran"] is True
    assert summary["retired_boards"] == []
    assert summary["teletalk"]["discovered"] == 2
    assert "liveness" in summary
    assert len(match_calls) == 1

    with m.db.Session() as s:
        healthy = s.get(m.db.Source, "Healthy ATS")
        broken = s.get(m.db.Source, "Broken ATS")
        assert healthy.enabled is True
        assert healthy.config["_bandit"]["_fail_streak"] == 0
        assert broken.enabled is True
        assert broken.config["_bandit"]["_fail_streak"] == 1

    # Simulate 9 more consecutive failures on Broken ATS -> auto-retires on #10 without deleting row
    for attempt in range(2, 11):
        with m.db.Session.begin() as s:
            broken = s.get(m.db.Source, "Broken ATS")
            cfg = dict(broken.config)
            cfg["_bandit"] = dict(cfg["_bandit"], next_due=0)
            broken.config = cfg
        res = m.crawler_cli.run_crawl(
            group="ats", max_boards=10, workers=2, sync_catalog=False
        )
        with m.db.Session() as s:
            broken = s.get(m.db.Source, "Broken ATS")
            assert broken is not None
            assert broken.config["_bandit"]["_fail_streak"] == attempt
            if attempt < 10:
                assert broken.enabled is True
                assert res["retired_boards"] == []
            else:
                assert broken.enabled is False
                assert res["retired_boards"] == ["Broken ATS"]

    # CLI entrypoint prints valid JSON summary without leaking DATABASE_URL
    monkeypatch.setattr(m.dynamic_sources, "sync_board_catalog", lambda db=None: 0)
    rc = m.crawler_cli.main(["--group", "ats", "--max-boards", "5", "--workers", "2"])
    assert rc == 0
    out = capsys.readouterr().out
    parsed = json.loads(out)
    assert parsed["ok"] is True
    assert "sqlite" not in out and "DATABASE_URL" not in out


# ---------------------------------------------------------------------------
# 8. Security & Code-Review Regression Tests
# ---------------------------------------------------------------------------


def test_review_regressions_scam_ssrf_tokens_bandit_and_teletalk(monkeypatch, tmp_path):
    m = _mods()
    sj, ds, bp, th = (
        m.structured_jobs,
        m.dynamic_sources,
        m.bandit_poller,
        m.teletalk_harvester,
    )
    d_future = _future_day(20)

    # (a) validate_ats_token enforces exact per-provider rules
    assert sj.validate_ats_token("workday", "acme|wd3|External") == "acme|wd3|External"
    assert sj.validate_ats_token("json_feed", "Remotive") == "remotive"
    assert sj.validate_ats_token("greenhouse", "gitlab") == "gitlab"
    for prov, bad_tok in (
        ("workday", "acme|wd1"),
        ("workday", "acme|wd999|site"),
        ("greenhouse", "acme|wd1|site"),
        ("greenhouse", "bad..token"),
        ("json_feed", "other_feed"),
        ("unknown", "gitlab"),
    ):
        with pytest.raises(ValueError):
            sj.validate_ats_token(prov, bad_tok)

    # (b) fetch_custom_source drops scam-bait rows & private loopback job URLs
    def scam_and_loopback_handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            headers={"content-type": "application/json"},
            json={
                "jobs": [
                    {
                        "title": "Urgent Data Entry",
                        "absolute_url": "https://boards.greenhouse.io/bait/jobs/1",
                        "location": {"name": "Dhaka, Bangladesh"},
                        "content": "<p>Pay 500 tk registration fee via bKash personal to apply</p>",
                    },
                    {
                        "title": "Internal Loopback Role",
                        "absolute_url": "https://127.0.0.1/admin/job/2",
                        "location": {"name": "Dhaka, Bangladesh"},
                        "content": "<p>Legit description</p>",
                    },
                    {
                        "title": "Verified Backend Engineer",
                        "absolute_url": "https://boards.greenhouse.io/bait/jobs/3",
                        "location": {"name": "Dhaka, Bangladesh"},
                        "content": f"<p>Python role. Deadline: {d_future}</p>",
                    },
                ]
            },
        )

    with httpx.Client(transport=httpx.MockTransport(scam_and_loopback_handler)) as client:
        rows, warns = ds.fetch_custom_source(
            client,
            {
                "name": "Bait Board",
                "kind": "ats",
                "url": "https://boards.greenhouse.io/bait",
                "sector": "private",
                "config": {"provider": "greenhouse", "board_token": "bait"},
            },
        )
    assert [r["title"] for r in rows] == ["Verified Backend Engineer"]
    assert rows[0]["trust_tier"] == "official"
    assert any("scam" in w.lower() for w in warns)

    # (c) sync_board_catalog skips names containing /, \, or control chars
    bad_cat = tmp_path / "bad_catalog.json"
    bad_cat.write_text(
        json.dumps(
            [
                {"name": "Slash / Name", "kind": "rss", "url": "https://example.org/rss", "sector": "private", "interval_min": 60, "config": {}},
                {"name": "Back\\Slash", "kind": "rss", "url": "https://example.org/rss2", "sector": "private", "interval_min": 60, "config": {}},
                {"name": "Ctrl\nName", "kind": "rss", "url": "https://example.org/rss3", "sector": "private", "interval_min": 60, "config": {}},
                {"name": "Clean Board", "kind": "rss", "url": "https://example.org/rss4", "sector": "private", "interval_min": 60, "config": {}},
            ]
        ),
        encoding="utf-8",
    )
    with m.db.Session.begin() as s:
        assert ds.sync_board_catalog(s, catalog_path=bad_cat) == 1
        assert s.get(m.db.Source, "Clean Board") is not None
        assert s.get(m.db.Source, "Slash / Name") is None

    # (d) bandit_poller.record_outcome tracks _fail_streak on failed=True and resets on failed=False
    ts = int(datetime(2027, 1, 3, 12, 0, tzinfo=m.DH).timestamp())
    cfg = bp.record_outcome({}, new_jobs=0, base_interval_min=30, current_ts=ts, failed=True)
    assert cfg["_bandit"]["_fail_streak"] == 1
    cfg = bp.record_outcome(cfg, new_jobs=0, base_interval_min=30, current_ts=ts, failed=True)
    assert cfg["_bandit"]["_fail_streak"] == 2
    cfg = bp.record_outcome(cfg, new_jobs=1, base_interval_min=30, current_ts=ts, failed=False)
    assert cfg["_bandit"]["_fail_streak"] == 0

    # (e) probe_teletalk_portal rejects off-domain redirects & avoids blind "official" on 3rd-party links
    tt_html = (
        f"<html><head><title>DPE | Powered By Teletalk</title></head><body>"
        f'<a href="https://portal.example.com/notice.pdf">DPE Circular 2027</a>'
        f" Last date of application: {d_future}</body></html>"
    )
    monkeypatch.setattr(
        m.net_guard,
        "safe_fetch",
        lambda client, url, **kw: ("https://evil.example.com/phish", tt_html.encode(), "text/html"),
    )
    assert th.probe_teletalk_portal("dpe.teletalk.com.bd") == []

    monkeypatch.setattr(
        m.net_guard,
        "safe_fetch",
        lambda client, url, **kw: ("https://dpe.teletalk.com.bd/", tt_html.encode(), "text/html"),
    )
    third_party_rows = th.probe_teletalk_portal("dpe.teletalk.com.bd")
    assert len(third_party_rows) == 1
    assert third_party_rows[0]["trust_tier"] == "portal"

    # (f) html_jsonld on *.teletalk.com.bd routes through parse_teletalk_html
    bitac_html = (
        f"<html><head><title>BITAC | Powered By Teletalk</title></head><body>"
        f'<a href="/bitac_2027.pdf">BITAC Circular 2027</a>'
        f" Last date of application: {d_future}</body></html>"
    )
    monkeypatch.setattr(
        m.net_guard,
        "safe_fetch",
        lambda client, url, **kw: ("https://bitac.teletalk.com.bd/", bitac_html.encode(), "text/html"),
    )
    routed_rows, _ = ds.fetch_custom_source(
        None,
        {
            "name": "BITAC Teletalk Portal",
            "kind": "html_jsonld",
            "url": "https://bitac.teletalk.com.bd/",
            "sector": "govt",
            "config": {"org": "BITAC"},
        },
    )
    assert len(routed_rows) == 1
    assert routed_rows[0]["url"] == "https://bitac.teletalk.com.bd/bitac_2027.pdf"
    assert routed_rows[0]["origin_kind"] == "teletalk_harvest"
    assert routed_rows[0]["trust_tier"] == "official"


def test_bdjobs_official_and_unjobs_bd_adapters():
    from app import sources

    d_future = _future_day(20)
    d_past = _past_day(5)

    def handler(req: httpx.Request) -> httpx.Response:
        if "api.bdjobs.com" in str(req.url):
            return httpx.Response(
                200,
                headers={"content-type": "application/json"},
                json={
                    "statuscode": "1",
                    "data": [
                        {
                            "Jobid": "1573132",
                            "jobTitle": "Software Engineer (Python)",
                            "companyName": "Dhaka Fintech Ltd.",
                            "deadlineDB": f"{d_future}T00:00:00Z",
                            "eduRec": "<ul><li>B.Sc in CSE</li></ul>",
                            "experience": "1 to 2 years",
                            "location": "Dhaka",
                        },
                        {
                            "Jobid": "1573133",
                            "jobTitle": "Assistant Programmer",
                            "companyName": "Directorate of ICT",
                            "deadlineDB": f"{d_future}T00:00:00Z",
                            "eduRec": "B.Sc in CSE",
                            "experience": "0 years",
                            "location": "Dhaka",
                        },
                        {
                            "Jobid": "1573134",
                            "jobTitle": "Expired Role",
                            "companyName": "Old Co",
                            "deadlineDB": f"{d_past}T00:00:00Z",
                            "location": "Dhaka",
                        },
                    ],
                    "premiumData": [
                        {
                            "Jobid": "1573132",
                            "jobTitle": "Software Engineer (Python)",
                            "companyName": "Dhaka Fintech Ltd.",
                            "deadlineDB": f"{d_future}T00:00:00Z",
                            "location": "Dhaka",
                        },
                        {
                            "Jobid": "1573135",
                            "jobTitle": "Software Engineer (Python)",
                            "companyName": "Dhaka Fintech Ltd.",
                            "deadlineDB": f"{d_future}T00:00:00Z",
                            "location": "Chattogram",
                        },
                    ],
                },
            )
        if "unjobs.org" in str(req.url):
            return httpx.Response(
                200,
                headers={"content-type": "text/html"},
                text=(
                    '<div class="job"><a class="jtitle" href="https://unjobs.org/vacancies/999">'
                    "Programme Officer, Dhaka</a><br/>UNICEF Bangladesh<br/>Updated: 2027-01-01</div>"
                ),
            )
        return httpx.Response(404)

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        bd_rows = list(
            sources.bdjobs_official(client, sources.BDJOBS_API, pages=1)
        )
        un_rows = list(sources.unjobs_bd(client, sources.UNJOBS_BD))

    # 3 valid unique IDs (expired skipped, duplicate Jobid 1573132 deduped, 1573135 gets unique record id)
    assert len(bd_rows) == 3
    assert len({r["id"] for r in bd_rows}) == 3
    assert bd_rows[0]["url"] == "https://bdjobs.com/h/details/1573132"
    assert "B.Sc in CSE" in bd_rows[0]["info"] and "<ul>" not in bd_rows[0]["info"]
    assert bd_rows[0]["sector"] == "private"
    assert bd_rows[1]["sector"] == "govt"

    assert len(un_rows) == 1
    assert un_rows[0]["org"] == "UNICEF Bangladesh"
    assert un_rows[0]["location"] == "Bangladesh"

    # Dedicated Textile & RMG feed deduplicates across keywords & matching group works
    from app import matching

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        tx_rows = list(
            sources.bdjobs_textile_rmg(client, sources.BDJOBS_API, pages_per_kw=1)
        )
    assert len(tx_rows) == 3
    assert all(r["source"] == "BDJobs · Textile & RMG" for r in tx_rows)
    assert matching.subject_match("asst merchandiser knit garments", "Textile / RMG")
    assert matching.subject_match("টেক্সটাইল ইঞ্জিনিয়ার ডাইং", "Textile / RMG")

    # All-sectors BDJobs fetcher + cached job_categories()
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        sec_rows = list(
            sources.bdjobs_all_sectors(
                client, sources.BDJOBS_API, keywords=("software", "bank")
            )
        )
    assert len(sec_rows) == 3
    assert all(r["source"] == "BDJobs · Sectors" for r in sec_rows)
    cats = matching.job_categories(
        "Software Engineer (Python)", "Dhaka Fintech", "B.Sc in CSE", "BDJobs · Sectors"
    )
    assert "CSE / IT" in cats


def test_bangladesh_cse_feed_sweeps_pages_and_filters_non_technical_roles():
    from app import matching, sources

    pages = []

    def handler(req):
        assert req.url.params["category"] == "8"
        page = int(req.url.params["pg"])
        pages.append(page)
        role = {
            "Jobid": str(page),
            "jobTitle": "Backend Engineer",
            "companyName": "Acme",
            "deadlineDB": _future_day(10),
            "location": "Dhaka",
            "Cat_id": 8,
        }
        return httpx.Response(
            200,
            json={"data": [role], "premiumData": [role], "common": {"totalpages": 8}},
        )

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        url, feed = sources.FEEDS[sources.BDJOBS_IT]
        cursor = {}
        rows = list(feed(client, url, cursor=cursor))
        assert len(rows) == 6 and pages == [1, 2, 3, 4, 5, 6]
        assert all(r["source"] == sources.BDJOBS_IT for r in rows)
        list(feed(client, url, cursor=cursor))
        assert pages[6:] == [1, 6, 7, 8] and cursor["next_page"] == 2
    for title in [
        "Frontend Engineer",
        "SQA",
        "Junior QA Tester",
        "ডেভেলপার",
        "Site Reliability Engineer",
        "AI Engineer",
    ]:
        assert "CSE / IT" in matching.job_categories(title)
    for title in [
        "Marketing Executive",
        "Sales Executive – Software",
        "HR Manager",
        "Customer Care Intern",
        "QA Engineer - Garments",
    ]:
        assert "CSE / IT" not in matching.job_categories(
            title, "Software IT Ltd.", "", sources.BDJOBS_IT
        )


def test_bd_career_pages_deadlines_geo_and_safe_links():
    sj = _mods().structured_jobs
    future = _future_day(12)

    def handler(req):
        if req.url.host == "company.easy.jobs":
            job = {
                "slug": "engineer",
                "title": "CSE Engineer",
                "expire_at": future,
                "address": {"city": {"name": "Dhaka"}},
            }
            return httpx.Response(
                200,
                json={
                    "data": {
                        "company": {"name": "Team"},
                        "jobs": [
                            job,
                            {**job, "expire_at": _past_day(3)},
                            {**job, "slug": "https://invalid.org"},
                            {**job, "address": {"city": {"name": "Berlin"}}},
                        ],
                    }
                },
            )
        if req.url.host == "company.hire.trakstar.com":
            return httpx.Response(
                200,
                headers={"content-type": "text/html"},
                text="""
                <a href="/jobs/ab1/"><h3 class="js-job-list-opening-name">Platform Engineer</h3>
                <div class="js-job-list-opening-loc">Dhaka, Bangladesh</div></a>
                <a href="//evil.example/jobs/x"><h3 class="js-job-list-opening-name">Wrong</h3></a>""",
            )
        assert req.url.host == "api.smartrecruiters.com"
        old = {
            "location": {"country": "bd"},
            "id": "101",
            "name": "Backend Engineer",
            "releasedDate": _past_day(250),
        }
        return httpx.Response(
            200,
            json={"content": [old, {**old, "id": "102", "releasedDate": _past_day(4)}]},
        )

    with httpx.Client(transport=httpx.MockTransport(handler)) as client:

        def fetch(provider):
            rows, _ = sj.fetch_ats_jobs(
                client,
                provider,
                "company",
                source_name="Company",
                location_filter="Dhaka,Bangladesh",
                max_age_days=90,
            )
            assert len(rows) == 1
            return rows[0]

        easy = fetch("easyjobs")
        assert easy["deadline"] == future and easy["org"] == "Team"
        assert sj.detect_board(easy["url"])["provider"] == "easyjobs"
        trak = fetch("trakstar")
        assert trak["info"].startswith("Rolling ATS opening")
        assert sj.detect_board(trak["url"])["provider"] == "trakstar"
        assert fetch("smartrecruiters")["url"].endswith("/102")
        for prov in ("easyjobs", "trakstar"):
            with pytest.raises(ValueError):
                sj.validate_ats_token(prov, "host.invalid")


def test_tech_board_validity_is_not_a_deadline():
    from app import companion, worker

    sj = _mods().structured_jobs
    data = {
        "@type": "JobPosting",
        "title": "Senior SecOps Engineer",
        "url": "https://www.bdtechjobs.com/jobs/1",
        "validThrough": _future_day(50),
        "hiringOrganization": {"name": "Example"},
    }
    markup = '<script type="application/ld+json">' + json.dumps(data) + "</script>"
    row, = sj.extract_jsonld_jobs(markup, "https://www.bdtechjobs.com/", "BD Tech Jobs")
    job = SimpleNamespace(**row)
    assert "No deadline listed" in worker.job_text(job)
    assert not companion.auto_nudge_times(job)


def test_p0_atomic_claim_restart_fence_and_manual_pause():
    from concurrent.futures import ThreadPoolExecutor

    from app import crawl

    m = _mods()
    feeds = {"Board": ("https://example.org/jobs", lambda *_: [])}
    crawl.register_builtins(feeds)
    with ThreadPoolExecutor(4) as pool:
        claims = list(filter(None, pool.map(lambda _: crawl._claim("Board", False), range(4))))
    assert len(claims) == 1
    old = claims[0]
    with m.db.Session.begin() as tx:
        tx.get(m.db.Source, "Board").lease_until = m.db.now() - 1
    replacement = crawl._claim("Board", False)
    assert replacement.lease_token != old.lease_token
    assert crawl._finish(old, [], {}, {}, None) is None
    assert crawl._finish(replacement, [], {}, {}, None)["error"] is None
    assert not crawl.run(feeds=feeds)
    with m.db.Session.begin() as tx:
        tx.get(m.db.Source, "Board").enabled = False
    assert not crawl.run(feeds=feeds, force=True)


def test_p0_incomplete_scan_preserves_checkpoint_and_retries():
    from app import crawl, sources

    m = _mods()
    url = "https://example.org/posts"
    row = sources.record("Board", "private", url, "Chemist", "Lab", _future_day())
    def partial(*args):
        yield row
        raise httpx.ReadTimeout("lost page two")
    feeds = {"Board": (url, partial)}
    crawl.register_builtins(feeds)
    with m.db.Session.begin() as tx:
        s = tx.get(m.db.Source, "Board")
        s.config = {"_cursor": {"next_page": 8}, "_bandit": {"etag": "old"}}
    first = crawl.run(feeds=feeds)[0]
    assert first["new_ids"] == [row["id"]] and first["error"] == "ReadTimeout"
    assert not crawl.run(feeds=feeds)
    with m.db.Session.begin() as tx:
        s = tx.get(m.db.Source, "Board")
        b = s.config["_bandit"]
        assert b["next_due"] - s.checked == 60
        assert not s.success and not b["etag"] and s.config["_cursor"]["next_page"] == 8
        s.config = dict(s.config, _bandit=dict(b, next_due=0, _fail_streak=9))
    assert crawl.run(feeds=feeds)[0]["retired"]
    with m.db.Session.begin() as tx:
        s = tx.get(m.db.Source, "Board")
        assert not s.enabled and s.resume_at
        s.resume_at = m.db.now() - 1
        s.config = dict(s.config, _bandit=dict(s.config["_bandit"], next_due=0))
    result = crawl.run(feeds={"Board": (url, lambda *_: [row])})[0]
    assert not result["new_ids"] and not result["error"]
    with m.db.Session() as tx:
        s = tx.get(m.db.Source, "Board")
        assert s.enabled and s.success and not s.config["_bandit"]["_fail_streak"]


def test_p0_circular_preserves_roles_and_distinct_ats_requisitions():
    from sqlalchemy import select

    from app import crawl, sources

    m = _mods()
    url = "https://agency.gov.bd/circular.pdf"
    day = _future_day()
    rows = [
        sources.record("Agency", "govt", url, t, "DU", day)
        for t in ("Lecturer History", "Lecturer Physics", "Lecturer Pharmacy")
    ]
    rows += [
        sources.record("Agency", "govt", f"https://agency.gov.bd/apply?jobId={id_}", "Officer", "DU", day)
        for id_ in (1, 2)
    ]
    other = sources.record("Portal", "govt", "https://portal.example/42",
                           "Lecturer History", "Dhaka University", day)
    feeds = {"Agency": (url, lambda *_: rows), "Portal": (other["url"], lambda *_: [other])}
    results = crawl.run(feeds=feeds)
    assert len(crawl.new_ids(results)) == 5
    assert not any(r["error"] for r in results)
    assert not crawl.new_ids(crawl.run(feeds=feeds, force=True))
    with m.db.Session() as tx:
        all_jobs = list(tx.scalars(select(m.db.Job)))
        assert len(all_jobs) == 5
        assert next(j for j in all_jobs if j.title == "Lecturer History").also_seen_on


def test_p0_bdjobs_head_and_overlapping_sweep():
    from app import sources

    pages = []
    def handler(req):
        pg = int(req.url.params["pg"])
        pages.append(pg)
        return httpx.Response(200, json={
            "common": {"totalpages": 8},
            "data": [{"Jobid": str(pg), "companyName": "Hospital", "jobTitle": "Nurse",
                      "deadlineDB": _future_day() + "T00:00:00Z"}],
        })

    cursor = {}
    with httpx.Client(transport=httpx.MockTransport(handler)) as client:
        for expected in (4, 6, 2):
            jobs = list(sources.bdjobs_official(client, sources.BDJOBS_API, pages=4, cursor=cursor))
            assert len(jobs) == 4 and cursor["next_page"] == expected
    assert pages == [1, 2, 3, 4, 1, 4, 5, 6, 1, 6, 7, 8]


def test_p0_all_group_includes_every_builtin_and_recovers_alerts(monkeypatch):
    from app import sources

    m = _mods()
    row = sources.record("Arts", "private", "https://example.org/18",
                         "Sculptor", "Studio", _future_day())
    monkeypatch.setattr(m.worker, "FEEDS", {"Arts": (row["url"], lambda *_: [row])})
    monkeypatch.setattr(m.teletalk_harvester, "harvest_teletalk", lambda **kwargs: {})
    from app import liveness
    monkeypatch.setattr(liveness, "check_open_jobs", lambda **kwargs: {})
    calls = []
    monkeypatch.setattr(m.worker, "match_all", lambda: calls.append(1))
    assert m.crawler_cli.run_crawl(group="all", sync_catalog=False)["jobs_ingested"] == 1
    assert m.crawler_cli.run_crawl(group="bd", sync_catalog=False)["boards_checked"] == 0
    assert len(calls) == 2


def test_p0_bilingual_government_post_prefers_official_url():
    from app import sources

    m = _mods()
    day = _future_day()
    bulletin = sources.record(
        "BD Govt Job", "govt", "https://bdgovtjob.net/bitac-job-circular/",
        "এসিস্ট্যান্ট প্রোগ্রামার", "বাংলাদেশ শিল্প কারিগরি সহায়তা কেন্দ্র", day, grade=9,
    )
    official = sources.record(
        "BITAC · Teletalk", "govt", "https://bitac.teletalk.com.bd/notice/",
        "Assistant Programmer", "BITAC", day, grade=9,
    )
    with m.db.Session.begin() as tx:
        ids, merged = m.dedup.upsert_batch(tx, [bulletin, official])
        assert len(ids) == merged == 1
        tx.flush()
        job = tx.get(m.db.Job, ids[0])
        assert job.url == official["url"]
        assert job.also_seen_on[0]["url"] == bulletin["url"]


def test_p0_independent_hosts_persist_before_slow_board_finishes():
    import threading

    from app import crawl, sources

    m = _mods()
    barrier = threading.Barrier(2, timeout=5)
    row = sources.record("Fast", "private", "https://one.example/1", "Farmer", "Orchard", _future_day())
    def fast(*_):
        barrier.wait()
        return [row]

    def slow(*_):
        barrier.wait()
        for _ in range(100):
            with m.db.Session() as tx:
                if tx.get(m.db.Job, row["id"]):
                    return []
            threading.Event().wait(0.03)
        raise RuntimeError("Faster source waited for the slow host")

    result = crawl.run(feeds={"Fast": (row["url"], fast), "Slow": ("https://two.example/jobs", slow)})
    assert len(result) == 2 and not any(r["error"] for r in result)


def test_p0_next_poll_finds_new_non_it_role_without_duplicate_notice(monkeypatch):
    from sqlalchemy import select

    from app import crawl, sources

    m = _mods()
    clock = [m.db.now()]
    monkeypatch.setattr(crawl, "now", lambda: clock[0])
    url = "https://example.org/careers"
    jobs = [sources.record("Campus", "private", url + "/1", "Lecturer in History",
                           "College", _future_day())]
    feeds = {"Campus": (url, lambda *_: jobs)}
    with m.db.Session.begin() as tx:
        tx.add(m.db.User(
            name="Test", email="education@example.invalid", password="disabled",
            profile={"sector": "all", "subjects": ["Education"], "grade": 0,
                         "location": "", "keywords": [], "alerts": True},
        ))
    assert len(crawl.new_ids(crawl.run(feeds=feeds))) == 1
    m.worker.match_all()
    jobs.append(sources.record("Campus", "private", url + "/2", "Lecturer in Music",
                               "College", _future_day()))
    assert not crawl.run(feeds=feeds)
    clock[0] += 86400
    assert crawl.new_ids(crawl.run(feeds=feeds)) == [jobs[-1]["id"]]
    m.worker.match_all()
    m.worker.match_all()
    with m.db.Session() as tx:
        alerts = list(tx.scalars(select(m.db.Notice.job_id).where(m.db.Notice.kind == "match")))
        assert sorted(alerts) == sorted(j["id"] for j in jobs)
