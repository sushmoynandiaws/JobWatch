"""Autonomous Bangladesh Global Radar and on-demand Live Explore Search."""

import logging
import re
from urllib.parse import urlsplit

import httpx
from sqlalchemy import or_, select, update

from . import (
    agent_scout,
    dedup,
    dynamic_sources,
    net_guard,
    scam_guard,
    search_providers,
    social_capture,
)
from .db import (
    AgentRun,
    Analysis,
    Job,
    Plan,
    RadarTopic,
    Session,
    User,
    effective,
    now,
)
from .sources import record, today

log = logging.getLogger("jobwatch.radar")

_SKIP_DOMAINS = {
    "youtube.com",
    "www.youtube.com",
    "youtu.be",
    "m.youtube.com",
    "wikipedia.org",
    "en.wikipedia.org",
    "bn.wikipedia.org",
    "pinterest.com",
    "www.pinterest.com",
    "tiktok.com",
    "www.tiktok.com",
    "instagram.com",
    "www.instagram.com",
    "twitter.com",
    "x.com",
    "reddit.com",
    "www.reddit.com",
    "quora.com",
    "www.quora.com",
}


def _filter_hits(hits: list[dict], existing_urls: set[str], max_pages: int) -> list[dict]:
    seen: set[str] = set()
    kept: list[dict] = []
    for hit in hits:
        raw_url = (hit.get("url") or "").split("#", 1)[0].strip()
        if not raw_url.startswith("https://"):
            continue
        curl = dedup.canonical_url(raw_url)
        if curl in seen or curl in existing_urls:
            continue
        host = (urlsplit(raw_url).hostname or "").lower()
        if host in _SKIP_DOMAINS or any(
            host.endswith("." + bad)
            for bad in ("youtube.com", "wikipedia.org", "tiktok.com")
        ):
            continue
        seen.add(curl)
        kept.append({**hit, "url": raw_url})
    kept.sort(key=agent_scout._score_hit, reverse=True)
    return kept[:max_pages]


def _extract_from_bundled_content(hit: dict, default_sector: str, source_label: str) -> dict | None:
    content = (hit.get("content") or "").strip()
    if len(content) < 40:
        return None
    fields, _ = social_capture.extract_post_fields(
        f"{hit.get('title', '')}\n{content}", source_url=hit["url"]
    )
    day = fields.get("deadline")
    if not day or day < today():
        return None
    title = fields.get("title") or hit.get("title", "")
    if len(title.strip()) < 3:
        return None
    sector = fields.get("sector") or ("govt" if default_sector == "govt" else "private")
    return {
        "title": title[:220],
        "org": (fields.get("org") or source_label)[:220],
        "sector": "govt" if sector == "govt" else "private",
        "url": hit["url"],
        "deadline": day,
        "closes": fields.get("closes"),
        "location": fields.get("location", ""),
        "info": fields.get("info", "") or hit.get("snippet", "")[:320],
        "grade": fields.get("grade"),
        "trust": "verified",
        "raw_excerpt": content[:900],
        "quote": content[:800],
        "method": "HTML",
        "page": 1,
    }


