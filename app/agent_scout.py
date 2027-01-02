"""Open-web Agentic Discovery ('AI Job Scout') built as a bounded 5-node LangGraph workflow."""

import logging
import os
import re
from datetime import datetime
from typing import Any, TypedDict
from urllib.parse import urlsplit

import httpx
from langgraph.graph import END, START, StateGraph
from pydantic import BaseModel, Field
from sqlalchemy import func, or_, select, update

from . import (
    circular,
    companion,
    dedup,
    dynamic_sources,
    gateway,
    net_guard,
    scam_guard,
    search_providers,
    social_capture,
)
from .db import AgentRun, AgentWatch, Analysis, Job, Plan, Session, User, effective, now
from .sources import DH, normalize, record, today

log = logging.getLogger("jobwatch.scout")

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
    "play.google.com",
    "apps.apple.com",
    "amazon.com",
    "www.amazon.com",
}


class QuotaExceeded(PermissionError):
    """User has reached their daily AI Scout run quota or lacks Pro access."""


def max_pages_limit() -> int:
    try:
        return max(1, min(20, int(os.getenv("AGENT_MAX_PAGES", "6"))))
    except ValueError:
        return 6


def runs_today(db, user_id: int) -> int:
    start = search_providers.dhaka_day_start()
    count = db.scalar(
        select(func.count(AgentRun.id)).where(
            AgentRun.user_id == user_id,
            AgentRun.started >= start,
            AgentRun.status != "blocked",
        )
    )
    return int(count or 0)


class _QueryPlan(BaseModel):
    queries: list[str] = Field(min_length=1, max_length=3)


_PLAN_SYSTEM = """You generate at most 3 focused web search queries to find open job vacancies in Bangladesh.
Use ONLY the anonymized career intent JSON provided (never invent personal data).
Include at least one query targeting Bangladeshi job circulars / careers, and if include_social is true, include one query using site:facebook.com for public hiring posts.
Return JSON: {"queries": ["query 1", "query 2", "query 3"]}."""


def _anonymized_intent(watch: AgentWatch, profile: dict | None) -> dict:
    """Strictly strip all PII; keep ONLY career intent fields."""
    p = profile or {}
    return {
        "prompt": " ".join((watch.prompt or "").split())[:500],
        "include_social": bool(watch.include_social),
        "custom_queries": [
            " ".join(str(q).split())[:180]
            for q in (watch.queries or [])
            if str(q).strip()
        ][:3],
        "sector": p.get("sector", "all") if p.get("sector") in ("all", "govt", "private") else "all",
        "subjects": [str(s)[:60] for s in (p.get("subjects") or [])[:5]],
        "location": str(p.get("location") or "")[:60],
        "grade": int(p.get("grade") or 0),
        "degree": str(p.get("degree") or "")[:80],
        "keywords": [str(k)[:60] for k in (p.get("keywords") or [])[:5]],
    }


def _deterministic_queries(intent: dict) -> list[str]:
    custom = intent.get("custom_queries") or []
    if custom:
        return custom[:3]

    prompt = intent["prompt"]
    year = datetime.now(DH).year
    core = prompt[:110]
    extras = []
    if intent.get("sector") == "govt" and "govt" not in core.lower() and "সরকারি" not in core:
        extras.append("govt")
    if intent.get("location") and intent["location"].lower() not in core.lower():
        extras.append(intent["location"])
    if intent.get("grade") and str(intent["grade"]) not in core:
        extras.append(f"grade {intent['grade']}")

    suffix = (" " + " ".join(extras)) if extras else ""
    queries = [
        f"{core}{suffix} job circular Bangladesh {year}",
        f"{core} নিয়োগ বিজ্ঞপ্তি বাংলাদেশ",
    ]
    if intent.get("include_social"):
        queries.append(
            f'site:facebook.com "{core[:60]}" hiring OR circular OR vacancy Bangladesh'
        )
    return [q.strip()[:260] for q in queries[:3]]


class ScoutState(TypedDict, total=False):
    client: Any
    intent: dict
    queries: list[str]
    hits: list[dict]
    candidates: list[dict]
    extracted: list[dict]
    persisted_ids: list[str]
    queries_used: int
    cache_hits: int
    pages_read: int
    warnings: list[str]
    error: str | None


