"""Reverse Streaming RAG: embed incoming public jobs and query user vectors (pgvector or numpy)."""

import hashlib
import logging
import os
import threading
from collections import OrderedDict
from urllib.parse import urlsplit

import httpx
import numpy as np
from sqlalchemy import delete, or_, select, text
from sqlalchemy.exc import IntegrityError

from . import career_ai, matching, messaging, net_guard
from .db import (
    AgentWatch,
    Job,
    JobVector,
    Notice,
    Session,
    User,
    UserVector,
    has_pgvector,
    now,
)
from .sources import today

log = logging.getLogger("jobwatch.vector_rag")

EMBED_DIM = 768
backfill_lock = threading.Lock()
_qcache_lock = threading.Lock()
_qcache: OrderedDict[str, tuple[int, list[float]]] = OrderedDict()
_QCACHE_MAX = 128
_QCACHE_TTL = 600


def clear_query_cache() -> None:
    with _qcache_lock:
        _qcache.clear()


def embeddings_url() -> str | None:
    """Return configured OpenAI-compatible HTTPS embeddings URL, or None when disabled."""
    mode = (os.getenv("JOB_AI_PROVIDER", "local") or "").strip().lower()
    api_key = (os.getenv("JOB_AI_KEY") or "").strip()
    if mode != "openai" or not api_key:
        return None
    explicit = (os.getenv("JOB_EMBED_URL") or "").strip()
    if explicit:
        url = explicit
    else:
        ai_url = (os.getenv("JOB_AI_URL") or "").strip()
        if not ai_url:
            return None
        if "/chat/completions" in ai_url:
            url = ai_url.replace("/chat/completions", "/embeddings")
        elif ai_url.rstrip("/").endswith("/embeddings"):
            url = ai_url
        else:
            url = ai_url.rstrip("/") + "/embeddings"
    if urlsplit(url).query:
        return None
    try:
        return net_guard.validate_public_url(url, resolve_dns=False)
    except net_guard.UnsafeURL:
        return None


def _normalize_vector(raw) -> list[float] | None:
    if not isinstance(raw, list) or len(raw) != EMBED_DIM:
        return None
    arr = np.asarray(raw, dtype=np.float32)
    if arr.shape != (EMBED_DIM,) or not np.all(np.isfinite(arr)):
        return None
    norm = float(np.linalg.norm(arr))
    if norm <= 0.0 or not np.isfinite(norm):
        return None
    arr = arr / norm
    return [round(float(x), 6) for x in arr.tolist()]


def embed_texts(texts: list[str]) -> list[list[float]] | None:
    """Embed texts into normalized 768-dim float vectors via OpenAI-compatible HTTPS API."""
    if not texts:
        return []
    url = embeddings_url()
    if not url:
        return None
    cleaned = [" ".join(str(t or "").split())[:2000] for t in texts]
    if any(not t for t in cleaned):
        return None
    model = (os.getenv("JOB_EMBED_MODEL") or "gemini-embedding-001").strip() or "gemini-embedding-001"
    headers = {"Authorization": "Bearer " + os.environ["JOB_AI_KEY"].strip()}
    if os.getenv("CF_AIG_TOKEN"):
        headers["cf-aig-authorization"] = "Bearer " + os.environ["CF_AIG_TOKEN"].strip()
    payload = {
        "model": model,
        "input": cleaned,
        "dimensions": EMBED_DIM,
    }
    try:
        with httpx.Client(
            trust_env=False, follow_redirects=False, timeout=20.0
        ) as client:
            resp = client.post(url, headers=headers, json=payload)
            resp.raise_for_status()
            data = resp.json()
        items = data.get("data")
        if not isinstance(items, list) or len(items) != len(cleaned):
            return None
        items = sorted(items, key=lambda x: int(x.get("index", 0)))
        out: list[list[float]] = []
        for item in items:
            vec = _normalize_vector(item.get("embedding"))
            if vec is None:
                return None
            out.append(vec)
        return out
    except (httpx.HTTPError, ValueError, KeyError, TypeError) as exc:
        log.warning("Embedding API call failed: %s", type(exc).__name__)
        return None