def _extract_candidates(
    hits: list[dict],
    default_sector: str,
    *,
    max_pages: int = 6,
    source_label: str = "AI Job Radar",
    client=None,
) -> tuple[list[dict], int, int, list[str]]:
    """Fetch and extract verified, scam-checked job candidates without holding any DB write lock."""
    with Session() as rdb:
        existing_urls = {
            dedup.canonical_url(u)
            for u in rdb.scalars(
                select(Job.url).where(
                    Job.scope == "public",
                    Job.deadline >= today(),
                    or_(Job.closes.is_(None), Job.closes > now()),
                )
            )
            if u
        }

    candidates = _filter_hits(hits, existing_urls, max_pages)
    extracted: list[dict] = []
    warnings: list[str] = []
    pages_read = 0
    blocked_scams = 0

    own_client = client is None
    if own_client:
        client = net_guard.new_safe_client(
            timeout=15.0,
            user_agent="JobWatchBD/0.3 (Bangladesh AI Job Radar)",
        )
    try:
        for hit in candidates:
            url = hit["url"]
            raw_items: list[dict] = []
            try:
                final_url, body, ctype = net_guard.safe_fetch(client, url)
                pages_read += 1
            except httpx.HTTPStatusError as exc:
                if hit.get("content"):
                    bundled = _extract_from_bundled_content(
                        hit, default_sector, source_label
                    )
                    if bundled:
                        raw_items.append(bundled)
                elif social_capture.is_social_login_wall(url, exc.response.status_code):
                    cand = agent_scout._extract_snippet_social(hit, default_sector)
                    if cand:
                        raw_items.append(cand)
                else:
                    warnings.append(f"HTTP {exc.response.status_code} on {url[:80]}")
            except Exception as exc:  # noqa: BLE001
                if hit.get("content"):
                    bundled = _extract_from_bundled_content(
                        hit, default_sector, source_label
                    )
                    if bundled:
                        raw_items.append(bundled)
                else:
                    warnings.append(f"Skipped {url[:80]}: {type(exc).__name__}")
            else:
                if ctype == "application/pdf" or ctype.startswith("image/"):
                    try:
                        if ctype == "application/pdf" and not body.startswith(b"%PDF-"):
                            raise ValueError("Invalid PDF header")
                        if ctype.startswith("image/"):
                            social_capture.validate_image_bytes(body)
                        doc = social_capture._safe_read_pdf(body)
                        pages = doc.get("pages") or []
                        text = "\n".join(p.get("text", "") for p in pages)
                        confs = [
                            p["confidence"]
                            for p in pages
                            if isinstance(p.get("confidence"), (int, float))
                        ]
                        conf = min(confs) if confs else None
                        fields, _ = social_capture.extract_post_fields(
                            text, source_url=final_url
                        )
                        if fields.get("deadline") and fields["deadline"] >= today():
                            raw_items.append(
                                {
                                    "title": fields["title"] or hit.get("title", ""),
                                    "org": fields["org"],
                                    "sector": fields["sector"],
                                    "url": final_url,
                                    "deadline": fields["deadline"],
                                    "closes": fields["closes"],
                                    "location": fields["location"],
                                    "info": fields["info"],
                                    "grade": fields["grade"],
                                    "trust": (
                                        "unverified"
                                        if conf is not None and conf < 65
                                        else "verified"
                                    ),
                                    "raw_excerpt": text[:900],
                                    "quote": text[:800],
                                    "method": (
                                        "PDF" if ctype == "application/pdf" else "OCR"
                                    ),
                                    "page": 1,
                                    "confidence": conf,
                                }
                            )
                    except Exception as exc:  # noqa: BLE001
                        warnings.append(
                            f"Document read failed on {final_url[:80]}: {type(exc).__name__}"
                        )
                else:
                    decoded = body.decode("utf-8", errors="replace")
                    if social_capture.is_social_login_wall(final_url, 200, decoded):
                        if hit.get("content"):
                            bundled = _extract_from_bundled_content(
                                hit, default_sector, source_label
                            )
                            if bundled:
                                raw_items.append(bundled)
                        else:
                            cand = agent_scout._extract_snippet_social(
                                hit, default_sector
                            )
                            if cand:
                                raw_items.append(cand)
                    else:
                        # extract_from_html_page tries JSON-LD JobPosting FIRST!
                        page_rows, _ = dynamic_sources.extract_from_html_page(
                            final_url,
                            body,
                            source_label,
                            "govt" if default_sector == "govt" else "private",
                            default_org="",
                            multi=False,
                            origin_kind="agent_search",
                        )
                        for r in page_rows[:2]:
                            raw_items.append(
                                {
                                    **r,
                                    "quote": r.get("raw_excerpt") or r.get("info", ""),
                                    "method": "HTML",
                                    "page": 1,
                                }
                            )
                        if not page_rows and hit.get("content"):
                            bundled = _extract_from_bundled_content(
                                hit, default_sector, source_label
                            )
                            if bundled:
                                raw_items.append(bundled)

            # Scam-check every candidate before accepting
            for item in raw_items:
                title = (item.get("title") or "").strip()
                org = (item.get("org") or "").strip()
                deadline = (item.get("deadline") or "").strip()
                item_url = (item.get("url") or "").strip()
                if (
                    len(title) < 3
                    or len(org) < 2
                    or not item_url.startswith("https://")
                    or not re.fullmatch(r"20\d{2}-\d{2}-\d{2}", deadline)
                    or deadline < today()
                ):
                    continue
                verdict = scam_guard.evaluate(
                    title,
                    org,
                    info=item.get("info", ""),
                    text=item.get("raw_excerpt", ""),
                    url=item_url,
                    source=source_label,
                    origin_kind="agent_search",
                )
                if verdict["blocked"]:
                    blocked_scams += 1
                    warnings.append(f"Blocked suspected scam: {title[:60]}")
                    continue
                item["trust_tier"] = verdict["trust_tier"]
                item["scam_flags"] = verdict["flags"]
                extracted.append(item)
    finally:
        if own_client:
            client.close()

    return extracted, pages_read, blocked_scams, warnings