def _node_plan_queries(state: ScoutState) -> dict:
    intent = state["intent"]
    custom = intent.get("custom_queries") or []
    if custom:
        return {"queries": custom[:3]}

    if gateway.provider() not in ("off", "local"):
        try:
            planned = gateway.chat_json(
                _PLAN_SYSTEM,
                {
                    "prompt": intent["prompt"],
                    "include_social": intent["include_social"],
                    "sector": intent["sector"],
                    "subjects": intent["subjects"],
                    "location": intent["location"],
                    "grade": intent["grade"],
                    "degree": intent["degree"],
                    "keywords": intent["keywords"],
                },
                _QueryPlan,
                max_tokens=350,
                max_input_chars=4000,
            )
            if planned and planned.queries:
                cleaned = [
                    " ".join(q.split())[:260] for q in planned.queries if q.strip()
                ][:3]
                if cleaned:
                    return {"queries": cleaned}
        except Exception as exc:  # noqa: BLE001 - fall back to deterministic query planner
            log.debug("Query planner fallback: %s", type(exc).__name__)
    return {"queries": _deterministic_queries(intent)}


def _node_execute_search(state: ScoutState) -> dict:
    queries = (state.get("queries") or [])[:3]
    hits: list[dict] = []
    queries_used = 0
    cache_hits = 0
    warnings = list(state.get("warnings") or [])
    error = None

    for q in queries:
        try:
            # Pass db=None so SearchCache reads/writes use short sessions and hold no lock during HTTP
            res, from_cache = search_providers.search(None, q, num=8, recency_days=14)
            if from_cache:
                cache_hits += 1
            else:
                queries_used += 1
            hits.extend(res)
        except search_providers.BudgetExceeded as exc:
            warnings.append(str(exc))
            if not hits:
                error = str(exc)
            break
        except search_providers.SearchNotConfigured as exc:
            error = str(exc)
            break
        except Exception as exc:  # noqa: BLE001 - continue remaining queries
            warnings.append(f"Search query failed: {type(exc).__name__}")

    return {
        "hits": hits,
        "queries_used": queries_used,
        "cache_hits": cache_hits,
        "warnings": warnings,
        "error": error,
    }


def _score_hit(hit: dict) -> int:
    url = hit.get("url", "").lower()
    host = (urlsplit(url).hostname or "").lower()
    text = f"{hit.get('title', '')} {hit.get('snippet', '')}".lower()
    score = 0
    if host.endswith((".gov.bd", "teletalk.com.bd")):
        score += 5
    elif host.endswith((".edu.bd", ".org", ".org.bd")):
        score += 3
    if any(k in url for k in ("career", "job", "vacanc", "circular", "recruit")):
        score += 3
    if any(k in text for k in ("deadline", "last date", "closing", "শেষ তারিখ", "আবেদনের")):
        score += 3
    if any(k in text for k in ("hiring", "vacancy", "circular", "নিয়োগ", "বিজ্ঞপ্তি")):
        score += 2
    return score


def _node_filter_and_rank(state: ScoutState) -> dict:
    hits = state.get("hits") or []
    with Session() as rdb:
        existing_urls = set(
            rdb.scalars(
                select(Job.url).where(
                    Job.scope == "public",
                    Job.deadline >= today(),
                    or_(Job.closes.is_(None), Job.closes > now()),
                )
            )
        )
    seen_urls: set[str] = set()
    filtered: list[dict] = []
    for hit in hits:
        raw_url = (hit.get("url") or "").split("#", 1)[0].strip()
        if not raw_url.startswith("https://"):
            continue
        if raw_url in seen_urls or raw_url in existing_urls:
            continue
        host = (urlsplit(raw_url).hostname or "").lower()
        if host in _SKIP_DOMAINS or any(
            host.endswith("." + bad) for bad in ("youtube.com", "wikipedia.org", "tiktok.com")
        ):
            continue
        seen_urls.add(raw_url)
        filtered.append({**hit, "url": raw_url})

    filtered.sort(key=_score_hit, reverse=True)
    return {"candidates": filtered[: max_pages_limit()]}


