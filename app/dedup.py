"""Canonical cross-source deduplication and trust-tier URL promotion for public jobs."""

import re
from collections import defaultdict
from datetime import date
from urllib.parse import parse_qsl, urlencode, urlsplit, urlunsplit

from sqlalchemy import or_, select, text
from sqlalchemy.orm import defer, lazyload

from . import facets, scam_guard
from .db import Job, now
from .sources import normalize, today

TRUST_RANK = {"official": 3, "portal": 2, "social": 1}

_ORG_ALIASES = {
    "du": "university of dhaka",
    "dhaka university": "university of dhaka",
    "ঢাকা বিশ্ববিদ্যালয়": "university of dhaka",
    "ঢাকা বিশ্ববিদ্যালয়": "university of dhaka",
    "ঢাবি": "university of dhaka",
    "buet": "buet",
    "bangladesh university of engineering and technology": "buet",
    "বুয়েট": "buet",
    "bb": "bangladesh bank",
    "bangladesh bank": "bangladesh bank",
    "বাংলাদেশ ব্যাংক": "bangladesh bank",
    "bitac": "bitac",
    "বিটাক": "bitac",
    normalize("বাংলাদেশ শিল্প কারিগরি সহায়তা কেন্দ্র"): "bitac",
    "bangladesh industrial technical assistance center": "bitac",
    "brac": "brac",
    "ব্র্যাক": "brac",
    "icddrb": "icddr,b",
    "icddr,b": "icddr,b",
    "আইসিডিডিআর,বি": "icddr,b",
    "unicef": "unicef",
    "unicef bangladesh": "unicef",
    "ইউনিসেফ": "unicef",
    "bpsc": "bpsc",
    "bangladesh public service commission": "bpsc",
    "বাংলাদেশ সরকারি কর্ম কমিশন": "bpsc",
    "gp": "grameenphone",
    "grameenphone": "grameenphone",
    "গ্রামীণফোন": "grameenphone",
    "bkash": "bkash",
    "বিকাশ": "bkash",
    "robi": "robi",
    "robi axiata": "robi",
    "banglalink": "banglalink",
}

_ORG_SUFFIX_RE = re.compile(
    r"\b(?:limited|ltd\.?|plc\.?|inc\.?|pvt\.?|private|corp\.?|corporation|bangladesh|bd)\b",
    re.IGNORECASE,
)

_TITLE_STOPWORDS = {
    "a",
    "an",
    "and",
    "at",
    "for",
    "in",
    "of",
    "on",
    "or",
    "the",
    "to",
    "job",
    "jobs",
    "circular",
    "vacancy",
    "hiring",
    "urgent",
    "post",
    "position",
    "recruitment",
    "নিয়োগ",
    "নিয়োগ",
    "বিজ্ঞপ্তি",
    "পদ",
    "পদের",
    "চাকরি",
}

_TRACKING_PARAMS = {
    "fbclid",
    "gclid",
    "ref",
    "ref_src",
    "source",
    "mc_cid",
    "mc_eid",
}


def canonical_org(org: str) -> str:
    norm = normalize(org or "")
    if norm in _ORG_ALIASES:
        return _ORG_ALIASES[norm]
    stripped = _ORG_SUFFIX_RE.sub(" ", norm)
    stripped = re.sub(r"[^a-z0-9\u0980-\u09ff]+", " ", stripped).strip()
    stripped = " ".join(stripped.split())
    return _ORG_ALIASES.get(stripped, stripped or norm)


def canonical_url(url: str) -> str:
    raw = (url or "").strip()
    if not raw:
        return ""
    parts = urlsplit(raw)
    scheme = parts.scheme.lower()
    netloc = parts.netloc.lower()
    path = parts.path.rstrip("/")
    filtered_q = [
        (k, v)
        for k, v in parse_qsl(parts.query, keep_blank_values=False)
        if not k.lower().startswith("utm_") and k.lower() not in _TRACKING_PARAMS
    ]
    query = urlencode(sorted(filtered_q))
    return urlunsplit((scheme, netloc, path, query, ""))