def user_text_for_embedding(profile: dict | None) -> str:
    """Build strictly zero-PII intent text from profile fields only."""
    p = profile or {}
    parts: list[str] = []
    sector = str(p.get("sector") or "").strip().lower()
    if sector in ("govt", "private"):
        parts.append(f"Sector: {sector}")
    subjects = [str(s).strip()[:60] for s in (p.get("subjects") or []) if str(s).strip()]
    if subjects:
        parts.append("Subjects: " + ", ".join(subjects[:12]))
    degree = str(p.get("degree") or "").strip()[:100]
    if degree:
        parts.append(f"Degree: {degree}")
    skills = [str(s).strip()[:50] for s in (p.get("skills") or []) if str(s).strip()]
    if skills:
        parts.append("Skills: " + ", ".join(skills[:25]))
    location = str(p.get("location") or "").strip()[:80]
    if location:
        parts.append(f"Location: {location}")
    keywords = [str(k).strip()[:60] for k in (p.get("keywords") or []) if str(k).strip()]
    if keywords:
        parts.append("Keywords: " + ", ".join(keywords[:15]))
    raw_goal = str(p.get("goal_prompt") or "").strip()[:500]
    if raw_goal:
        safe_goal = " ".join(career_ai.redact_pii(raw_goal).split())
        if safe_goal:
            parts.append(f"Goal: {safe_goal}")
    # Require at least one semantic field beyond bare sector
    if not any((subjects, degree, skills, location, keywords, raw_goal)):
        return ""
    return " | ".join(parts)[:1200]


def job_text_for_embedding(job) -> str:
    """Build public job text from public title, org, sector, location, info, and verified quote."""
    parts: list[str] = []
    if getattr(job, "title", None):
        parts.append(str(job.title).strip())
    if getattr(job, "org", None):
        parts.append(str(job.org).strip())
    if getattr(job, "sector", None):
        parts.append(f"Sector: {job.sector}")
    if getattr(job, "location", None):
        parts.append(f"Location: {job.location}")
    if getattr(job, "info", None):
        parts.append(str(job.info).strip()[:400])
    analysis = getattr(job, "analysis", None)
    ev = analysis.pdf if analysis and analysis.pdf else {}
    if ev.get("status") == "evidence" and ev.get("quote"):
        parts.append(str(ev["quote"]).strip()[:500])
    return " | ".join(p for p in parts if p)[:1200]


def _pgvec_literal(vec: list[float]) -> str:
    return "[" + ",".join(f"{float(v):.6f}" for v in vec) + "]"


def _fingerprint(content: str) -> str:
    return hashlib.sha256(content.encode("utf-8")).hexdigest()


def upsert_job_vector(job_id: str) -> list[float] | None:
    """Embed a public open job if changed, outside any DB write lock."""
    if not embeddings_url():
        return None
    # Phase A (short read): inspect job and cached vector
    with Session() as rdb:
        job = rdb.get(Job, job_id)
        if (
            not job
            or job.scope != "public"
            or job.deadline < today()
            or (job.closes and job.closes <= now())
        ):
            return None
        content = job_text_for_embedding(job)
        if not content:
            return None
        fp = _fingerprint(content)
        existing = rdb.get(JobVector, job_id)
        if (
            existing
            and existing.fingerprint == fp
            and isinstance(existing.vec_json, list)
            and len(existing.vec_json) == EMBED_DIM
        ):
            return list(existing.vec_json)

    # Phase B (NO open DB transaction): call embeddings endpoint
    vecs = embed_texts([content])
    if not vecs:
        return None
    vec = vecs[0]

    # Phase C (short write tx): persist vec_json + optional pgvector column
    with Session.begin() as wdb:
        if not wdb.get(Job, job_id):
            return None
        ts = now()
        try:
            with wdb.begin_nested():
                wdb.merge(
                    JobVector(
                        job_id=job_id,
                        fingerprint=fp,
                        vec_json=vec,
                        updated=ts,
                    )
                )
                wdb.flush()
        except IntegrityError:
            row = wdb.get(JobVector, job_id)
            if row:
                row.fingerprint = fp
                row.vec_json = vec
                row.updated = ts
                wdb.flush()
        if has_pgvector():
            wdb.execute(
                text(
                    "UPDATE job_vectors SET embedding = CAST(:vec AS vector(768)) "
                    "WHERE job_id = :jid"
                ),
                {"vec": _pgvec_literal(vec), "jid": job_id},
            )
    return vec


