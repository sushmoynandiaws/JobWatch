"""Event-driven push webhook bridges: Exa Monitors, W3C WebSub, Firecrawl, and changedetection.io."""

import hashlib
import hmac
import logging
import re
from urllib.parse import urljoin

from bs4 import BeautifulSoup

from . import (
    dynamic_sources,
    net_guard,
    scam_guard,
    social_capture,
    structured_jobs,
)
from .db import now
from .sources import record, today

log = logging.getLogger("jobwatch.push_bridges")


def verify_exa_signature(
    raw_body: bytes,
    sig_header: str,
    secret: str,
    *,
    now_ts: int | None = None,
    tolerance: int = 300,
) -> bool:
    """Verify Exa-Signature: t=<unix>,v1=<hex> with constant-time HMAC-SHA256 and replay window."""
    if not raw_body or not sig_header or not secret:
        return False
    ts_str: str | None = None
    v1_sigs: list[str] = []
    for part in sig_header.split(","):
        key, sep, val = part.strip().partition("=")
        if not sep:
            continue
        k = key.strip().lower()
        v = val.strip()
        if k == "t" and v.isascii() and v.isdigit() and len(v) <= 12:
            ts_str = v
        elif k == "v1" and v:
            v1_sigs.append(v.lower())
    if not ts_str or not v1_sigs:
        return False
    try:
        parsed_ts = int(ts_str)
    except ValueError:
        return False
    cur_ts = now_ts if now_ts is not None else now()
    if abs(cur_ts - parsed_ts) > tolerance:
        return False
    signed_payload = f"{ts_str}.".encode() + raw_body
    expected = hmac.new(
        secret.encode("utf-8"), signed_payload, hashlib.sha256
    ).hexdigest()
    return any(hmac.compare_digest(sig, expected) for sig in v1_sigs)


def _flatten_exa_items(payload: dict) -> list[dict]:
    """Normalize Exa Websets / Monitors event shapes into candidate dicts."""
    data = payload.get("data")
    raw_list: list[dict] = []
    if isinstance(data, list):
        raw_list = [x for x in data if isinstance(x, dict)]
    elif isinstance(data, dict):
        if isinstance(data.get("items"), list):
            raw_list = [x for x in data["items"] if isinstance(x, dict)]
        elif isinstance(data.get("results"), list):
            raw_list = [x for x in data["results"] if isinstance(x, dict)]
        elif isinstance(data.get("item"), dict):
            raw_list = [data["item"]]
        else:
            raw_list = [data]
    elif isinstance(payload.get("items"), list):
        raw_list = [x for x in payload["items"] if isinstance(x, dict)]

    candidates: list[dict] = []
    for entry in raw_list[:20]:
        props = entry.get("properties") if isinstance(entry.get("properties"), dict) else {}
        url = str(entry.get("url") or props.get("url") or "").strip()
        title = str(
            entry.get("title") or props.get("title") or props.get("name") or ""
        ).strip()
        text_parts = [
            str(entry.get(k) or "").strip()
            for k in ("text", "content", "summary", "snippet")
            if entry.get(k)
        ]
        for k in ("content", "description", "text", "summary"):
            if props.get(k):
                text_parts.append(str(props[k]).strip())
        if isinstance(entry.get("highlights"), list):
            text_parts.extend(str(h).strip() for h in entry["highlights"][:5] if h)
        if isinstance(entry.get("enrichments"), list):
            for enr in entry["enrichments"][:5]:
                if isinstance(enr, dict) and enr.get("result"):
                    res = enr["result"]
                    text_parts.append(
                        " ".join(str(x) for x in res) if isinstance(res, list) else str(res)
                    )
        combined_text = "\n".join(p for p in text_parts if p).strip()
        if url:
            candidates.append(
                {
                    "url": url,
                    "title": title,
                    "text": combined_text,
                    "source": "Exa Monitor",
                }
            )
    return candidates


def _build_public_row(
    *,
    source_name: str,
    sector: str,
    url: str,
    title: str,
    org: str,
    deadline: str,
    location: str = "",
    info: str = "",
    grade: int | None = None,
    closes: int | None = None,
    raw_excerpt: str = "",
) -> dict | None:
    verdict = scam_guard.evaluate(
        title,
        org,
        info=info,
        text=raw_excerpt[:2000],
        url=url,
        source=source_name,
        origin_kind="webhook",
    )
    if verdict["blocked"]:
        return {"_scam": True}
    row = record(
        source_name,
        "govt" if sector == "govt" else "private",
        url,
        title.strip()[:220],
        (org or source_name).strip()[:220],
        deadline,
        location=location.strip()[:140],
        info=info.strip()[:350],
        grade=grade,
        closes=closes,
    )
    row["scope"] = "public"
    row["owner_id"] = None
    row["origin_kind"] = "webhook"
    row["trust"] = "verified"
    row["trust_tier"] = verdict["trust_tier"]
    row["scam_flags"] = verdict["flags"]
    row["raw_excerpt"] = raw_excerpt[:1000] if raw_excerpt else title
    return row