def title_tokens(title: str) -> set[str]:
    norm = normalize(title or "")
    for phrase in ("এসিস্ট্যান্ট প্রোগ্রামার", "সহকারী প্রোগ্রামার", "অ্যাসিস্ট্যান্ট প্রোগ্রামার"):
        norm = norm.replace(phrase, "assistant programmer")
    tokens = re.findall(r"[a-z0-9\u0980-\u09ff]+", norm)
    filtered = {t for t in tokens if len(t) >= 2 and t not in _TITLE_STOPWORDS}
    return filtered or set(tokens)


def jaccard(a: set[str], b: set[str]) -> float:
    if not a or not b:
        return 0.0
    union = a | b
    return len(a & b) / len(union) if union else 0.0


def deadlines_close(d1: str, d2: str, max_days: int = 2) -> bool:
    try:
        dt1 = date.fromisoformat(d1)
        dt2 = date.fromisoformat(d2)
    except (TypeError, ValueError):
        return False
    return abs((dt1 - dt2).days) <= max_days


def _append_seen(existing_list: list | None, source: str, url: str) -> list[dict]:
    items = [dict(x) for x in (existing_list or []) if isinstance(x, dict)]
    norm_u = canonical_url(url)
    entry = {"source": (source or "")[:100], "url": (url or "")[:1000]}
    if not entry["source"] and not entry["url"]:
        return items[:8]
    for cur in items:
        if cur.get("source") == entry["source"] and canonical_url(cur.get("url", "")) == norm_u:
            return items[:8]
    items.append(entry)
    return items[:8]


def _host_of(url: str) -> str:
    return (urlsplit((url or "").strip()).hostname or "").lower().rstrip(".")


def _lock_catalog(db):
    # Serialize only the read/merge/write transaction across PostgreSQL workers.
    if db.get_bind().dialect.name == "postgresql":
        db.execute(text("SELECT pg_advisory_xact_lock(74820193)"))


def _index_job(job):
    job.org_key = canonical_org(job.org or "")
    job.url_key = canonical_url(job.url or "")


def _candidates():
    # Matching uses only listing fields, never the OCR evidence or the full excerpt.
    return select(Job).options(lazyload(Job.analysis), defer(Job.raw_excerpt))


def upsert_batch(db, rows):
    """Read candidates once per board, including legacy jobs without normalized keys."""
    if not rows:
        return [], 0
    _lock_catalog(db)
    ids = {r["id"] for r in rows}
    orgs = {canonical_org(r.get("org", "")) for r in rows}
    urls = {canonical_url(r.get("url", "")) for r in rows}
    by_id, by_org, by_url = {}, defaultdict(dict), defaultdict(dict)

    def add(job):
        _index_job(job)
        by_id[job.id] = job
        by_org[job.org_key][job.id] = job
        by_url[job.url_key][job.id] = job

    for job in db.scalars(_candidates().where(
        Job.scope == "public",
        or_(Job.id.in_(ids), (Job.deadline >= today()) & or_(
            Job.org_key.is_(None), Job.org_key.in_(orgs), Job.url_key.in_(urls)
        )),
    )):
        add(job)
    fresh, merged = [], 0
    for row in rows:
        org = canonical_org(row.get("org", ""))
        url = canonical_url(row.get("url", ""))
        candidates = {**by_url[url], **by_org[org]}
        job, created, _ = upsert_canonical_job(
            db, row, batch=(by_id.get(row["id"]), candidates.values())
        )
        if job is not None:
            add(job)
            if created:
                fresh.append(job.id)
            elif job.id != row["id"] or job.source != row["source"]:
                merged += 1
    return fresh, merged