def sync_user_vector(user_id: int) -> bool:
    """Embed a user's anonymized profile + active watch prompts outside any DB write lock."""
    if not embeddings_url():
        return False
    # Phase A (short read)
    with Session() as rdb:
        user = rdb.get(User, user_id)
        if not user or not user.active:
            return False
        profile = dict(user.profile or {})
        watch_prompts = [
            str(p).strip()[:200]
            for p in rdb.scalars(
                select(AgentWatch.prompt).where(
                    AgentWatch.user_id == user_id, AgentWatch.enabled.is_(True)
                )
            )
            if p and str(p).strip()
        ]
        if watch_prompts:
            base_goal = str(profile.get("goal_prompt") or "").strip()
            combined = " · ".join(
                dict.fromkeys([*(x for x in (base_goal,) if x), *watch_prompts[:3]])
            )
            profile["goal_prompt"] = combined[:500]
        content = user_text_for_embedding(profile)
        existing = rdb.get(UserVector, user_id)
        if not content:
            has_existing = existing is not None
        else:
            fp = _fingerprint(content)
            if (
                existing
                and existing.fingerprint == fp
                and isinstance(existing.vec_json, list)
                and len(existing.vec_json) == EMBED_DIM
            ):
                return True
            has_existing = False

    if not content:
        if has_existing:
            with Session.begin() as wdb:
                wdb.execute(delete(UserVector).where(UserVector.user_id == user_id))
        return False

    # Phase B (NO open DB transaction)
    vecs = embed_texts([content])
    if not vecs:
        return False
    vec = vecs[0]

    # Phase C (short write tx)
    with Session.begin() as wdb:
        if not wdb.get(User, user_id):
            return False
        ts = now()
        try:
            with wdb.begin_nested():
                wdb.merge(
                    UserVector(
                        user_id=user_id,
                        fingerprint=fp,
                        vec_json=vec,
                        updated=ts,
                    )
                )
                wdb.flush()
        except IntegrityError:
            row = wdb.get(UserVector, user_id)
            if row:
                row.fingerprint = fp
                row.vec_json = vec
                row.updated = ts
                wdb.flush()
        if has_pgvector():
            wdb.execute(
                text(
                    "UPDATE user_vectors SET embedding = CAST(:vec AS vector(768)) "
                    "WHERE user_id = :uid"
                ),
                {"vec": _pgvec_literal(vec), "uid": user_id},
            )
    return True


def sync_user_vector_async(user_id: int) -> None:
    """Fire-and-forget daemon sync for a user vector when embeddings are enabled."""
    if not embeddings_url():
        return

    def _run():
        try:
            sync_user_vector(user_id)
        except Exception as exc:  # noqa: BLE001 - never crash background sync thread
            log.warning("Async user vector sync failed: %s", type(exc).__name__)

    threading.Thread(target=_run, daemon=True).start()


