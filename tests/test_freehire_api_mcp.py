"""Offline tests for Pillars 1 (rolling micro-batch), 3 (Facets, Liveness, Hybrid RRF), and 4 (Public API v1, Hosted MCP, Board Submit)."""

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
                Path(_STANDALONE_TMP.name) / "freehire_api_mcp.db"
            )
            os.environ["WORKERS"] = "0"
            os.environ["PUBLIC_URL"] = HOST
        from app import (
            bandit_poller,
            db,
            dedup,
            dynamic_sources,
            facets,
            live_bus,
            liveness,
            main,
            net_guard,
            public_api,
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
            facets=facets,
            live_bus=live_bus,
            liveness=liveness,
            main=main,
            net_guard=net_guard,
            public_api=public_api,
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
    m.vector_rag.clear_query_cache()
    for k in (
        "JOB_AI_PROVIDER",
        "JOB_AI_URL",
        "JOB_AI_KEY",
        "JOB_AI_MODEL",
        "JOB_EMBED_URL",
        "JOB_EMBED_MODEL",
        "CF_AIG_TOKEN",
    ):
        monkeypatch.delenv(k, raising=False)
    monkeypatch.setenv("JOB_AI_PROVIDER", "off")


def make_client(with_csrf: bool = True):
    return TestClient(
        _mods().main.app, base_url=HOST, headers=HEADER if with_csrf else {}
    )


def signup(c, email, name="Test User", password="test-only-passphrase"):
    r = c.post(
        "/api/auth/signup",
        json={"name": name, "email": email, "password": password},
    )
    assert r.status_code == 200, r.text
    return c.get("/api/state").json()["user"]["id"]


def future_day(days=15) -> str:
    return (datetime.now(_mods().DH).date() + timedelta(days=days)).isoformat()


def unit_vec(idx: int, idx2: int | None = None, w2: float = 0.25) -> list[float]:
    arr = np.zeros(_mods().vector_rag.EMBED_DIM, dtype=np.float32)
    arr[idx] = 1.0
    if idx2 is not None:
        arr[idx2] = w2
    arr /= float(np.linalg.norm(arr))
    return [round(float(x), 6) for x in arr.tolist()]


def seed_job(
    jid: str,
    title: str,
    org: str = "Acme BD",
    *,
    sector: str = "private",
    location: str = "Dhaka",
    info: str = "",
    url: str = "https://careers.example.org/jobs/1",
    source: str = "Test Source",
    deadline: str | None = None,
    scope: str = "public",
    owner_id: int | None = None,
    work_mode: str = "",
    seniority: str = "",
    salary_text: str = "",
    liveness_state: str = "active",
    first_seen: int | None = None,
    last_verified: int | None = None,
    repost_count: int = 0,
    raw_excerpt: str = "",
    quote: str = "",
):
    m = _mods()
    ts = m.db.now()
    with m.db.Session.begin() as tx:
        j = m.db.Job(
            id=jid,
            title=title,
            org=org,
            sector=sector,
            source=source,
            url=url,
            location=location,
            info=info,
            deadline=deadline or future_day(20),
            scope=scope,
            owner_id=owner_id,
            work_mode=work_mode,
            seniority=seniority,
            salary_text=salary_text,
            liveness=liveness_state,
            first_seen=first_seen if first_seen is not None else ts,
            last_seen=ts,
            last_verified=last_verified,
            repost_count=repost_count,
            raw_excerpt=raw_excerpt,
        )
        tx.add(j)
        if quote:
            tx.add(
                m.db.Analysis(
                    job_id=jid,
                    pdf={"status": "evidence", "quote": quote},
                    checked=ts,
                )
            )


# ---------------------------------------------------------------------------
# 1. Facets extraction (Bangla + English), backfill, repost tracking, migration
# ---------------------------------------------------------------------------


def test_facets_bilingual_extraction_and_backfill():
    m = _mods()

    f1 = m.facets.extract_facets(
        "Senior Backend Engineer (Remote)",
        info="Salary: BDT 50,000–60,000 per month",
        location="Dhaka / Work from Home",
    )
    assert f1["work_mode"] == "remote"
    assert f1["seniority"] == "senior"
    assert "50,000" in f1["salary_text"] and "60,000" in f1["salary_text"]
    assert f1["salary_text"].startswith("BDT")

    f2 = m.facets.extract_facets(
        "জুনিয়র অফিসার (হাইব্রিড)",
        info="ফ্রেশার বা অভিজ্ঞতা ছাড়াই আবেদন করুন। বেতন: ৳ ৫০,০০০",
        location="ঢাকা",
    )
    assert f2["work_mode"] == "hybrid"
    assert f2["seniority"] == "fresher"
    assert "৫০,০০০" in f2["salary_text"]

    f3 = m.facets.extract_facets(
        "সফটওয়্যার ইঞ্জিনিয়ার",
        info="বাসা থেকে কাজ করার সুযোগ। অভিজ্ঞতা ছাড়াই সদ্য স্নাতক আবেদন করতে পারবেন।",
        location="রিমোট",
    )
    assert f3["work_mode"] == "remote"
    assert f3["seniority"] == "fresher"

    f4 = m.facets.extract_facets(
        "Staff Cloud Engineer",
        info="Compensation $80k-$110k/yr",
        location="Anywhere",
    )
    assert f4["seniority"] == "senior"
    assert "$80k" in f4["salary_text"] and "$110k" in f4["salary_text"]

    f5 = m.facets.extract_facets(
        "UI/UX ইন্টার্নি",
        info="Paid internship Tk 40,000",
        location="ঢাকায় অফিস",
    )
    assert f5["work_mode"] == "onsite"
    assert f5["seniority"] == "intern"
    assert f5["salary_text"] == "Tk 40,000"

    f6 = m.facets.extract_facets(
        "Mid-Level Python Developer",
        info="Compensation USD 3,000/mo",
        location="Remote",
    )
    assert f6["work_mode"] == "remote"
    assert f6["seniority"] == "mid"
    assert f6["salary_text"] == "USD 3,000/mo"

    # Must NOT extract small application fees as salary or hallucinate seniority
    f_fee = m.facets.extract_facets(
        "Office Assistant",
        info="Application fee BDT 500 via Teletalk. আবেদন ফি ২০০ টাকা।",
        location="Dhaka",
    )
    assert f_fee["salary_text"] == ""
    assert f_fee["seniority"] == ""
    assert f_fee["work_mode"] == ""

    # Backfill open jobs with empty facets
    seed_job(
        "bf-open-1",
        "Fresher Python Developer (Remote)",
        info="Salary: BDT 50,000–60,000",
    )
    seed_job(
        "bf-closed-1",
        "Senior Remote Architect",
        deadline="2020-01-01",
    )
    updated = m.facets.backfill_facets()
    assert updated == 1
    with m.db.Session() as db:
        j1 = db.get(m.db.Job, "bf-open-1")
        j2 = db.get(m.db.Job, "bf-closed-1")
        assert j1.work_mode == "remote"
        assert j1.seniority == "fresher"
        assert "50,000" in j1.salary_text
        assert j2.work_mode == ""

    # Explicit required experience must override Junior/Trainee titles (no false fresher)
    assert m.facets.extract_facets(
        "Junior Graphics Designer (Executive)",
        info="Mandatory · 2 to 5 years",
    )["seniority"] == "mid"
    assert m.facets.extract_facets(
        "Junior Executive / Executive - Legal Affairs",
        info="Bachelor of Law (LLB) · 1 to 3 years",
    )["seniority"] == "mid"
    assert m.facets.extract_facets(
        "Jr. Executive - Field Sales",
        info="Age at least 20 years. 1–3 years of field sales experience",
    )["seniority"] == "mid"

    # Non-tech "Support Staff" is not Silicon Valley "Staff Engineer"; BDJobs NA = fresher
    assert m.facets.extract_facets(
        "Office Support Staff (OSS)",
        info="Minimum 8th grade pass · NA",
    )["seniority"] == "fresher"
    assert m.facets.extract_facets(
        "Medical Promotion Officer",
        info="Graduate in any discipline · NA",
    )["seniority"] == "fresher"
    assert m.facets.extract_facets(
        "Mathematics Professors (Part-Time)",
        info="NA",
    )["seniority"] == "senior"
    assert m.facets.extract_facets(
        "Jr. Executive - HR & Admin",
        info="0 to 1 years",
    )["seniority"] == "fresher"
    assert m.facets.extract_facets(
        "Ongoing All Bank Job Circular 2027",
        info="Home About BCS Bank Admission Internship Circular Result",
    )["seniority"] == ""
    assert m.facets.extract_facets(
        "Software Engineer",
        info="Tk. 15000 - 30000 (Monthly)",
    )["salary_text"] == "Tk 15000–30000/mo"

    # recompute=True fixes previously mistagged fresher rows
    seed_job(
        "bf-mistag-1",
        "Junior Marketing Executive",
        info="2 to 4 years",
        seniority="fresher",
    )
    assert m.facets.backfill_facets(recompute=True) >= 1
    with m.db.Session() as db:
        assert db.get(m.db.Job, "bf-mistag-1").seniority == "mid"

    # BDJobs official API maps WorkPlace, JobType, Salary, and NA experience cleanly
    class _FakeResp:
        def raise_for_status(self):
            pass

        def json(self):
            return {
                "data": [
                    {
                        "Jobid": "999001",
                        "jobTitle": "Software Intern",
                        "companyName": "Dhaka Tech Ltd",
                        "deadlineDB": future_day(10),
                        "location": "Dhaka",
                        "experience": "NA",
                        "WorkPlace": "Office,Home",
                        "JobType": "Intern",
                        "Salary": "Tk. 15000 - 25000 (Monthly)",
                    }
                ]
            }

    class _FakeClient:
        def get(self, *args, **kwargs):
            return _FakeResp()

    from app import sources as _sources

    bd_rows = list(_sources.bdjobs_official(_FakeClient(), _sources.BDJOBS_API, pages=1))
    assert len(bd_rows) == 1
    assert bd_rows[0]["work_mode"] == "hybrid"
    assert bd_rows[0]["seniority"] == "intern"
    assert "No experience required" in bd_rows[0]["info"]
    assert m.facets.extract_facets(bd_rows[0]["title"], info=bd_rows[0]["info"])["salary_text"] == "Tk 15000–25000/mo"


def test_dedup_and_save_rows_tag_facets_and_track_repost_count():
    m = _mods()
    old_ts = m.db.now() - 20 * 86400
    d1 = future_day(10)
    d2 = future_day(25)

    row = m.record(
        "TechBoard",
        "private",
        "https://careers.example.org/jobs/repost-1",
        "Senior Data Engineer (Remote)",
        "DataCo",
        d1,
        location="Remote",
        info="BDT 90,000–120,000",
    )
    with m.db.Session.begin() as tx:
        job, is_new, _ = m.dedup.upsert_canonical_job(tx, row)
        assert is_new
        assert job.work_mode == "remote"
        assert job.seniority == "senior"
        assert "90,000" in job.salary_text
        job.first_seen = old_ts

    # Extend deadline after >14 days -> increments repost_count
    row_ext = dict(row, deadline=d2)
    with m.db.Session.begin() as tx:
        job2, is_new2, merged = m.dedup.upsert_canonical_job(tx, row_ext)
        assert not is_new2 and merged
        assert job2.repost_count == 1


def test_db_migrate_adds_new_job_columns_idempotently():
    m = _mods()
    with tempfile.TemporaryDirectory(ignore_cleanup_errors=True) as td:
        legacy_path = Path(td) / "legacy.db"
        con = sqlite3.connect(legacy_path)
        con.execute(
            "CREATE TABLE jobs (id VARCHAR PRIMARY KEY, title VARCHAR, org VARCHAR, "
            "sector VARCHAR, source VARCHAR, url VARCHAR, deadline VARCHAR)"
        )
        con.commit()
        con.close()

        from sqlalchemy import create_engine, inspect

        eng = create_engine(f"sqlite:///{legacy_path}")
        try:
            added1 = m.db.migrate(eng)
            for col in (
                "work_mode",
                "seniority",
                "salary_text",
                "liveness",
                "last_verified",
                "repost_count",
            ):
                assert col in added1["jobs"]
            cols = {c["name"] for c in inspect(eng).get_columns("jobs")}
            assert {"work_mode", "seniority", "salary_text", "liveness", "last_verified", "repost_count"} <= cols
            # Second call is a no-op
            added2 = m.db.migrate(eng)
            assert not added2.get("jobs")
        finally:
            eng.dispose()


# ---------------------------------------------------------------------------
# 2. Liveness & Ghost-job detection
# ---------------------------------------------------------------------------


def test_liveness_effective_states_and_check_open_jobs(monkeypatch):
    m = _mods()
    ts = m.db.now()

    # Unit checks for effective_liveness
    assert m.liveness.effective_liveness(
        SimpleNamespace(liveness="dead", first_seen=ts, repost_count=0, last_verified=ts),
        current_ts=ts,
    ) == "dead"
    assert m.liveness.effective_liveness(
        SimpleNamespace(liveness="active", first_seen=ts - 3600, repost_count=0, last_verified=None),
        current_ts=ts,
    ) == "fresh"
    assert m.liveness.effective_liveness(
        SimpleNamespace(
            liveness="active",
            first_seen=ts - 35 * 86400,
            repost_count=2,
            last_verified=ts - 3600,
        ),
        current_ts=ts,
    ) == "stale"
    assert m.liveness.effective_liveness(
        SimpleNamespace(
            liveness="active",
            first_seen=ts - 10 * 86400,
            repost_count=0,
            last_verified=ts - 3600,
        ),
        current_ts=ts,
    ) == "active"

    # Seed jobs to probe
    seed_job(
        "live-404",
        "Gone Role",
        url="https://careers.example.org/jobs/404",
        first_seen=ts - 5 * 86400,
    )
    seed_job(
        "live-closed-phrase",
        "Filled Role",
        url="https://careers.example.org/jobs/filled",
        first_seen=ts - 5 * 86400,
    )
    seed_job(
        "live-403",
        "WAF Protected Role",
        url="https://careers.example.org/jobs/403",
        first_seen=ts - 5 * 86400,
    )
    seed_job(
        "live-timeout",
        "Timeout Role",
        url="https://careers.example.org/jobs/timeout",
        first_seen=ts - 5 * 86400,
    )
    seed_job(
        "live-ok",
        "Healthy Role",
        url="https://careers.example.org/jobs/ok",
        first_seen=ts - 5 * 86400,
    )

    pool_during_fetch = []

    def fake_safe_fetch(_client, url, **_kwargs):
        pool_during_fetch.append(m.db.engine.pool.checkedout())
        req = httpx.Request("GET", url)
        if url.endswith("/404"):
            raise httpx.HTTPStatusError(
                "Not found", request=req, response=httpx.Response(404, request=req)
            )
        if url.endswith("/403"):
            raise httpx.HTTPStatusError(
                "Forbidden", request=req, response=httpx.Response(403, request=req)
            )
        if url.endswith("/timeout"):
            raise httpx.ReadTimeout("timed out", request=req)
        if url.endswith("/filled"):
            return url, b"<html><body>This position has been filled.</body></html>", "text/html"
        return url, b"<html><body><h1>Healthy Role</h1>Apply today!</body></html>", "text/html"

    monkeypatch.setattr(m.net_guard, "safe_fetch", fake_safe_fetch)

    summary = m.liveness.check_open_jobs(max_urls=20)
    assert summary["checked"] == 5
    assert summary["dead"] == 2
    assert summary["alive"] == 3
    # Zero DB connections held during network I/O
    assert pool_during_fetch and all(c == 0 for c in pool_during_fetch)

    with m.db.Session() as db:
        assert db.get(m.db.Job, "live-404").liveness == "dead"
        assert db.get(m.db.Job, "live-closed-phrase").liveness == "dead"
        assert db.get(m.db.Job, "live-403").liveness != "dead"
        assert db.get(m.db.Job, "live-timeout").liveness != "dead"
        assert db.get(m.db.Job, "live-ok").liveness == "active"
        assert db.get(m.db.Job, "live-ok").last_verified is not None

        open_ids = {j.id for j in m.worker.open_jobs(db)}
        assert "live-404" not in open_ids
        assert "live-closed-phrase" not in open_ids
        assert {"live-403", "live-timeout", "live-ok"} <= open_ids

    # Dead jobs are excluded from /api/state, /api/v1/jobs, and /api/v1/jobs/{id}
    c = make_client(with_csrf=False)
    state_ids = {j["id"] for j in c.get("/api/state").json()["jobs"]}
    assert "live-404" not in state_ids
    assert "live-ok" in state_ids

    v1_ids = {j["id"] for j in c.get("/api/v1/jobs").json()["data"]}
    assert "live-404" not in v1_ids
    assert "live-ok" in v1_ids
    assert c.get("/api/v1/jobs/live-404").status_code == 404

    # WAF-403 rotation: skipped jobs get non-NULL stale last_verified so next run rotates to unchecked NULL jobs
    seed_job(
        "live-rot-403",
        "WAF First",
        url="https://careers.example.org/jobs/403",
        first_seen=ts - 40 * 86400,
    )
    seed_job(
        "live-rot-ok",
        "Unchecked Second",
        url="https://careers.example.org/jobs/ok",
        first_seen=ts - 3 * 86400,
    )
    probed_urls: list[str] = []

    def tracking_fetch(_client, url, **_kwargs):
        probed_urls.append(url)
        return fake_safe_fetch(_client, url)

    monkeypatch.setattr(m.net_guard, "safe_fetch", tracking_fetch)
    m.liveness.check_open_jobs(max_urls=1)
    m.liveness.check_open_jobs(max_urls=1)
    assert probed_urls == [
        "https://careers.example.org/jobs/403",
        "https://careers.example.org/jobs/ok",
    ]
    with m.db.Session() as db:
        waf_job = db.get(m.db.Job, "live-rot-403")
        assert waf_job.last_verified is not None
        assert m.liveness.effective_liveness(waf_job) == "stale"


# ---------------------------------------------------------------------------
# 3. Pillar 1: Rolling micro-batch cap (max_per_tick=4)
# ---------------------------------------------------------------------------


def test_worker_rolling_micro_batch_caps_due_sources_per_tick(monkeypatch):
    m = _mods()
    ts = m.db.now()
    with m.db.Session.begin() as tx:
        for i in range(6):
            tx.add(
                m.db.Source(
                    name=f"Fast Board {i}",
                    url=f"https://example.org/feed-{i}.rss",
                    kind="rss",
                    custom=True,
                    enabled=True,
                    sector="private",
                    interval_min=15,
                    checked=ts - (1000 - i * 10),
                    config={"_bandit": {"next_due": ts - (600 - i * 60)}},
                )
            )

    polled: list[str] = []

    def fake_fetch(_client, src_payload):
        polled.append(src_payload["name"])
        return [], []

    monkeypatch.setattr(m.dynamic_sources, "fetch_custom_source", fake_fetch)

    m.worker.sync_custom_sources(trigger_match=False, max_per_tick=4)
    assert len(polled) == 4
    # Oldest next_due sources should be selected first
    assert polled == ["Fast Board 0", "Fast Board 1", "Fast Board 2", "Fast Board 3"]

    # Healthy 0-vacancy response must NOT increment _fail_streak or disable the board
    with m.db.Session() as rdb:
        s0 = rdb.get(m.db.Source, "Fast Board 0")
        assert s0.enabled is True
        assert int((s0.config.get("_bandit") or {}).get("_fail_streak") or 0) == 0

    # Raised exceptions MUST increment _fail_streak and auto-retire at 10
    with m.db.Session.begin() as tx:
        s0 = tx.get(m.db.Source, "Fast Board 0")
        b = dict((s0.config or {}).get("_bandit") or {})
        b["_fail_streak"] = 9
        b["next_due"] = ts - 9999
        s0.config = {**(s0.config or {}), "_bandit": b}

    def failing_fetch(_client, src_payload):
        if src_payload["name"] == "Fast Board 0":
            raise RuntimeError("boom")
        return [], []

    monkeypatch.setattr(m.dynamic_sources, "fetch_custom_source", failing_fetch)
    m.worker.sync_custom_sources(trigger_match=False, max_per_tick=1)
    with m.db.Session() as rdb:
        s0 = rdb.get(m.db.Source, "Fast Board 0")
        assert int((s0.config.get("_bandit") or {}).get("_fail_streak") or 0) == 10
        assert s0.enabled is False


# ---------------------------------------------------------------------------
# 4. Pillar 3 & 4: Hybrid RRF Search + Zero DB pool checkout during embedding
# ---------------------------------------------------------------------------


def test_hybrid_rrf_search_facets_and_zero_db_hold_during_embed(monkeypatch):
    m = _mods()
    ts = m.db.now()
    monkeypatch.setenv("JOB_AI_PROVIDER", "openai")
    monkeypatch.setenv("JOB_AI_URL", "https://api.example.org/v1/chat/completions")
    monkeypatch.setenv("JOB_AI_KEY", "test-key")

    seed_job(
        "srch-py-remote",
        "Senior Python Backend Engineer",
        org="CloudBD",
        sector="private",
        location="Remote (Dhaka)",
        info="FastAPI and PostgreSQL role",
        work_mode="remote",
        seniority="senior",
        salary_text="BDT 120,000",
        first_seen=ts - 1800,
    )
    seed_job(
        "srch-sem-only",
        "Distributed Systems Architect",
        org="DeepTech",
        sector="private",
        location="Remote",
        info="High-throughput data services",
        work_mode="remote",
        seniority="senior",
        first_seen=ts - 3600,
    )
    seed_job(
        "srch-stale",
        "Python Developer",
        org="OldCorp",
        sector="private",
        location="Remote",
        work_mode="remote",
        seniority="mid",
        first_seen=ts - 40 * 86400,
        repost_count=3,
    )
    seed_job(
        "srch-govt-onsite",
        "Assistant Programmer",
        org="BITAC",
        sector="govt",
        location="Dhaka",
        work_mode="onsite",
        seniority="fresher",
        first_seen=ts - 5 * 86400,
    )
    # Personal job must NEVER appear in public search
    seed_job(
        "srch-personal",
        "Secret Python Remote Role",
        org="PrivateNote",
        scope="personal",
        owner_id=None,
        work_mode="remote",
        first_seen=ts - 600,
    )

    with m.db.Session.begin() as tx:
        tx.add(m.db.JobVector(job_id="srch-py-remote", fingerprint="fp1", vec_json=unit_vec(1)))
        tx.add(m.db.JobVector(job_id="srch-sem-only", fingerprint="fp2", vec_json=unit_vec(1, 2, 0.2)))
        tx.add(m.db.JobVector(job_id="srch-govt-onsite", fingerprint="fp3", vec_json=unit_vec(5)))

    embed_checkedout: list[int] = []

    def fake_embed_texts(texts):
        embed_checkedout.append(m.db.engine.pool.checkedout())
        return [unit_vec(1) for _ in texts]

    monkeypatch.setattr(m.vector_rag, "embed_texts", fake_embed_texts)

    c = make_client(with_csrf=False)
    r = c.get(
        "/api/v1/jobs/search",
        params={"q": "python", "work_mode": "remote", "hide_stale": "true"},
    )
    assert r.status_code == 200, r.text
    body = r.json()
    assert body["meta"]["backend"] == "numpy+lex"
    ids = [j["id"] for j in body["data"]]
    # Both lexical+vector hit ("srch-py-remote") ranked #1 and semantic-only ("srch-sem-only") fused in!
    assert ids[0] == "srch-py-remote"
    assert "srch-sem-only" in ids
    assert "srch-stale" not in ids
    assert "srch-personal" not in ids
    assert "srch-govt-onsite" not in ids
    # Zero DB connections checked out during external embedding call
    assert embed_checkedout == [0]

    # Filter by posted_within=1h and sector=govt
    r_1h = c.get("/api/v1/jobs/search", params={"posted_within": "1h"})
    assert r_1h.status_code == 200
    assert "srch-py-remote" in {j["id"] for j in r_1h.json()["data"]}
    assert "srch-govt-onsite" not in {j["id"] for j in r_1h.json()["data"]}

    r_govt = c.get("/api/v1/jobs/search", params={"sector": "govt", "seniority": "fresher"})
    assert r_govt.status_code == 200
    assert [j["id"] for j in r_govt.json()["data"]] == ["srch-govt-onsite"]


# ---------------------------------------------------------------------------
# 5. Pillar 4: Keyless Public API (/api/v1/jobs, /jobs/{id}, /stats)
# ---------------------------------------------------------------------------


def test_keyless_public_api_contracts_and_privacy_isolation():
    m = _mods()
    c_auth = make_client(with_csrf=True)
    uid = signup(c_auth, "private.user@example.org", "Private Person")
    ts = m.db.now()

    seed_job(
        "pub-1",
        "Remote ML Engineer",
        org="AI Labs BD",
        sector="private",
        location="Dhaka, Remote",
        info="Build NLP models",
        work_mode="remote",
        seniority="senior",
        salary_text="BDT 150,000",
        first_seen=ts - 1200,
        raw_excerpt="Full circular excerpt text",
        quote="Minimum BSc in CSE required.",
    )
    seed_job(
        "pub-govt",
        "Assistant Engineer",
        org="BPDB",
        sector="govt",
        location="Dhaka",
        work_mode="onsite",
        seniority="fresher",
        first_seen=ts - 5 * 86400,
    )
    seed_job(
        "pers-1",
        "My Personal Secret Job",
        org="Secret Org",
        scope="personal",
        owner_id=uid,
        work_mode="remote",
        first_seen=ts - 600,
    )
    seed_job(
        "dead-1",
        "Closed Listing",
        org="Gone Corp",
        liveness_state="dead",
    )
    seed_job(
        "exp-1",
        "Expired Listing",
        org="Past Corp",
        deadline="2020-01-01",
    )

    with m.db.Session.begin() as tx:
        tx.add(
            m.db.Source(
                name="Active Board",
                url="https://example.org/rss",
                kind="rss",
                custom=True,
                enabled=True,
                config={"_bandit": {"secret_internal": 1}},
            )
        )

    c = make_client(with_csrf=False)

    # GET /api/v1/jobs
    r_list = c.get("/api/v1/jobs")
    assert r_list.status_code == 200
    assert "public, max-age=30" in r_list.headers.get("cache-control", "")
    data = r_list.json()
    assert data["meta"]["total"] == 2
    ids = [j["id"] for j in data["data"]]
    assert ids == ["pub-1", "pub-govt"]
    assert "pers-1" not in ids
    assert "dead-1" not in ids

    # Verify exact canonical public shape & zero PII/internal leakage
    expected_keys = {
        "id",
        "title",
        "org",
        "sector",
        "location",
        "work_mode",
        "seniority",
        "salary",
        "grade",
        "deadline",
        "url",
        "source",
        "trust_tier",
        "liveness",
        "first_seen",
        "also_seen_on",
        "summary",
    }
    assert set(data["data"][0].keys()) == expected_keys
    assert data["data"][0]["liveness"] == "fresh"
    assert "private.user@example.org" not in r_list.text
    assert "_bandit" not in r_list.text

    # GET /api/v1/jobs/{id}
    r_det = c.get("/api/v1/jobs/pub-1")
    assert r_det.status_code == 200
    assert "public, max-age=30" in r_det.headers.get("cache-control", "")
    det = r_det.json()["data"]
    assert det["id"] == "pub-1"
    assert det["quote"] == "Minimum BSc in CSE required."
    assert det["raw_excerpt"] == "Full circular excerpt text"

    # Personal, dead, expired, and unknown jobs MUST return 404
    assert c.get("/api/v1/jobs/pers-1").status_code == 404
    assert c.get("/api/v1/jobs/dead-1").status_code == 404
    assert c.get("/api/v1/jobs/exp-1").status_code == 404
    assert c.get("/api/v1/jobs/nonexistent").status_code == 404

    # GET /api/v1/stats
    r_stats = c.get("/api/v1/stats")
    assert r_stats.status_code == 200
    assert "public, max-age=30" in r_stats.headers.get("cache-control", "")
    st = r_stats.json()["data"]
    assert st["open_jobs"] == 2
    assert st["fresh_24h"] == 1
    assert st["active_sources"] == 1
    assert st["by_sector"] == {"govt": 1, "private": 1}
    assert st["by_work_mode"] == {"remote": 1, "hybrid": 0, "onsite": 1}
    assert st["by_seniority"] == {"intern": 0, "fresher": 1, "mid": 0, "senior": 1}
    assert st["vector_jobs"] == 0
    assert st["vector_backend"] == "numpy"


# ---------------------------------------------------------------------------
# 6. Pillar 4: Hosted Read-Only MCP Server (POST /api/v1/mcp)
# ---------------------------------------------------------------------------


def test_hosted_mcp_server_jsonrpc_and_security():
    c_auth = make_client(with_csrf=True)
    uid = signup(c_auth, "mcp.owner@example.org", "MCP Owner")

    seed_job(
        "mcp-pub-1",
        "Remote FastAPI Engineer",
        org="DhakaTech",
        sector="private",
        work_mode="remote",
        seniority="mid",
        salary_text="BDT 85,000",
        raw_excerpt="Build APIs in Python",
        quote="2+ years FastAPI experience.",
    )
    seed_job(
        "mcp-pers-1",
        "Private Draft Role",
        org="Secret",
        scope="personal",
        owner_id=uid,
    )
    seed_job(
        "mcp-exp-1",
        "Expired Public Role",
        org="OldOrg",
        deadline="2020-01-01",
    )

    # No cookies and NO x-jobwatch header — external MCP client simulation
    c = make_client(with_csrf=False)

    # 1. initialize
    r_init = c.post(
        "/api/v1/mcp",
        json={"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}},
    )
    assert r_init.status_code == 200
    init_res = r_init.json()["result"]
    assert init_res["protocolVersion"] == "2025-03-26"
    assert init_res["serverInfo"]["name"] == "jobwatch-bd"
    assert "tools" in init_res["capabilities"]

    # 2. notifications/initialized -> 202 empty
    r_notif = c.post(
        "/api/v1/mcp",
        json={"jsonrpc": "2.0", "method": "notifications/initialized"},
    )
    assert r_notif.status_code == 202

    # 3. ping
    r_ping = c.post("/api/v1/mcp", json={"jsonrpc": "2.0", "id": 2, "method": "ping"})
    assert r_ping.status_code == 200
    assert r_ping.json()["result"] == {}

    # 4. tools/list -> exactly 4 read-only tools
    r_tools = c.post(
        "/api/v1/mcp", json={"jsonrpc": "2.0", "id": 3, "method": "tools/list"}
    )
    assert r_tools.status_code == 200
    tools = r_tools.json()["result"]["tools"]
    assert [t["name"] for t in tools] == [
        "search_jobs",
        "list_latest_jobs",
        "get_job_details",
        "get_catalog_stats",
    ]
    assert all(t["annotations"]["readOnlyHint"] is True for t in tools)

    # 5. tools/call: search_jobs
    r_s = c.post(
        "/api/v1/mcp",
        json={
            "jsonrpc": "2.0",
            "id": 4,
            "method": "tools/call",
            "params": {
                "name": "search_jobs",
                "arguments": {"query": "FastAPI", "work_mode": "remote", "limit": 5},
            },
        },
    )
    assert r_s.status_code == 200
    s_payload = json.loads(r_s.json()["result"]["content"][0]["text"])
    assert r_s.json()["result"]["isError"] is False
    assert [j["id"] for j in s_payload["jobs"]] == ["mcp-pub-1"]

    # 6. tools/call: list_latest_jobs
    r_l = c.post(
        "/api/v1/mcp",
        json={
            "jsonrpc": "2.0",
            "id": 5,
            "method": "tools/call",
            "params": {"name": "list_latest_jobs", "arguments": {"limit": 10}},
        },
    )
    assert r_l.status_code == 200
    l_payload = json.loads(r_l.json()["result"]["content"][0]["text"])
    assert [j["id"] for j in l_payload["jobs"]] == ["mcp-pub-1"]

    # 7. tools/call: get_job_details (public succeeds, personal blocked!)
    r_d = c.post(
        "/api/v1/mcp",
        json={
            "jsonrpc": "2.0",
            "id": 6,
            "method": "tools/call",
            "params": {"name": "get_job_details", "arguments": {"job_id": "mcp-pub-1"}},
        },
    )
    assert r_d.status_code == 200
    d_payload = json.loads(r_d.json()["result"]["content"][0]["text"])
    assert r_d.json()["result"]["isError"] is False
    assert d_payload["quote"] == "2+ years FastAPI experience."

    r_priv = c.post(
        "/api/v1/mcp",
        json={
            "jsonrpc": "2.0",
            "id": 7,
            "method": "tools/call",
            "params": {"name": "get_job_details", "arguments": {"job_id": "mcp-pers-1"}},
        },
    )
    assert r_priv.status_code == 200
    assert r_priv.json()["result"]["isError"] is True
    assert "Private Draft Role" not in r_priv.text

    r_exp = c.post(
        "/api/v1/mcp",
        json={
            "jsonrpc": "2.0",
            "id": 71,
            "method": "tools/call",
            "params": {"name": "get_job_details", "arguments": {"job_id": "mcp-exp-1"}},
        },
    )
    assert r_exp.status_code == 200
    assert r_exp.json()["result"]["isError"] is True
    assert "Expired Public Role" not in r_exp.text

    # 8. tools/call: get_catalog_stats
    r_st = c.post(
        "/api/v1/mcp",
        json={
            "jsonrpc": "2.0",
            "id": 8,
            "method": "tools/call",
            "params": {"name": "get_catalog_stats", "arguments": {}},
        },
    )
    assert r_st.status_code == 200
    st_payload = json.loads(r_st.json()["result"]["content"][0]["text"])
    assert st_payload["open_jobs"] == 1

    # 9. Error codes: unknown method (-32601), invalid params (-32602), parse error (-32700), oversized body (413)
    r_unk = c.post(
        "/api/v1/mcp",
        json={"jsonrpc": "2.0", "id": 9, "method": "tools/delete_all"},
    )
    assert r_unk.status_code == 200
    assert r_unk.json()["error"]["code"] == -32601

    r_badp = c.post(
        "/api/v1/mcp",
        json={
            "jsonrpc": "2.0",
            "id": 10,
            "method": "tools/call",
            "params": {"name": "search_jobs", "arguments": {}},
        },
    )
    assert r_badp.json()["error"]["code"] == -32602

    # Unknown tool argument rejected with -32602
    r_extra = c.post(
        "/api/v1/mcp",
        json={
            "jsonrpc": "2.0",
            "id": 11,
            "method": "tools/call",
            "params": {
                "name": "get_catalog_stats",
                "arguments": {"unexpected_flag": True},
            },
        },
    )
    assert r_extra.json()["error"]["code"] == -32602

    # Non-scalar JSON-RPC id rejected with -32600
    for bad_id in ({"nested": 1}, [1, 2], True):
        r_badid = c.post(
            "/api/v1/mcp",
            json={"jsonrpc": "2.0", "id": bad_id, "method": "ping"},
        )
        assert r_badid.json()["error"]["code"] == -32600

    r_parse = c.post(
        "/api/v1/mcp",
        content=b"{not-json",
        headers={"Content-Type": "application/json"},
    )
    assert r_parse.json()["error"]["code"] == -32700

    r_big = c.post(
        "/api/v1/mcp",
        content=b" " * (65 * 1024),
        headers={"Content-Type": "application/json"},
    )
    assert r_big.status_code == 413

    # Streaming chunked body >64 KB without Content-Length also triggers 413
    def _big_stream():
        for _ in range(70):
            yield b"a" * 1024

    r_stream_big = c.post(
        "/api/v1/mcp",
        content=_big_stream(),
        headers={"Content-Type": "application/json"},
    )
    assert r_stream_big.status_code == 413


# ---------------------------------------------------------------------------
# 7. Pillar 4: Community Board Submit (POST /api/boards/submit)
# ---------------------------------------------------------------------------


def test_community_board_submit_auth_ssrf_probe_pool_and_duplicate(monkeypatch):
    m = _mods()
    c_anon = make_client(with_csrf=True)

    # 1. Unauthenticated -> 401
    r_unauth = c_anon.post(
        "/api/boards/submit", json={"url": "https://boards.greenhouse.io/acme"}
    )
    assert r_unauth.status_code == 401

    c = make_client(with_csrf=True)
    signup(c, "builder@example.org", "Board Submitter")

    # 2. SSRF private/loopback URL -> 400
    r_ssrf = c.post(
        "/api/boards/submit", json={"url": "https://127.0.0.1/careers"}
    )
    assert r_ssrf.status_code == 400
    r_meta = c.post(
        "/api/boards/submit", json={"url": "https://169.254.169.254/latest/meta-data"}
    )
    assert r_meta.status_code == 400

    # 3. Zero-job URL -> 400
    probe_checkedout: list[int] = []

    def fake_fetch_custom(_client, src_payload):
        probe_checkedout.append(m.db.engine.pool.checkedout())
        if "empty" in src_payload["url"]:
            return [], ["No readable vacancies"]
        row = m.record(
            src_payload["name"],
            src_payload["sector"],
            "https://boards.greenhouse.io/acme/jobs/101",
            "Remote Go Engineer",
            "Acme Corp",
            future_day(25),
            location="Remote, Worldwide",
            info="Competitive salary USD 4,000/mo",
        )
        row["scope"] = "public"
        row["owner_id"] = None
        row["origin_kind"] = "admin_source"
        row["trust"] = "verified"
        row["trust_tier"] = "official"
        return [row], []

    monkeypatch.setattr(m.dynamic_sources, "fetch_custom_source", fake_fetch_custom)

    r_empty = c.post(
        "/api/boards/submit", json={"url": "https://careers.empty-company.example.org/jobs"}
    )
    assert r_empty.status_code == 400
    assert "active open jobs" in r_empty.json()["detail"].lower()

    # 4. Valid board -> 200, creates Source, ingests jobs, ZERO DB connections held during probe!
    probe_checkedout.clear()
    r_ok = c.post(
        "/api/boards/submit",
        json={"url": "https://boards.greenhouse.io/acme", "name": "Acme Careers"},
    )
    assert r_ok.status_code == 200, r_ok.text
    body = r_ok.json()
    assert body["ok"] is True
    assert body["source"]["name"] == "Acme Careers"
    assert body["source"]["kind"] == "ats"
    assert body["ingested"] == 1
    assert body["detected"] == "greenhouse"
    assert probe_checkedout == [0]

    with m.db.Session() as db:
        src = db.get(m.db.Source, "Acme Careers")
        assert src is not None
        assert src.custom is True
        assert src.enabled is True
        assert src.created_by == "builder@example.org"
        assert src.count == 1
        jobs = m.worker.open_jobs(db)
        assert len(jobs) == 1
        assert jobs[0].work_mode == "remote"
        assert "4,000" in jobs[0].salary_text

    # 5. Duplicate submission -> 409
    r_dup = c.post(
        "/api/boards/submit",
        json={"url": "https://boards.greenhouse.io/acme", "name": "Acme Duplicate"},
    )
    assert r_dup.status_code == 409


# ---------------------------------------------------------------------------
# 10. Scale & Speed Protection: Stale Pruning, Lean /api/state ETag 304 & Detail
# ---------------------------------------------------------------------------


def test_prune_stale_data_preserves_user_refs_and_cleans_vectors():
    m = _mods()
    c = make_client()
    uid = signup(c, "prune@example.org", "Prune User")
    old_day = future_day(-45)
    mid_day = future_day(-5)
    open_day = future_day(15)
    old_ts = m.db.now() - 45 * 86400

    seed_job("pr-old-free", "Expired Unreferenced Role", deadline=old_day)
    seed_job("pr-old-saved", "Expired Saved Role", deadline=old_day)
    seed_job("pr-old-rem", "Expired Reminder Role", deadline=old_day)
    seed_job("pr-old-not", "Expired Notice Role", deadline=old_day)
    seed_job("pr-old-sub", "Expired Submission Role", deadline=old_day)
    seed_job("pr-mid-exp", "Recently Expired Role", deadline=mid_day)
    seed_job("pr-dead", "Dead Open Role", deadline=open_day, liveness_state="dead")
    seed_job("pr-open", "Active Open Role", deadline=open_day)

    vec = unit_vec(0)
    with m.db.Session.begin() as tx:
        for jid in ("pr-old-free", "pr-old-saved", "pr-mid-exp", "pr-dead", "pr-open"):
            tx.add(m.db.JobVector(job_id=jid, fingerprint="fp-" + jid, vec_json=vec))
            tx.add(m.db.Analysis(job_id=jid, pdf={"status": "evidence", "quote": "test"}))
        tx.add(m.db.Saved(user_id=uid, job_id="pr-old-saved", status="applied"))
        tx.add(m.db.Reminder(user_id=uid, job_id="pr-old-rem", due=m.db.now() + 3600, days_before=1))
        tx.add(
            m.db.Notice(
                user_id=uid,
                job_id="pr-old-not",
                kind="match",
                key="k-pr-not",
                title="Match",
                body="Body",
            )
        )
        tx.add(m.db.SocialSubmission(user_id=uid, job_id="pr-old-sub", status="pending"))
        tx.add(m.db.Token(digest="tok-exp", user_id=uid, kind="session", expires=m.db.now() - 10))
        tx.add(
            m.db.SearchCache(
                query_hash="qh-exp",
                provider="exa",
                query_text="old",
                results=[],
                expires_at=m.db.now() - 10,
            )
        )
        tx.add(m.db.CaptureEvent(user_id=uid, created=old_ts))
        tx.add(m.db.AgentRun(user_id=uid, started=old_ts))

    stats = m.worker.prune_stale_data(retention_days=30)
    assert stats["jobs"] == 2  # pr-old-free + pr-dead
    assert stats["vectors"] >= 3  # pr-old-free, pr-old-saved (>2d), pr-mid-exp (>2d), pr-dead
    assert stats["tokens"] >= 1
    assert stats["search_cache"] == 1
    assert stats["capture_events"] == 1
    assert stats["agent_runs"] == 1

    with m.db.Session() as db:
        assert db.get(m.db.Job, "pr-old-free") is None
        assert db.get(m.db.Job, "pr-dead") is None
        assert db.get(m.db.Analysis, "pr-old-free") is None
        # User-referenced and recently expired/open jobs MUST survive
        assert db.get(m.db.Job, "pr-old-saved") is not None
        assert db.get(m.db.Job, "pr-old-rem") is not None
        assert db.get(m.db.Job, "pr-old-not") is not None
        assert db.get(m.db.Job, "pr-old-sub") is not None
        assert db.get(m.db.Job, "pr-mid-exp") is not None
        assert db.get(m.db.Job, "pr-open") is not None
        # Open job vector survives; expired/dead vectors removed
        assert db.get(m.db.JobVector, "pr-open") is not None
        assert db.get(m.db.JobVector, "pr-mid-exp") is None
        assert db.get(m.db.JobVector, "pr-dead") is None


def test_state_etag_304_compact_payload_and_detail_isolation():
    m = _mods()
    c1 = make_client()
    c2 = make_client()
    u1 = signup(c1, "u1@example.org", "User One")
    signup(c2, "u2@example.org", "User Two")

    long_quote = "Requirement: " + ("BSc in CSE with strong Python experience. " * 12)
    seed_job(
        "det-pub-1",
        "Python Backend Engineer",
        raw_excerpt="Full raw circular excerpt text for detail view.",
    )
    with m.db.Session.begin() as tx:
        tx.add(
            m.db.Analysis(
                job_id="det-pub-1",
                pdf={
                    "status": "evidence",
                    "method": "PDF",
                    "version": 4,
                    "hash": "abc123",
                    "attachments": 2,
                    "quote": long_quote,
                },
                checked=m.db.now(),
            )
        )
    seed_job(
        "det-priv-1",
        "Private Captured Role",
        scope="personal",
        owner_id=u1,
        raw_excerpt="Secret personal note excerpt",
    )

    # 1. /api/state returns ETag and compact job representation
    r1 = c1.get("/api/state")
    assert r1.status_code == 200
    etag1 = r1.headers.get("etag")
    assert etag1 and etag1.startswith('W/"')
    pub = next(j for j in r1.json()["jobs"] if j["id"] == "det-pub-1")
    assert "raw_excerpt" not in pub
    assert "version" not in pub["pdf"]
    assert "hash" not in pub["pdf"]
    assert len(pub["pdf"]["quote"]) <= 240

    # 2. Matching If-None-Match returns 304 with empty body
    r_304 = c1.get("/api/state", headers={"If-None-Match": etag1})
    assert r_304.status_code == 304
    assert r_304.content == b""

    # 3. Mutating user state invalidates ETag immediately
    assert c1.post("/api/save/det-pub-1").status_code == 200
    r2 = c1.get("/api/state", headers={"If-None-Match": etag1})
    assert r2.status_code == 200
    assert r2.headers.get("etag") != etag1

    # 4. /api/jobs/{jid}/detail returns full raw_excerpt & full pdf and enforces personal isolation
    d_pub = c1.get("/api/jobs/det-pub-1/detail")
    assert d_pub.status_code == 200
    assert d_pub.json()["raw_excerpt"] == "Full raw circular excerpt text for detail view."
    assert d_pub.json()["pdf"]["quote"] == long_quote

    assert c1.get("/api/jobs/det-priv-1/detail").status_code == 200
    assert c2.get("/api/jobs/det-priv-1/detail").status_code == 404
    assert make_client().get("/api/jobs/det-priv-1/detail").status_code == 404


def test_enrichment_documents_skips_match_all_on_unchanged_errors(monkeypatch):
    import threading

    from app import enrichment

    seed_job("err-doc-1", "SPA Role One", url="https://bdjobs.com/h/details/111", source="BDJobs.com Official")
    seed_job("err-doc-2", "SPA Role Two", url="https://bdjobs.com/h/details/222", source="BDJobs.com Official")

    monkeypatch.setattr(enrichment.time, "sleep", lambda _: None)
    monkeypatch.setattr(enrichment.gateway, "provider", lambda: "off")
    monkeypatch.setattr(enrichment, "detail", lambda _c, _u: (_ for _ in ()).throw(RuntimeError("no html")))

    batch_calls = 0

    def on_batch():
        nonlocal batch_calls
        batch_calls += 1

    enrichment.documents(threading.Event(), on_batch=on_batch)
    assert batch_calls == 0