def parse_exa_event(payload: dict, *, client=None) -> list[dict]:
    """Parse Exa Websets/Monitors webhook events into scam-checked canonical public job rows."""
    ev_type = str(payload.get("type") or payload.get("event") or "").strip().lower()
    if ev_type and ev_type not in (
        "webset.item.created",
        "webset.item.enriched",
        "monitor.run.completed",
    ):
        return []

    candidates = _flatten_exa_items(payload)
    if not candidates:
        return []

    rows: list[dict] = []
    cur_today = today()
    own_client = False
    http_client = client
    try:
        for cand in candidates:
            try:
                safe_url = net_guard.validate_public_url(cand["url"])
            except net_guard.UnsafeURL:
                continue

            raw_text = cand["text"]
            source_name = cand["source"]
            extracted_rows: list[dict] = []

            # 1. JSON-LD embedded inside pushed content
            if raw_text and "ld+json" in raw_text.lower():
                jsonld_rows = structured_jobs.extract_jsonld_jobs(
                    raw_text,
                    safe_url,
                    source_name,
                    default_sector="private",
                    origin_kind="webhook",
                )
                for jr in jsonld_rows:
                    built = _build_public_row(
                        source_name=source_name,
                        sector=jr["sector"],
                        url=jr["url"],
                        title=jr["title"],
                        org=jr["org"],
                        deadline=jr["deadline"],
                        location=jr.get("location", ""),
                        info=jr.get("info", ""),
                        grade=jr.get("grade"),
                        closes=jr.get("closes"),
                        raw_excerpt=jr.get("raw_excerpt") or raw_text[:900],
                    )
                    if built and not built.get("_scam"):
                        extracted_rows.append(built)

            # 2. Bundled Exa text extraction
            if not extracted_rows and raw_text:
                combined = (
                    f"{cand['title']}\n{raw_text}".strip()
                    if cand["title"]
                    else raw_text
                )
                fields, _ = social_capture.extract_post_fields(
                    combined, source_url=safe_url
                )
                day = fields.get("deadline")
                title = (fields.get("title") or cand["title"]).strip()
                if day and day >= cur_today and len(title) >= 3:
                    org = fields.get("org") or source_name
                    if org == "Captured Post":
                        org = source_name
                    final_url = fields.get("apply_url") or safe_url
                    try:
                        final_url = net_guard.validate_public_url(final_url)
                    except net_guard.UnsafeURL:
                        final_url = safe_url
                    built = _build_public_row(
                        source_name=source_name,
                        sector=fields.get("sector") or "private",
                        url=final_url,
                        title=title,
                        org=org,
                        deadline=day,
                        location=fields.get("location", ""),
                        info=fields.get("info", ""),
                        grade=fields.get("grade"),
                        closes=fields.get("closes"),
                        raw_excerpt=raw_text[:1000],
                    )
                    if built and not built.get("_scam"):
                        extracted_rows.append(built)

            # 3. Grounded live fetch fallback when bundled content lacked title/deadline
            if not extracted_rows:
                if http_client is None:
                    http_client = net_guard.new_safe_client(
                        timeout=12.0, user_agent="JobWatchBD/0.3 (Exa Webhook)"
                    )
                    own_client = True
                try:
                    final_url, body, ctype = net_guard.safe_fetch(
                        http_client, safe_url
                    )
                    if ctype == "text/html":
                        page_rows, _ = dynamic_sources.extract_from_html_page(
                            final_url,
                            body,
                            source_name,
                            "private",
                            default_org="",
                            multi=False,
                            origin_kind="webhook",
                        )
                        for pr in page_rows[:2]:
                            built = _build_public_row(
                                source_name=source_name,
                                sector=pr["sector"],
                                url=pr["url"],
                                title=pr["title"],
                                org=pr["org"],
                                deadline=pr["deadline"],
                                location=pr.get("location", ""),
                                info=pr.get("info", ""),
                                grade=pr.get("grade"),
                                closes=pr.get("closes"),
                                raw_excerpt=pr.get("raw_excerpt") or pr.get("info", ""),
                            )
                            if built and not built.get("_scam"):
                                extracted_rows.append(built)
                except Exception as exc:  # noqa: BLE001 - isolate failing Exa URL
                    log.warning("Exa webhook URL fetch failed: %s", type(exc).__name__)
                    continue

            rows.extend(extracted_rows)
    finally:
        if own_client and http_client is not None:
            http_client.close()
    return rows