def _top_user_candidates(
    job_vec: list[float], *, threshold: float = 0.72, limit: int = 50
) -> list[tuple[int, float]]:
    if has_pgvector():
        with Session() as rdb:
            rows = rdb.execute(
                text(
                    "SELECT user_id, 1 - (embedding <=> CAST(:vec AS vector(768))) AS sim "
                    "FROM user_vectors "
                    "WHERE embedding IS NOT NULL "
                    "AND 1 - (embedding <=> CAST(:vec AS vector(768))) >= :thr "
                    "ORDER BY embedding <=> CAST(:vec AS vector(768)) "
                    "LIMIT :lim"
                ),
                {"vec": _pgvec_literal(job_vec), "thr": float(threshold), "lim": int(limit)},
            ).all()
            return [(int(uid), float(sim)) for uid, sim in rows]

    q = np.asarray(job_vec, dtype=np.float32)
    qn = float(np.linalg.norm(q))
    if qn <= 0.0:
        return []
    q = q / qn
    with Session() as rdb:
        rows = list(rdb.execute(select(UserVector.user_id, UserVector.vec_json)))
    scored: list[tuple[int, float]] = []
    for uid, raw_v in rows:
        if not isinstance(raw_v, list) or len(raw_v) != EMBED_DIM:
            continue
        v = np.asarray(raw_v, dtype=np.float32)
        vn = float(np.linalg.norm(v))
        if vn <= 0.0 or not np.isfinite(vn):
            continue
        sim = float(np.dot(q, v / vn))
        if sim >= threshold:
            scored.append((int(uid), sim))
    scored.sort(key=lambda x: x[1], reverse=True)
    return scored[:limit]


def reverse_match_job(job_id: str, *, threshold: float = 0.72) -> int:
    """Embed a newly arrived public job and alert semantically matching eligible users."""
    from . import worker

    if not embeddings_url():
        return 0
    job_vec = upsert_job_vector(job_id)
    if not job_vec:
        return 0
    candidates = _top_user_candidates(job_vec, threshold=threshold, limit=50)
    if not candidates:
        return 0

    alerted = 0
    with worker.matching_lock, Session.begin() as tx:
        job = tx.get(Job, job_id)
        if (
            not job
            or job.scope != "public"
            or job.deadline < today()
            or (job.closes and job.closes <= now())
        ):
            return 0
        analysis = getattr(job, "analysis", None)
        ev = analysis.pdf if analysis and analysis.pdf else {}
        quote = ev.get("quote", "") if ev.get("status") == "evidence" else ""
        eff_grade = job.grade or (ev.get("grade") if quote else None)

        for uid, sim in candidates:
            u = tx.get(User, uid)
            if not u or not u.active or not u.profile or not u.profile.get("alerts"):
                continue
            p = u.profile
            # Hard safety gate: never bypass sector, govt grade, location, CGPA, experience, or age blocks
            if p.get("sector", "all") not in ("all", job.sector):
                continue
            if (
                job.sector == "govt"
                and p.get("grade")
                and eff_grade
                and eff_grade != p["grade"]
            ):
                continue
            full_res = matching.assess(job, p)
            constraint_res = matching.assess(job, {**p, "subjects": [], "keywords": []})
            if full_res["blocked"] or not matching.should_notify(constraint_res, p):
                continue
            already = tx.scalar(
                select(Notice.id).where(
                    Notice.user_id == u.id,
                    Notice.kind == "match",
                    Notice.job_id == job.id,
                )
            )
            if already:
                continue
            pct = max(0, min(100, round(sim * 100)))
            prefix = "Check requirements · " if constraint_res["review"] else ""
            messaging.notify(
                tx,
                u,
                f"match:{job.id}",
                "match",
                f"{prefix}AI Match · {job.title}",
                f"{prefix}AI Vector Match ({pct}%)\n{worker.job_text(job)}",
                job,
                external=True,
            )
            alerted += 1
    return alerted


def reverse_match_many(job_ids: list[str], *, threshold: float = 0.72) -> int:
    """Safely run reverse_match_job for a bounded batch of newly ingested public jobs."""
    if not job_ids or not embeddings_url():
        return 0
    total = 0
    for jid in list(dict.fromkeys(job_ids))[:20]:
        try:
            total += reverse_match_job(jid, threshold=threshold)
        except Exception as exc:  # noqa: BLE001 - isolate individual vector match errors
            log.warning("Reverse match failed for %s: %s", jid, type(exc).__name__)
    return total