def upsert_canonical_job(db, row: dict, *, batch=None) -> tuple[Job | None, bool, bool]:
    """Insert or cross-source merge a job. Returns (job, is_new, was_merged).

    Never merges across scope='personal' jobs or leaks personal captures into public catalog.
    Promotes higher-trust URLs (official > portal > social) while preserving provenance in also_seen_on.
    """
    from . import worker

    extracted_facets = facets.extract_facets(
        row.get("title") or "",
        info=row.get("info") or "",
        location=row.get("location") or "",
        raw_text=row.get("raw_excerpt") or "",
    )

    scope = row.get("scope") or "public"
    if scope != "public":
        # Personal jobs are strictly owner-isolated and never participate in public dedup
        existing = db.get(Job, row["id"])
        if existing:
            for k, v in row.items():
                if hasattr(Job, k):
                    setattr(existing, k, v)
            for fk in ("work_mode", "seniority", "salary_text"):
                val = (row.get(fk) or extracted_facets.get(fk) or "").strip()
                if not getattr(existing, fk, "") and val:
                    setattr(existing, fk, val)
            existing.last_seen = now()
            db.flush()
            return existing, False, False
        if row["deadline"] < today() or (row.get("closes") and row["closes"] <= now()):
            return None, False, False
        clean_personal = {k: v for k, v in row.items() if hasattr(Job, k)}
        for fk in ("work_mode", "seniority", "salary_text"):
            if not clean_personal.get(fk):
                clean_personal[fk] = extracted_facets.get(fk, "")
        job = Job(**clean_personal)
        db.add(job)
        db.flush()
        return job, True, False

    cur_today = today()
    if row["deadline"] < cur_today or (row.get("closes") and row["closes"] <= now()):
        return None, False, False

    incoming_url = (row.get("url") or "").strip()
    incoming_source = (row.get("source") or "").strip()
    incoming_origin = (row.get("origin_kind") or "feed").strip()
    incoming_tier = row.get("trust_tier") or scam_guard.trust_tier_for(
        incoming_url, source=incoming_source, origin_kind=incoming_origin
    )
    incoming_flags = list(row.get("scam_flags") or [])

    # 1. Exact ID lookup (public only)
    match: Job | None = None
    if batch is None:
        _lock_catalog(db)
        by_id = db.get(Job, row["id"], options=[lazyload(Job.analysis), defer(Job.raw_excerpt)])
    else:
        by_id, candidates = batch
    if by_id and by_id.scope == "public":
        match = by_id

    # 2. Canonical URL or cross-source fuzzy match across open public jobs
    if match is None:
        in_curl = canonical_url(incoming_url)
        in_org = canonical_org(row.get("org", ""))
        in_tokens = title_tokens(row.get("title", ""))
        in_host = _host_of(incoming_url)

        open_public = candidates if batch is not None else list(
            db.scalars(
                _candidates().where(
                    Job.scope == "public",
                    Job.deadline >= cur_today,
                    or_(Job.org_key.is_(None), Job.org_key == in_org, Job.url_key == in_curl),
                )
            )
        )
        for cand in open_public:
            if cand.deadline < cur_today:
                continue
            if cand.grade and row.get("grade") and cand.grade != row["grade"]:
                continue
            cand_curl = canonical_url(cand.url or "")
            if in_curl and cand_curl and in_curl == cand_curl:
                # One circular / PDF often advertises dozens of separate roles.
                if in_org == canonical_org(cand.org) and normalize(row["title"]) == normalize(cand.title):
                    match = cand
                    break
                continue
            if not in_org or not in_tokens:
                continue
            # Keep distinct detail pages on the same official/portal host separate
            cand_host = _host_of(cand.url or "")
            if in_host and cand_host and in_host == cand_host and in_curl != cand_curl:
                continue
            loc1, loc2 = normalize(cand.location or ""), normalize(row.get("location") or "")
            if loc1 and loc2 and loc1 != loc2 and "bangladesh" not in (loc1, loc2):
                continue
            if (
                canonical_org(cand.org or "") == in_org
                and deadlines_close(cand.deadline, row["deadline"], 2)
                and jaccard(title_tokens(cand.title or ""), in_tokens) >= 0.80
            ):
                match = cand
                break

    if match is not None:
        old_deadline = (match.deadline, match.closes)
        same_primary = (by_id is not None) or (
            bool(incoming_url)
            and canonical_url(incoming_url) == canonical_url(match.url or "")
        )
        existing_tier = match.trust_tier or scam_guard.trust_tier_for(
            match.url or "", source=match.source or "", origin_kind=match.origin_kind or ""
        )
        in_rank = TRUST_RANK.get(incoming_tier, 1)
        ex_rank = TRUST_RANK.get(existing_tier, 2)

        seen_list = list(match.also_seen_on or [])
        if in_rank > ex_rank and incoming_url:
            # Promote higher-trust source/URL and archive previous provenance in also_seen_on
            seen_list = _append_seen(seen_list, match.source or "", match.url or "")
            match.url = incoming_url
            match.source = incoming_source or match.source
            match.title = row.get("title") or match.title
            match.org = row.get("org") or match.org
            match.trust_tier = incoming_tier
            match.trust = row.get("trust") or "verified"
            if incoming_origin:
                match.origin_kind = incoming_origin
            if row.get("deadline"):
                match.deadline = row["deadline"]
            if row.get("closes") is not None:
                match.closes = row["closes"]
        elif same_primary and in_rank >= ex_rank:
            # Same-source / same-URL refresh updates revised deadlines and fresh metadata
            if row.get("deadline"):
                match.deadline = row["deadline"]
            if "closes" in row:
                match.closes = row["closes"]
            if row.get("title"):
                match.title = row["title"]
            if row.get("org"):
                match.org = row["org"]
            if row.get("info"):
                match.info = row["info"]
            if row.get("location"):
                match.location = row["location"]
            if by_id and incoming_url and incoming_source == match.source:
                match.url = incoming_url
            if row.get("sector") == "govt":
                match.sector = "govt"
            if incoming_source and incoming_source != match.source:
                seen_list = _append_seen(seen_list, incoming_source, incoming_url)
        else:
            # Record alternate discovery source in also_seen_on if distinct
            if (
                canonical_url(incoming_url) != canonical_url(match.url or "")
                or incoming_source != (match.source or "")
            ):
                seen_list = _append_seen(seen_list, incoming_source, incoming_url)

        match.also_seen_on = seen_list
        if not match.grade and row.get("grade"):
            match.grade = row["grade"]
        if not match.location and row.get("location"):
            match.location = row["location"]
        if (not match.info or len(row.get("info") or "") > len(match.info)) and row.get("info"):
            match.info = row["info"]
        if row.get("raw_excerpt") and not match.raw_excerpt:
            match.raw_excerpt = row["raw_excerpt"]
        for fk in ("work_mode", "seniority", "salary_text"):
            val = (row.get(fk) or extracted_facets.get(fk) or "").strip()
            if val and (row.get(fk) or not getattr(match, fk, "")):
                setattr(match, fk, val)
        merged_flags = list(dict.fromkeys([*(match.scam_flags or []), *incoming_flags]))
        match.scam_flags = merged_flags
        cur_ts = now()
        old_day = old_deadline[0]
        if (
            old_day
            and match.deadline
            and match.deadline > old_day
            and match.first_seen
            and (cur_ts - int(match.first_seen)) > 14 * 86400
        ):
            match.repost_count = int(match.repost_count or 0) + 1
        match.last_seen = cur_ts
        _index_job(match)
        if batch is None:
            db.flush()
        if old_deadline != (match.deadline, match.closes):
            worker.deadline_changed(db, match, old_deadline)
        return match, False, True

    # 3. Insert new canonical public job
    from . import live_bus

    clean = {k: v for k, v in row.items() if hasattr(Job, k)}
    clean["scope"] = "public"
    clean["owner_id"] = None
    clean["trust_tier"] = incoming_tier
    clean["also_seen_on"] = list(clean.get("also_seen_on") or [])
    clean["scam_flags"] = incoming_flags
    for fk in ("work_mode", "seniority", "salary_text"):
        if not clean.get(fk):
            clean[fk] = extracted_facets.get(fk, "")
    job = Job(**clean)
    _index_job(job)
    db.add(job)
    if batch is None:
        db.flush()
    live_bus.defer_job(db, job)
    return job, True, False
