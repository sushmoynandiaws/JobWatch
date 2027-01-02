"""Read public documents and classify postings off the request path."""

import hashlib
import logging
import os
import time
from urllib.parse import urlsplit

import httpx
from sqlalchemy import select
from sqlalchemy.orm import load_only, selectinload

from . import gateway, semantic
from .attachments import detail, discover, html_result
from .circular import analyze, download
from .db import Analysis, Job, Session, now
from .sources import today

log = logging.getLogger(__name__)
VERSION = 4


def semantic_enabled() -> bool:
    return os.getenv("JOB_SEMANTIC", "1").strip().lower() not in (
        "0",
        "false",
        "off",
        "no",
    )


def index_topics():
    if not semantic_enabled():
        return
    with Session() as db:
        pending = []
        query = (
            select(Job.id, Job.title, Analysis.fingerprint)
            .outerjoin(Analysis)
            .where(Job.deadline >= today())
        )
        for jid, title, previous in db.execute(query):
            fingerprint = hashlib.sha256(("e5-v3:" + title).encode()).hexdigest()
            if previous != fingerprint:
                pending.append((jid, title, fingerprint))
    if not pending:
        return
    predictions = list(semantic.classify([j[1] for j in pending]))
    with Session.begin() as db:
        for (jid, _, fp), topics in zip(pending, predictions, strict=True):
            row = db.get(Analysis, jid) or Analysis(job_id=jid)
            row.fingerprint = fp
            row.topics = topics
            db.add(row)


def needs_refresh(job):
    row = job.analysis
    if not row or row.pdf.get("version") != VERSION:
        return True
    delay = 21600 if row.pdf.get("status") == "error" else 86400
    return now() - row.checked >= delay


def process(job, listing, cache, client, budget, stop):
    links = listing["links"]
    if not links:
        return html_result(job, listing), budget
    previous = job.analysis.pdf if job.analysis else {}
    best = None
    failures = 0
    for url in links[:12]:
        if stop.is_set():
            break
        try:
            if url not in cache:
                cache[url] = download(client, url)
            data = cache[url]
            sha = hashlib.sha256(data).hexdigest()
            if (
                previous.get("version") == VERSION
                and previous.get("hash") == sha
                and (
                    previous.get("gateway") == "content-blocked"
                    or (
                        previous.get("status") == "evidence"
                        and (not budget or previous.get("gateway") != "off")
                    )
                )
            ):
                result = {**previous, "url": url}
            else:
                result = analyze(url, data, job, allow_ai=budget > 0)
                result["hash"] = sha
                if result.get("gateway", "off") != "off":
                    budget = max(0, budget - 1)
                if result.get("gateway") in ("content-blocked", "unavailable"):
                    budget = 0
            if result["status"] == "evidence":
                best = result
                break
            best = best or result
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code in (403, 429):
                raise
            failures += 1
        except Exception as exc:  # noqa: BLE001 - other attachments remain readable
            failures += 1
            log.warning("Attachment %s: %s", job.id, type(exc).__name__)
    if not best:
        best = {"status": "error", "url": links[0]}
    best.pop("partial", None)
    if failures or len(links) > 12 or listing.get("unsupported"):
        best["partial"] = True
    best["attachments"] = len(links)
    return best, budget


def documents(stop, on_batch=None):
    if os.getenv("JOB_OCR_BACKGROUND", "1").strip().lower() in (
        "0",
        "false",
        "off",
        "no",
    ):
        return
    mode = gateway.provider()
    budget = (
        0
        if mode == "off"
        else max(0, int(os.getenv("JOB_AI_LIMIT", "40" if mode == "local" else "2")))
    )
    with Session() as db:
        jobs = [
            j
            for j in db.scalars(
                select(Job)
                .where(
                    Job.deadline >= today(),
                    Job.scope == "public",
                    Job.origin_kind == "feed",
                )
                .options(
                    load_only(
                        Job.id,
                        Job.title,
                        Job.org,
                        Job.sector,
                        Job.grade,
                        Job.source,
                        Job.url,
                        Job.deadline,
                        Job.info,
                    ),
                    selectinload(Job.analysis).load_only(
                        Analysis.pdf, Analysis.checked
                    ),
                )
            )
            if needs_refresh(j)
            or (
                budget
                and j.analysis.pdf.get("gateway") == "off"
                and j.analysis.pdf.get("status") == "evidence"
            )
        ]
    groups = {}
    for job in sorted(
        jobs,
        key=lambda j: (
            j.source == "BDJobs Live",
            j.source == "BD Govt Job",
            j.source,
            j.url,
        ),
    ):
        groups.setdefault(job.url, []).append(job)
    blocked = set()
    changed = 0
    try:
        with httpx.Client(
            timeout=18,
            headers={"User-Agent": "JobWatchBD/0.1 (public circular reader)"},
        ) as client:
            for url, group in groups.items():
                host = urlsplit(url).netloc
                if host in blocked or not budget and not any(map(needs_refresh, group)):
                    continue
                if stop.is_set():
                    break
                cache = {}
                try:
                    doc = detail(client, url)
                except Exception as exc:  # noqa: BLE001 - preserve existing evidence when listing is inaccessible
                    if isinstance(
                        exc, httpx.HTTPStatusError
                    ) and exc.response.status_code in (403, 429):
                        blocked.add(host)
                    log.warning("Listing %s: %s", group[0].id, type(exc).__name__)
                    doc = None
                for job in group:
                    if stop.is_set():
                        return
                    previous = job.analysis.pdf if job.analysis else {}
                    try:
                        if doc is None:
                            result = {"status": "error"}
                        else:
                            listing = discover(client, job, doc)
                            result, budget = process(
                                job, listing, cache, client, budget, stop
                            )
                    except Exception as exc:  # noqa: BLE001 - isolate malformed postings
                        log.warning("Circular %s: %s", job.id, type(exc).__name__)
                        if isinstance(
                            exc, httpx.HTTPStatusError
                        ) and exc.response.status_code in (403, 429):
                            blocked.add(host)
                        result = {"status": "error"}
                    if stop.is_set():
                        return
                    if result["status"] == "error" and previous.get("quote"):
                        result = {**previous, "status": "error"}
                    new_pdf = {**result, "version": VERSION}
                    with Session.begin() as db:
                        row = db.get(Analysis, job.id) or Analysis(job_id=job.id)
                        row.pdf = new_pdf
                        row.checked = now()
                        db.add(row)
                    # Only re-run full match_all when readable evidence/grade actually changed.
                    if result.get("status") != "error" and new_pdf != previous:
                        changed += 1
                if changed >= 100 and on_batch:
                    on_batch()
                    changed = 0
                if not stop.is_set():
                    time.sleep(5 if host == "jobs.unicef.org" else 1)
    finally:
        gateway.local_ai.close()
        if changed and on_batch and not stop.is_set():
            on_batch()