def _extract_snippet_social(hit: dict, default_sector: str) -> dict | None:
    """Fallback ONLY when a public social URL hits a login wall: requires verifiable role + future deadline."""
    snippet_text = f"{hit.get('title', '')}\n{hit.get('snippet', '')}".strip()
    day, closes = dynamic_sources.find_deadline_in_text(snippet_text)
    if not day or day < today():
        return None
    fields, _ = social_capture.extract_post_fields(snippet_text, source_url=hit["url"])
    title = fields.get("title") or hit.get("title", "")
    if len(title.strip()) < 3:
        return None
    sector = fields.get("sector") or default_sector
    return {
        "title": title[:220],
        "org": (fields.get("org") or "Public Social Post")[:220],
        "sector": "govt" if sector == "govt" else "private",
        "url": hit["url"],
        "deadline": day,
        "closes": closes,
        "location": fields.get("location", ""),
        "info": fields.get("info", "") or hit.get("snippet", "")[:320],
        "grade": fields.get("grade"),
        "trust": "unverified",
        "raw_excerpt": snippet_text[:800],
        "review_doc": True,
    }


def _node_fetch_and_extract(state: ScoutState) -> dict:
    candidates = state.get("candidates") or []
    intent = state["intent"]
    default_sector = "govt" if intent.get("sector") == "govt" else "private"
    extracted: list[dict] = []
    warnings = list(state.get("warnings") or [])
    pages_read = 0

    own_client = state.get("client") is None
    client = state.get("client") or net_guard.new_safe_client(
        timeout=15.0,
        user_agent="JobWatchBD/0.2 (AI Web Scout public discovery)",
    )
    try:
        for hit in candidates:
            url = hit["url"]
            try:
                final_url, body, ctype = net_guard.safe_fetch(client, url)
                pages_read += 1
            except httpx.HTTPStatusError as exc:
                if hit.get("content"):
                    fields, _ = social_capture.extract_post_fields(
                        f"{hit.get('title', '')}\n{hit['content']}", source_url=url
                    )
                    if fields.get("deadline") and fields["deadline"] >= today():
                        extracted.append(
                            {
                                "title": fields["title"] or hit.get("title", ""),
                                "org": fields["org"],
                                "sector": fields["sector"],
                                "url": url,
                                "deadline": fields["deadline"],
                                "closes": fields["closes"],
                                "location": fields["location"],
                                "info": fields["info"],
                                "grade": fields["grade"],
                                "trust": "verified",
                                "raw_excerpt": hit["content"][:900],
                                "quote": hit["content"][:800],
                                "method": "HTML",
                                "page": 1,
                            }
                        )
                elif social_capture.is_social_login_wall(url, exc.response.status_code):
                    cand = _extract_snippet_social(hit, default_sector)
                    if cand:
                        extracted.append(cand)
                else:
                    warnings.append(f"HTTP {exc.response.status_code} on {url[:80]}")
                continue
            except Exception as exc:  # noqa: BLE001 - isolate bad candidate page
                if hit.get("content"):
                    fields, _ = social_capture.extract_post_fields(
                        f"{hit.get('title', '')}\n{hit['content']}", source_url=url
                    )
                    if fields.get("deadline") and fields["deadline"] >= today():
                        extracted.append(
                            {
                                "title": fields["title"] or hit.get("title", ""),
                                "org": fields["org"],
                                "sector": fields["sector"],
                                "url": url,
                                "deadline": fields["deadline"],
                                "closes": fields["closes"],
                                "location": fields["location"],
                                "info": fields["info"],
                                "grade": fields["grade"],
                                "trust": "verified",
                                "raw_excerpt": hit["content"][:900],
                                "quote": hit["content"][:800],
                                "method": "HTML",
                                "page": 1,
                            }
                        )
                else:
                    warnings.append(f"Skipped {url[:80]}: {type(exc).__name__}")
                continue

            if ctype == "application/pdf" or ctype.startswith("image/"):
                try:
                    if ctype == "application/pdf" and not body.startswith(b"%PDF-"):
                        raise ValueError("Invalid PDF header")
                    if ctype.startswith("image/"):
                        social_capture.validate_image_bytes(body)
                    doc = circular.read_pdf(body)
                    pages = doc.get("pages") or []
                    text = "\n".join(p.get("text", "") for p in pages)
                    confs = [
                        p["confidence"]
                        for p in pages
                        if isinstance(p.get("confidence"), (int, float))
                    ]
                    confidence = min(confs) if confs else None
                    fields, _ = social_capture.extract_post_fields(
                        text, source_url=final_url
                    )
                    if fields.get("deadline") and fields["deadline"] >= today():
                        extracted.append(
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
                                    if confidence is not None and confidence < 65
                                    else "verified"
                                ),
                                "raw_excerpt": text[:900],
                                "quote": text[:800],
                                "method": "PDF" if ctype == "application/pdf" else "OCR",
                                "page": 1,
                                "confidence": confidence,
                            }
                        )
                except Exception as exc:  # noqa: BLE001
                    warnings.append(f"PDF read failed for {final_url[:80]}: {type(exc).__name__}")
                continue

            # HTML page
            decoded = body.decode("utf-8", errors="replace")
            if social_capture.is_social_login_wall(final_url, 200, decoded):
                cand = _extract_snippet_social(hit, default_sector)
                if cand:
                    extracted.append(cand)
                continue

            rows, _ = dynamic_sources.extract_from_html_page(
                final_url,
                body,
                "AI Web Scout",
                default_sector,
                default_org="",
                multi=False,
                origin_kind="agent_search",
            )
            for row in rows[:2]:
                extracted.append(
                    {
                        **row,
                        "trust": row.get("trust", "verified"),
                        "quote": row.get("raw_excerpt") or row.get("info", ""),
                        "method": "HTML",
                        "page": 1,
                    }
                )
    finally:
        if own_client:
            client.close()

    return {
        "extracted": extracted,
        "pages_read": pages_read,
        "warnings": warnings,
    }