def verify_hub_signature(
    raw_body: bytes, sig_256: str, sig_1: str, secret: str
) -> bool:
    """Verify W3C WebSub sha256= (in X-Hub-Signature-256 or X-Hub-Signature) or sha1= fallback."""
    if not secret or raw_body is None:
        return False
    for candidate in (sig_256, sig_1):
        cleaned = (candidate or "").strip().lower()
        if cleaned.startswith("sha256="):
            expected = (
                "sha256="
                + hmac.new(secret.encode("utf-8"), raw_body, hashlib.sha256).hexdigest()
            )
            return hmac.compare_digest(cleaned, expected)
    s1 = (sig_1 or "").strip().lower()
    if s1.startswith("sha1="):
        expected = (
            "sha1="
            + hmac.new(secret.encode("utf-8"), raw_body, hashlib.sha1).hexdigest()
        )
        return hmac.compare_digest(s1, expected)
    return False


def parse_websub_feed(
    raw_xml: bytes, topic_url: str, source_name: str, sector: str = "private"
) -> list[dict]:
    """Parse pushed WebSub Atom/RSS XML safely (Expat DTD-blocked) and scam-check entries."""
    root = dynamic_sources._safe_xml_root(raw_xml)
    cur_today = today()
    rows: list[dict] = []

    root_tag = dynamic_sources._local_tag(root.tag)
    if root_tag == "feed":
        entries = [el for el in root if dynamic_sources._local_tag(el.tag) == "entry"]
    else:
        channel = next(
            (el for el in root if dynamic_sources._local_tag(el.tag) == "channel"),
            root,
        )
        entries = [el for el in channel if dynamic_sources._local_tag(el.tag) == "item"]

    for entry in entries[:50]:
        title = dynamic_sources._child_text(entry, "title")
        if not title or len(title) < 3:
            continue
        raw_link = dynamic_sources._child_text(entry, "link") or dynamic_sources._atom_link(entry)
        item_url = urljoin(topic_url, raw_link) if raw_link else topic_url
        try:
            item_url = dynamic_sources._unwrap_google_alert_url(item_url)
            item_url = net_guard.validate_public_url(item_url)
        except net_guard.UnsafeURL:
            continue

        desc_html = dynamic_sources._child_text(
            entry, "description", "summary", "content"
        )
        desc = (
            " ".join(BeautifulSoup(desc_html, "html.parser").stripped_strings)
            if "<" in desc_html
            else " ".join(desc_html.split())
        )
        explicit_deadline = dynamic_sources._child_text(
            entry, "deadline", "closingdate", "closing_date", "expires"
        )
        day, closes = (
            dynamic_sources.extract_date_any(explicit_deadline)
            if explicit_deadline
            else (None, None)
        )
        if not day:
            day, closes = dynamic_sources.find_deadline_in_text(f"{title} {desc}")
        if not day or day < cur_today:
            continue

        org = (
            dynamic_sources._child_text(
                entry, "org", "company", "employer", "author", "creator"
            )
            or source_name
        )
        location = dynamic_sources._child_text(entry, "location", "city")
        built = _build_public_row(
            source_name=source_name,
            sector=sector,
            url=item_url,
            title=title,
            org=org,
            deadline=day,
            location=location,
            info=desc[:350],
            grade=dynamic_sources._extract_grade(f"{title} {desc}"),
            closes=closes,
            raw_excerpt=desc[:900] or title,
        )
        if built and not built.get("_scam"):
            rows.append(built)
    return rows


def _added_lines_only(raw_diff: str) -> str:
    """When unified diff markers are present, keep strictly newly added (+) lines."""
    lines = (raw_diff or "").splitlines()
    has_unified = any(
        ln.startswith(("@@ ", "+++ ", "--- "))
        or (ln.startswith("+") and not ln.startswith("+++"))
        for ln in lines
    )
    if not has_unified:
        return (raw_diff or "").strip()
    added: list[str] = []
    for ln in lines:
        if ln.startswith("+") and not ln.startswith("+++"):
            body = ln[1:].removeprefix(" ")
            if body.strip():
                added.append(body.strip())
    return "\n".join(added).strip()