def _persist_candidates(db, items: list[dict], source_label: str) -> tuple[list[str], int]:
    new_ids: list[str] = []
    merged_count = 0
    ts = now()
    for item in items:
        row = record(
            source_label,
            "govt" if item.get("sector") == "govt" else "private",
            item["url"],
            item["title"],
            item["org"],
            item["deadline"],
            location=item.get("location", ""),
            info=item.get("info", ""),
            grade=item.get("grade"),
            closes=item.get("closes"),
        )
        row["scope"] = "public"
        row["owner_id"] = None
        row["origin_kind"] = "agent_search"
        row["trust"] = item.get("trust", "verified")
        row["trust_tier"] = item.get("trust_tier") or scam_guard.trust_tier_for(
            item["url"], source=source_label, origin_kind="agent_search"
        )
        row["scam_flags"] = list(item.get("scam_flags") or [])
        if item.get("raw_excerpt"):
            row["raw_excerpt"] = str(item["raw_excerpt"])[:1000]

        job, is_new, was_merged = dedup.upsert_canonical_job(db, row)
        if not job:
            continue
        if is_new:
            new_ids.append(job.id)
            pdf_doc = {
                "status": (
                    "review"
                    if item.get("review_doc") or job.trust == "unverified"
                    else "evidence"
                ),
                "method": item.get("method", "HTML"),
                "page": int(item.get("page") or 1),
                "quote": (item.get("quote") or item.get("raw_excerpt") or "")[:800],
                "url": job.url,
            }
            if item.get("confidence") is not None:
                pdf_doc["confidence"] = item["confidence"]
            analysis = db.get(Analysis, job.id) or Analysis(job_id=job.id)
            analysis.pdf = pdf_doc
            analysis.checked = ts
            db.add(analysis)
        elif was_merged:
            merged_count += 1
    if new_ids or merged_count:
        db.flush()
    return new_ids, merged_count


def run_topic(topic_id: int, *, trigger: str = "scheduled", client=None) -> dict:
    """Run one Global Radar topic sweep with non-blocking SQLite transactions."""
    from . import worker

    if not search_providers.configured()[0]:
        raise search_providers.SearchNotConfigured("Search provider is not configured.")

    # Phase A (short read): snapshot RadarTopic fields
    with Session() as rdb:
        topic = rdb.get(RadarTopic, topic_id)
        if not topic:
            raise LookupError("Radar topic not found.")
        t_name = topic.name
        t_query = topic.query
        t_sector = topic.sector or "all"
        t_cadence = max(1, int(topic.cadence_hours or 6))

    # Phase B (NO open write lock): search, fetch, extract, scam-check
    status = "ok"
    err_text = None
    provider_used = ""
    blocked_scams = 0
    warnings: list[str] = []
    extracted: list[dict] = []
    try:
        hits, _from_cache, provider_used = search_providers.search_routed(
            None, t_query, num=8, recency_days=7, recency_hours=24
        )
        extracted, _pages, blocked_scams, warnings = _extract_candidates(
            hits,
            t_sector,
            max_pages=6,
            source_label="AI Job Radar",
            client=client,
        )
    except Exception as exc:  # noqa: BLE001
        status = "error"
        err_text = f"{type(exc).__name__}: {str(exc)[:180]}"

    # Phase C (short write tx): persist canonical jobs and update RadarTopic metrics
    new_ids: list[str] = []
    merged_count = 0
    with Session.begin() as wdb:
        if extracted:
            new_ids, merged_count = _persist_candidates(wdb, extracted, "AI Job Radar")
        topic_row = wdb.get(RadarTopic, topic_id)
        ts = now()
        if topic_row:
            topic_row.last_run = ts
            topic_row.next_run = ts + t_cadence * 3600
            topic_row.last_status = status
            topic_row.last_found = len(new_ids)
            topic_row.total_found = int(topic_row.total_found or 0) + len(new_ids)

    # Phase D: literal matching first, then reverse vector RAG for semantic-only matches
    if new_ids:
        from . import vector_rag

        worker.match_all()
        vector_rag.reverse_match_many(new_ids)

    return {
        "topic_id": topic_id,
        "name": t_name,
        "trigger": trigger,
        "status": status,
        "found": len(new_ids),
        "merged": merged_count,
        "blocked_scams": blocked_scams,
        "provider": provider_used,
        "warnings": warnings,
        "error": err_text,
    }