def _node_verify_and_persist(state: ScoutState) -> dict:
    cur_today = today()
    verified_rows: list[dict] = []
    meta_by_id: dict[str, dict] = {}
    seen_keys: set[tuple[str, str, str]] = set()

    for item in state.get("extracted") or []:
        url = (item.get("url") or "").strip()
        if not url.startswith("https://"):
            continue
        title = (item.get("title") or "").strip()
        org = (item.get("org") or "").strip()
        deadline = (item.get("deadline") or "").strip()
        if len(title) < 3 or len(org) < 2 or not deadline or deadline < cur_today:
            continue
        if not re.fullmatch(r"20\d{2}-\d{2}-\d{2}", deadline):
            continue
        verdict = scam_guard.evaluate(
            title,
            org,
            info=item.get("info", ""),
            text=item.get("raw_excerpt", ""),
            url=url,
            source="AI Web Scout",
            origin_kind="agent_search",
        )
        if verdict["blocked"]:
            continue
        dedup_key = (normalize(org), normalize(title), deadline)
        if dedup_key in seen_keys:
            continue
        seen_keys.add(dedup_key)

        row = record(
            "AI Web Scout",
            "govt" if item.get("sector") == "govt" else "private",
            url,
            title,
            org,
            deadline,
            location=item.get("location", ""),
            info=item.get("info", ""),
            grade=item.get("grade"),
            closes=item.get("closes"),
        )
        row["scope"] = "public"
        row["owner_id"] = None
        row["origin_kind"] = "agent_search"
        row["trust"] = item.get("trust", "verified")
        row["trust_tier"] = verdict["trust_tier"]
        row["scam_flags"] = verdict["flags"]
        if item.get("raw_excerpt"):
            row["raw_excerpt"] = str(item["raw_excerpt"])[:1000]
        verified_rows.append(row)
        meta_by_id[row["id"]] = item

    if not verified_rows:
        return {"persisted_ids": []}

    persisted_ids: list[str] = []
    with Session.begin() as wdb:
        ts = now()
        for row in verified_rows:
            job, is_new, _merged = dedup.upsert_canonical_job(wdb, row)
            if not job or not is_new:
                continue
            item = meta_by_id.get(row["id"], {})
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
            analysis = wdb.get(Analysis, job.id) or Analysis(job_id=job.id)
            analysis.pdf = pdf_doc
            analysis.checked = ts
            wdb.add(analysis)
            persisted_ids.append(job.id)

    return {"persisted_ids": persisted_ids}


def _build_graph():
    graph = StateGraph(ScoutState)
    graph.add_node("plan_queries", _node_plan_queries)
    graph.add_node("execute_search", _node_execute_search)
    graph.add_node("filter_and_rank", _node_filter_and_rank)
    graph.add_node("fetch_and_extract", _node_fetch_and_extract)
    graph.add_node("verify_and_persist", _node_verify_and_persist)

    graph.add_edge(START, "plan_queries")
    graph.add_edge("plan_queries", "execute_search")
    graph.add_edge("execute_search", "filter_and_rank")
    graph.add_edge("filter_and_rank", "fetch_and_extract")
    graph.add_edge("fetch_and_extract", "verify_and_persist")
    graph.add_edge("verify_and_persist", END)
    return graph.compile()


scout_graph = _build_graph()