def backfill_open_jobs(batch_size: int = 25, max_jobs: int = 150) -> dict:
    """Batch-embed open public jobs missing a fresh JobVector without holding DB locks during I/O."""
    if not embeddings_url():
        return {"checked": 0, "embedded": 0, "skipped": 0, "remaining": 0}
    if not backfill_lock.acquire(blocking=False):
        return {"checked": 0, "embedded": 0, "skipped": 0, "remaining": 0}
    try:
        chunk_sz = max(1, min(50, int(batch_size or 25)))
        cap = max(1, min(1000, int(max_jobs or 150)))
        cur_today = today()
        cur_ts = now()
        pg = has_pgvector()

        # Phase A (short read): inspect open public jobs & existing JobVector fingerprints
        with Session() as rdb:
            open_list = list(
                rdb.scalars(
                    select(Job)
                    .where(
                        Job.scope == "public",
                        Job.deadline >= cur_today,
                        or_(Job.closes.is_(None), Job.closes > cur_ts),
                    )
                    .order_by(Job.first_seen.desc(), Job.id)
                )
            )
            if pg:
                existing_fp = {
                    str(jid): str(fp)
                    for jid, fp in rdb.execute(
                        text(
                            "SELECT job_id, fingerprint FROM job_vectors WHERE embedding IS NOT NULL"
                        )
                    )
                }
            else:
                existing_fp = {
                    str(jid): str(fp)
                    for jid, fp in rdb.execute(
                        select(JobVector.job_id, JobVector.fingerprint)
                    )
                }

        stale: list[tuple[str, str, str]] = []
        skipped = 0
        for job in open_list:
            content = job_text_for_embedding(job)
            if not content:
                skipped += 1
                continue
            fp = _fingerprint(content)
            if existing_fp.get(job.id) == fp:
                skipped += 1
                continue
            stale.append((job.id, fp, content))

        todo = stale[:cap]
        remaining = max(0, len(stale) - len(todo))
        embedded = 0

        # Phase B & C: embed in chunks with ZERO open DB lock, then short write tx per chunk
        for start in range(0, len(todo), chunk_sz):
            batch = todo[start : start + chunk_sz]
            vecs = embed_texts([c[2] for c in batch])
            if not vecs or len(vecs) != len(batch):
                remaining += len(todo) - start
                break
            ts = now()
            with Session.begin() as wdb:
                for (jid, fp, _content), vec in zip(batch, vecs, strict=True):
                    if not wdb.get(Job, jid):
                        continue
                    try:
                        with wdb.begin_nested():
                            wdb.merge(
                                JobVector(
                                    job_id=jid,
                                    fingerprint=fp,
                                    vec_json=vec,
                                    updated=ts,
                                )
                            )
                            wdb.flush()
                    except IntegrityError:
                        row = wdb.get(JobVector, jid)
                        if row:
                            row.fingerprint = fp
                            row.vec_json = vec
                            row.updated = ts
                            wdb.flush()
                    if pg:
                        wdb.execute(
                            text(
                                "UPDATE job_vectors SET embedding = CAST(:vec AS vector(768)) "
                                "WHERE job_id = :jid"
                            ),
                            {"vec": _pgvec_literal(vec), "jid": jid},
                        )
                    embedded += 1

        return {
            "checked": len(open_list),
            "embedded": embedded,
            "skipped": skipped,
            "remaining": remaining,
        }
    finally:
        backfill_lock.release()


def _query_embed_cached(query: str) -> list[float] | None:
    norm_key = " ".join((query or "").strip().lower().split())[:160]
    if not norm_key:
        return None
    ts = now()
    with _qcache_lock:
        hit = _qcache.get(norm_key)
        if hit and (ts - hit[0]) < _QCACHE_TTL:
            _qcache.move_to_end(norm_key)
            return hit[1]
    vecs = embed_texts([query.strip()[:160]])
    if not vecs:
        return None
    vec = vecs[0]
    with _qcache_lock:
        _qcache[norm_key] = (now(), vec)
        _qcache.move_to_end(norm_key)
        while len(_qcache) > _QCACHE_MAX:
            _qcache.popitem(last=False)
    return vec