def run_due_topics(stop=None) -> int:
    """Run at most 1 due enabled RadarTopic per poll tick to keep RAM and API spend calm."""
    if not search_providers.configured()[0]:
        return 0
    if stop and stop.is_set():
        return 0
    with Session() as rdb:
        tid = rdb.scalar(
            select(RadarTopic.id)
            .where(
                RadarTopic.enabled.is_(True),
                or_(RadarTopic.next_run.is_(None), RadarTopic.next_run <= now()),
            )
            .order_by(RadarTopic.next_run)
            .limit(1)
        )
    if tid is None:
        return 0
    try:
        run_topic(tid, trigger="scheduled")
        return 1
    except (search_providers.BudgetExceeded, search_providers.SearchNotConfigured, LookupError):
        return 0
    except Exception as exc:  # noqa: BLE001
        log.warning("Radar topic #%s failed: %s", tid, type(exc).__name__)
        return 0


def live_search(
    user_id: int, query: str, *, include_social: bool = True, client=None
) -> dict:
    """Fast single-pass on-demand web + social discovery for Explore live search (Pro quota)."""
    from . import worker

    clean_q = " ".join((query or "").split())[:200]
    if len(clean_q) < 2:
        raise ValueError("Enter at least 2 characters to search the live web.")
    if not search_providers.configured()[0]:
        raise search_providers.SearchNotConfigured("Search provider is not configured.")

    # Phase A (short write tx): atomic quota enforcement + AgentRun(trigger="live_search")
    with Session.begin() as tx:
        user = tx.get(User, user_id)
        if not user or not user.active:
            raise agent_scout.QuotaExceeded("Account is inactive.")
        tx.execute(
            update(User).where(User.id == user_id).values(version=User.version + 1)
        )
        plan = tx.get(Plan, effective(user))
        if not plan or plan.agent_runs_per_day <= 0:
            raise agent_scout.QuotaExceeded("Pro plan required for live web AI search.")
        if agent_scout.runs_today(tx, user_id) >= plan.agent_runs_per_day:
            raise agent_scout.QuotaExceeded(
                f"Daily AI search limit ({plan.agent_runs_per_day}/day) reached."
            )
        run = AgentRun(
            watch_id=None,
            user_id=user_id,
            trigger="live_search",
            status="running",
            started=now(),
        )
        tx.add(run)
        tx.flush()
        run_id = run.id

    # Phase B (NO open write lock): max 2 queries, max 4 candidate page fetches
    queries = [f"{clean_q} job circular Bangladesh"]
    if include_social:
        queries.append(f'site:facebook.com "{clean_q[:70]}" hiring OR circular Bangladesh')

    all_hits: list[dict] = []
    providers_used: list[str] = []
    queries_used = 0
    warnings: list[str] = []
    err_text = None
    for q in queries[:2]:
        try:
            hits, from_cache, prov = search_providers.search_routed(
                None, q, num=6, recency_days=14, recency_hours=None
            )
            if prov and prov not in providers_used:
                providers_used.append(prov)
            if not from_cache:
                queries_used += 1
            all_hits.extend(hits)
        except search_providers.BudgetExceeded as exc:
            warnings.append(str(exc))
            if not all_hits:
                err_text = str(exc)
            break
        except Exception as exc:  # noqa: BLE001
            warnings.append(f"Search query failed: {type(exc).__name__}")

    extracted, pages_read, _blocked, ext_warnings = _extract_candidates(
        all_hits,
        "all",
        max_pages=4,
        source_label="AI Live Search",
        client=client,
    )
    warnings.extend(ext_warnings)

    # Phase C (short write tx): persist verified results & finalize AgentRun
    job_ids: list[str] = []
    hit_curls = {
        dedup.canonical_url(h["url"])
        for h in all_hits
        if (h.get("url") or "").startswith("https://")
    }
    with Session.begin() as tx:
        if extracted:
            new_ids, _merged = _persist_candidates(tx, extracted, "AI Live Search")
            job_ids.extend(new_ids)
        # Include any already-cataloged or merged public jobs whose URL appeared in live hits
        if hit_curls:
            for cand_id, cand_url in tx.execute(
                select(Job.id, Job.url).where(Job.scope == "public", Job.deadline >= today())
            ):
                if dedup.canonical_url(cand_url or "") in hit_curls and cand_id not in job_ids:
                    job_ids.append(cand_id)
        run_row = tx.get(AgentRun, run_id)
        if run_row:
            run_row.queries_used = queries_used
            run_row.pages_read = pages_read
            run_row.jobs_found = len(job_ids)
            run_row.error = err_text
            run_row.status = "error" if err_text and not job_ids else "ok"
            run_row.finished = now()

    if job_ids:
        from . import vector_rag

        with worker.matching_lock, Session.begin() as tx:
            u = tx.get(User, user_id)
            if u and u.active:
                worker.alert_matches(tx, u, worker.open_jobs(tx, u.id, compact=True))
        vector_rag.reverse_match_many(job_ids)

    return {
        "found": len(job_ids),
        "job_ids": job_ids,
        "providers_used": providers_used,
        "warnings": warnings,
    }