def _split_diff_blocks(added_text: str) -> list[str]:
    """Split added diff text into individual job blocks if multiple dated entries exist."""
    cur_today = today()
    paras = [p.strip() for p in re.split(r"\n\s*\n", added_text) if p.strip()]
    dated_paras = [
        p for p in paras if (dynamic_sources.find_deadline_in_text(p)[0] or "") >= cur_today
    ]
    if len(dated_paras) >= 2:
        return dated_paras[:20]

    lines = [ln.strip(" •-*") for ln in added_text.splitlines() if len(ln.strip()) >= 20]
    dated_lines = [
        ln for ln in lines if (dynamic_sources.find_deadline_in_text(ln)[0] or "") >= cur_today
    ]
    if len(dated_lines) >= 2:
        return dated_lines[:20]
    return [added_text] if added_text else []


def extract_diff_items(payload: dict) -> list[dict] | None:
    """Extract jobs from Firecrawl /monitor or changedetection.io diff payloads, or None if not a diff."""
    if not isinstance(payload, dict):
        return None
    data = payload.get("data") if isinstance(payload.get("data"), dict) else {}
    ct = payload.get("changeTracking") or data.get("changeTracking")
    is_firecrawl = bool(
        isinstance(ct, dict)
        or (
            isinstance(payload.get("data"), dict)
            and any(k in data for k in ("markdown", "html", "changeTracking"))
        )
    )
    is_changedetection = bool(
        payload.get("watch_url")
        or (
            any(k in payload for k in ("diff", "diff_added", "current_snapshot"))
            and (payload.get("watch_title") or payload.get("url"))
        )
    )
    if not is_firecrawl and not is_changedetection:
        return None

    is_diff_field = False
    if is_firecrawl:
        meta = data.get("metadata") if isinstance(data.get("metadata"), dict) else {}
        watch_url = str(
            data.get("url") or meta.get("sourceURL") or payload.get("url") or ""
        ).strip()
        diff_raw = ""
        if isinstance(ct, dict):
            raw_d = ct.get("diff")
            if isinstance(raw_d, dict):
                diff_raw = str(raw_d.get("text") or "")
            elif isinstance(raw_d, str):
                diff_raw = raw_d
            if diff_raw:
                is_diff_field = True
            elif ct.get("text"):
                diff_raw = str(ct["text"])
                is_diff_field = True
        if not diff_raw:
            diff_raw = str(data.get("markdown") or data.get("html") or "")
        source_label = str(payload.get("source") or "Firecrawl Monitor").strip()[:80]
    else:
        watch_url = str(payload.get("watch_url") or payload.get("url") or "").strip()
        if payload.get("diff_added"):
            diff_raw = str(payload["diff_added"])
            is_diff_field = True
        elif payload.get("diff"):
            diff_raw = str(payload["diff"])
            is_diff_field = True
        else:
            diff_raw = str(payload.get("current_snapshot") or "")
        source_label = str(
            payload.get("watch_title") or payload.get("source") or "ChangeDetection"
        ).strip()[:80]

    # Strictly validate watch_url via SSRF guard (raises UnsafeURL -> HTTP 400)
    safe_url = net_guard.validate_public_url(watch_url)
    added_text = _added_lines_only(diff_raw) if is_diff_field else diff_raw.strip()
    if not added_text:
        return []

    rows: list[dict] = []
    if "ld+json" in added_text.lower():
        jsonld_rows = structured_jobs.extract_jsonld_jobs(
            added_text,
            safe_url,
            source_label,
            default_sector="private",
            origin_kind="webhook",
        )
        for jr in jsonld_rows:
            built = _build_public_row(
                source_name=source_label,
                sector=jr["sector"],
                url=jr["url"],
                title=jr["title"],
                org=jr["org"],
                deadline=jr["deadline"],
                location=jr.get("location", ""),
                info=jr.get("info", ""),
                grade=jr.get("grade"),
                closes=jr.get("closes"),
                raw_excerpt=jr.get("raw_excerpt") or added_text[:900],
            )
            if built:
                rows.append(built)
        if rows:
            return rows

    cur_today = today()
    for block in _split_diff_blocks(added_text):
        fields, _ = social_capture.extract_post_fields(block, source_url=safe_url)
        day = fields.get("deadline")
        title = (fields.get("title") or "").strip()
        if not day or day < cur_today or len(title) < 3:
            continue
        org = fields.get("org") or source_label
        if org == "Captured Post":
            org = source_label
        item_url = fields.get("apply_url") or safe_url
        try:
            item_url = net_guard.validate_public_url(item_url)
        except net_guard.UnsafeURL:
            item_url = safe_url
        built = _build_public_row(
            source_name=source_label,
            sector=fields.get("sector") or "private",
            url=item_url,
            title=title,
            org=org,
            deadline=day,
            location=fields.get("location", ""),
            info=fields.get("info", ""),
            grade=fields.get("grade"),
            closes=fields.get("closes"),
            raw_excerpt=block[:1000],
        )
        if built:
            rows.append(built)
    return rows