def search_jobs_semantic(
    query: str,
    *,
    sector: str = "all",
    limit: int = 24,
    min_sim: float = 0.52,
) -> dict:
    """Search open public jobs semantically using pgvector HNSW or vectorized NumPy fallback."""
    pg = has_pgvector()
    backend = "pgvector" if pg else "numpy"
    if not embeddings_url():
        return {"enabled": False, "backend": backend, "hits": []}

    qvec = _query_embed_cached(query)
    if not qvec:
        return {"enabled": True, "backend": backend, "hits": []}

    cur_today = today()
    cur_ts = now()
    lim = max(1, min(50, int(limit or 24)))
    sec = sector if sector in ("govt", "private") else "all"

    if pg:
        with Session() as rdb:
            rows = rdb.execute(
                text(
                    "SELECT j.id, 1 - (jv.embedding <=> CAST(:vec AS vector(768))) AS sim "
                    "FROM job_vectors jv "
                    "JOIN jobs j ON j.id = jv.job_id "
                    "WHERE j.scope = 'public' "
                    "AND j.deadline >= :today "
                    "AND (j.closes IS NULL OR j.closes > :now_ts) "
                    "AND (:sector = 'all' OR j.sector = :sector) "
                    "AND jv.embedding IS NOT NULL "
                    "ORDER BY jv.embedding <=> CAST(:vec AS vector(768)) "
                    "LIMIT :lim"
                ),
                {
                    "vec": _pgvec_literal(qvec),
                    "today": cur_today,
                    "now_ts": cur_ts,
                    "sector": sec,
                    "lim": lim,
                },
            ).all()
        hits = [
            {"job_id": str(jid), "score": max(0, min(100, round(float(sim) * 100)))}
            for jid, sim in rows
            if float(sim) >= min_sim
        ]
        return {"enabled": True, "backend": backend, "hits": hits}

    # SQLite / fallback: vectorized NumPy cosine similarity
    q = np.asarray(qvec, dtype=np.float32)
    qn = float(np.linalg.norm(q))
    if qn <= 0.0:
        return {"enabled": True, "backend": backend, "hits": []}
    q = q / qn

    with Session() as rdb:
        stmt = (
            select(JobVector.job_id, JobVector.vec_json)
            .join(Job, Job.id == JobVector.job_id)
            .where(
                Job.scope == "public",
                Job.deadline >= cur_today,
                or_(Job.closes.is_(None), Job.closes > cur_ts),
            )
        )
        if sec != "all":
            stmt = stmt.where(Job.sector == sec)
        raw_rows = list(rdb.execute(stmt))

    jids: list[str] = []
    vecs_list: list[list[float]] = []
    for jid, raw_v in raw_rows:
        if isinstance(raw_v, list) and len(raw_v) == EMBED_DIM:
            jids.append(str(jid))
            vecs_list.append(raw_v)
    if not jids:
        return {"enabled": True, "backend": backend, "hits": []}

    mat = np.asarray(vecs_list, dtype=np.float32)
    norms = np.linalg.norm(mat, axis=1)
    valid_mask = np.isfinite(norms) & (norms > 0.0)
    if not np.any(valid_mask):
        return {"enabled": True, "backend": backend, "hits": []}
    mat = mat[valid_mask] / norms[valid_mask, None]
    valid_jids = [jids[i] for i in range(len(jids)) if valid_mask[i]]
    sims = mat @ q
    order = np.argsort(sims)[::-1]
    hits = []
    for idx in order[:lim]:
        sim_val = float(sims[idx])
        if sim_val < min_sim:
            break
        hits.append(
            {
                "job_id": valid_jids[int(idx)],
                "score": max(0, min(100, round(sim_val * 100))),
            }
        )
    return {"enabled": True, "backend": backend, "hits": hits}