def run_watch(
    watch_id: int, *, trigger: str = "scheduled", client=None
) -> tuple[AgentRun, AgentWatch]:
    """Execute one bounded AI Scout watch run without holding SQLite write locks during external I/O."""
    from . import worker

    if not search_providers.configured()[0]:
        raise search_providers.SearchNotConfigured(
            "Search provider is not configured."
        )

    # Phase A (short write tx): validate quota atomically, create running AgentRun, snapshot anonymized intent
    with Session.begin() as tx:
        watch = tx.get(AgentWatch, watch_id)
        if not watch:
            raise LookupError("AI watch not found.")
        user = tx.get(User, watch.user_id)
        if not user or not user.active:
            raise QuotaExceeded("Account is inactive.")
        # Serialize concurrent quota checks for this user
        tx.execute(
            update(User).where(User.id == user.id).values(version=User.version + 1)
        )
        plan = tx.get(Plan, effective(user))
        if not plan or plan.agent_runs_per_day <= 0:
            raise QuotaExceeded("Pro plan required for AI Web Scout.")
        if runs_today(tx, user.id) >= plan.agent_runs_per_day:
            raise QuotaExceeded(
                f"Daily AI Scout run limit ({plan.agent_runs_per_day}/day) reached."
            )
        run = AgentRun(
            watch_id=watch.id,
            user_id=user.id,
            trigger=trigger,
            status="running",
            started=now(),
        )
        tx.add(run)
        tx.flush()
        run_id = run.id
        user_id = user.id
        cadence_hours = max(1, int(watch.cadence_hours or 12))
        intent = _anonymized_intent(watch, user.profile)

    # Phase B (NO open write transaction): run external search, fetch, OCR, LLM, and verify/persist
    queries_used = 0
    pages_read = 0
    jobs_found = 0
    persisted_ids: list[str] = []
    err_text = None
    run_status = "ok"
    try:
        result = scout_graph.invoke(
            {
                "client": client,
                "intent": intent,
                "warnings": [],
            }
        )
        queries_used = int(result.get("queries_used") or 0)
        pages_read = int(result.get("pages_read") or 0)
        persisted_ids = list(result.get("persisted_ids") or [])
        jobs_found = len(persisted_ids)
        err_text = result.get("error")
        run_status = "error" if err_text and not jobs_found else "ok"
    except Exception as exc:  # noqa: BLE001
        run_status = "error"
        err_text = f"{type(exc).__name__}: {str(exc)[:180]}"

    # Phase C (short write tx): finalize AgentRun & AgentWatch timestamps
    with Session.begin() as tx:
        finished = now()
        run_row = tx.get(AgentRun, run_id)
        run_row.queries_used = queries_used
        run_row.pages_read = pages_read
        run_row.jobs_found = jobs_found
        run_row.error = err_text
        run_row.status = run_status
        run_row.finished = finished

        watch_row = tx.get(AgentWatch, watch_id)
        if watch_row:
            watch_row.last_run = finished
            watch_row.next_run = finished + cadence_hours * 3600
            watch_row.last_status = run_status
            watch_row.last_found = jobs_found

    # Phase D: literal matching first, then reverse vector RAG for semantic-only matches
    if jobs_found > 0:
        from . import vector_rag

        with worker.matching_lock, Session.begin() as tx:
            u = tx.get(User, user_id)
            if u and u.active:
                worker.alert_matches(tx, u, worker.open_jobs(tx, u.id, compact=True))
                companion.sync_user_auto_reminders(tx, u)
        vector_rag.reverse_match_many(persisted_ids)

    return run_row, watch_row


def run_due_watches(stop=None) -> int:
    """Poll due enabled AgentWatch rows and run each in isolation."""
    if not search_providers.configured()[0]:
        return 0
    executed = 0
    with Session() as db:
        due_ids = list(
            db.scalars(
                select(AgentWatch.id)
                .where(
                    AgentWatch.enabled.is_(True),
                    or_(
                        AgentWatch.next_run.is_(None),
                        AgentWatch.next_run <= now(),
                    ),
                )
                .order_by(AgentWatch.next_run)
                .limit(20)
            )
        )
    for wid in due_ids:
        if stop and stop.is_set():
            break
        try:
            run_watch(wid, trigger="scheduled")
            executed += 1
        except (
            LookupError,
            QuotaExceeded,
            search_providers.BudgetExceeded,
            search_providers.SearchNotConfigured,
        ):
            continue
        except Exception as exc:  # noqa: BLE001
            log.warning("Scout watch #%s failed: %s", wid, type(exc).__name__)
    return executed
