"""Opt-in public network check against a disposable local pgvector container.

Run with uv run --locked python tests/live_crawl.py. Never uses the application DB.
"""

import json
import os
import secrets
import subprocess
import sys
import time
from collections import Counter
from datetime import datetime
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(ROOT))


def docker(*args, env=None):
    return subprocess.check_output(["docker", *args], text=True, env=env).strip()


def verify():
    from sqlalchemy import func, select, text

    from app import crawl, db, matching, sources, vector_rag, worker
    from app.db import Job, Notice, Session, Source, User

    db.init()
    db.init()  # migration must be safe to repeat
    assert db.has_pgvector() and db.engine.url.host == "127.0.0.1"
    report = {"started_dhaka": datetime.now(sources.DH).isoformat(timespec="seconds")}
    with Session.begin() as tx:
        report["pgvector"] = tx.scalar(
            text("SELECT extversion FROM pg_extension WHERE extname='vector'")
        )
        report["postgres"] = tx.scalar(text("SHOW server_version"))
        report["hnsw"] = list(
            tx.scalars(
                text(
                    "SELECT indexname FROM pg_indexes WHERE indexname LIKE '%hnsw' ORDER BY 1"
                )
            )
        )
        assert len(report["hnsw"]) == 2
        users = []
        for subject in ("Health", "Finance / Accounting", "Education", "Textile / RMG"):
            user = User(
                name=subject,
                email=f"test{len(users)}@example.invalid",
                password="disabled",
                profile={
                    "sector": "all",
                    "subjects": [subject],
                    "grade": 0,
                    "location": "",
                    "keywords": [],
                    "alerts": True,
                    "review_alerts": True,
                },
            )
            tx.add(user)
            users.append(user)
    for u in users:
        assert vector_rag.sync_user_vector(u.id)
    print("Local pgvector and profiles ready.", flush=True)

    # Start with a genuine source, simulate a connection failure, then let a
    # subsequent scheduler invocation read the real page after the retry is due.
    test_name = "University of Dhaka"

    def fail(client, url):
        raise TimeoutError

    url = sources.FEEDS[test_name][0]
    failure = crawl.run(feeds={test_name: (url, fail)})
    assert failure[0]["error"] == "TimeoutError"
    with Session.begin() as tx:
        s = tx.get(Source, test_name)
        b = s.config["_bandit"]
        report["injected_timeout_retry_seconds"] = b["next_due"] - s.checked
        s.config = dict(s.config, _bandit=dict(b, next_due=0))
    results = crawl.run(feeds=sources.FEEDS)
    report["feeds_registered"] = len(sources.FEEDS)
    report["feeds_checked"] = len(results)
    report["errors"] = {r["name"]: r["error"] for r in results if r["error"]}
    report["cross_source_merges"] = sum(r["merged"] for r in results)
    print("Crawled", len(results), "feeds.", report["errors"], flush=True)
    with Session() as tx:
        recovered = tx.get(Source, test_name)
        assert recovered.success and not recovered.error and recovered.count
        report["recovered_rows"] = recovered.count
        report["rows_by_feed"] = {
            s.name: s.count for s in tx.scalars(select(Source).order_by(Source.name))
        }
        report["cursor"] = tx.get(Source, "BDJobs.com Official").config.get("_cursor")
        report["government_cursor"] = tx.get(Source, "BD Govt Job").config.get(
            "_cursor"
        )
        jobs = list(tx.scalars(select(Job).order_by(Job.id)))
        report["unique_jobs"] = len(jobs)
        report["by_sector"] = dict(Counter(j.sector for j in jobs))
        report["categories"] = dict(
            Counter(
                g
                for j in jobs
                for g in matching.job_categories(j.title, j.org, j.info, j.source)
            )
        )
        report["uncategorized"] = sum(
            not matching.job_categories(j.title, j.org, j.info, j.source) for j in jobs
        )
        report["mirrors"] = sum(bool(j.also_seen_on) for j in jobs)
        snapshot = [
            dict(
                db.fields(
                    j,
                    "id title org url source sector grade deadline location info also_seen_on",
                ),
                categories=matching.job_categories(j.title, j.org, j.info, j.source),
            )
            for j in jobs
        ]
        (ROOT / "data" / "p0-snapshot.json").write_text(
            json.dumps(snapshot, ensure_ascii=False), encoding="utf-8"
        )
        report["samples"] = []
        for name in (
            test_name,
            "icddr,b",
            "BD Govt Job",
            "ActionAid Bangladesh",
            "BDJobs.com Official",
            "BDJobs · Textile & RMG",
            "The Business Standard",
        ):
            j = next((j for j in jobs if j.source == name), None)
            if j:
                report["samples"].append(db.fields(j, "source title org deadline url"))
    assert len(jobs) == len(set(crawl.new_ids(results))) and report["mirrors"]
    assert len(report["by_sector"]) == 2
    worker.match_all()

    def notices():
        with Session() as tx:
            return {
                u.name: tx.scalar(
                    select(func.count())
                    .select_from(Notice)
                    .where(Notice.kind == "match", Notice.user_id == u.id)
                )
                for u in users
            }

    report["in_app_matches"] = notices()
    print("Matching", report["unique_jobs"], report["in_app_matches"], flush=True)
    assert all(report["in_app_matches"].values())
    replay = crawl.run(feeds=sources.FEEDS, names=[test_name], force=True)
    assert len(replay) == 1 and not replay[0]["error"]
    report["replay_new"] = len(crawl.new_ids(replay))
    worker.match_all()
    report["replay_extra_alerts"] = sum(notices().values()) - sum(
        report["in_app_matches"].values()
    )
    assert report["replay_new"] == report["replay_extra_alerts"] == 0

    backfill = vector_rag.backfill_open_jobs(max_jobs=1000)
    report["embedded"] = backfill["embedded"]
    while backfill["remaining"] and backfill["embedded"]:
        backfill = vector_rag.backfill_open_jobs(max_jobs=1000)
        report["embedded"] += backfill["embedded"]
    assert report["embedded"] == len(jobs)
    titles = {j.id: j.title for j in jobs}
    report["search"] = {}
    for q in ("accountant", "medical technologist", "textile merchandiser"):
        result = vector_rag.search_jobs_semantic(q, limit=3)
        assert result["backend"] == "pgvector" and result["hits"]
        report["search"][q] = [titles[h["job_id"]] for h in result["hits"]]
    report["completed_dhaka"] = datetime.now(sources.DH).isoformat(timespec="seconds")
    path = ROOT / "data" / "p0-live.json"
    path.write_text(json.dumps(report, indent=2, ensure_ascii=False), encoding="utf-8")
    print("Passed. Report at", path)
    db.engine.dispose()


if __name__ == "__main__":
    password = secrets.token_hex(24)
    cid = docker(
        "run",
        "--rm",
        "-d",
        "-e",
        "POSTGRES_PASSWORD",
        "-p",
        "127.0.0.1::5432",
        "pgvector/pgvector:pg17",
        env={**os.environ, "POSTGRES_PASSWORD": password},
    )
    try:
        port = docker("port", cid, "5432/tcp").rsplit(":", 1)[1]
        os.environ.update(
            DATABASE_URL=f"postgresql://postgres:{password}@127.0.0.1:{port}/postgres",
            WORKERS="0",
            JOB_AI_PROVIDER="local",
            JOB_AI_KEY="",
        )
        for _ in range(45):
            time.sleep(1)
            if (
                subprocess.call(
                    [
                        "docker",
                        "exec",
                        cid,
                        "pg_isready",
                        "-h",
                        "127.0.0.1",
                        "-U",
                        "postgres",
                    ],
                    stdout=subprocess.DEVNULL,
                )
                == 0
            ):
                break
        verify()
    finally:
        docker("stop", "-t", "2", cid)
