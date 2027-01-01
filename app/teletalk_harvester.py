"""Zero-LLM Bangladesh government *.teletalk.com.bd certificate discovery & circular harvester."""

import json
import re
import time
from urllib.parse import urljoin, urlsplit

import httpx
from bs4 import BeautifulSoup

from . import dedup, dynamic_sources, net_guard, scam_guard, structured_jobs
from .db import Session
from .sources import normalize, record, today

CRT_SH_URL = "https://crt.sh/?q=%.teletalk.com.bd&output=json"
POLITE_DELAY_SEC = 0.3

_VALID_HOST_RE = re.compile(
    r"^([a-z0-9](?:[a-z0-9-]{0,30}[a-z0-9]))\.teletalk\.com\.bd$"
)
_EXCLUDED_PREFIXES = frozenset(
    {
        "www",
        "mail",
        "smtp",
        "ftp",
        "test",
        "dev",
        "staging",
        "alljobs",
        "vas",
        "ns1",
        "ns2",
        "cpanel",
        "webmail",
        "autodiscover",
        "selftest",
        "wap",
    }
)
_NOISE_PREFIX_RE = re.compile(r"^(?:mail\d+|tblmail\d+|ns\d+)$")
_CIRCULAR_LINK_RE = re.compile(
    r"(?:\.pdf\b|circular|notice|advert|recruit|apply|job|vacancy|বিজ্ঞপ্তি|নিয়োগ|নিয়োগ)",
    re.IGNORECASE,
)
_DEADLINE_WINDOW_RE = re.compile(
    r"(?:deadline|last\s+date(?:\s+of\s+application|\s+to\s+apply)?|"
    r"application\s+ends?|closing\s+(?:date|on)|apply\s+(?:by|before)|"
    r"আবেদনের\s+শেষ(?:\s+তারিখ|\s+সময়)?|শেষ\s+তারিখ)",
    re.IGNORECASE,
)


def _valid_teletalk_host(raw: str) -> str | None:
    host = (raw or "").strip().lower().rstrip(".")
    if not host or "*" in host or " " in host:
        return None
    m = _VALID_HOST_RE.fullmatch(host)
    if not m:
        return None
    prefix = m.group(1)
    if prefix in _EXCLUDED_PREFIXES or _NOISE_PREFIX_RE.fullmatch(prefix):
        return None
    return host


def discover_teletalk_subdomains(max_hosts: int = 25) -> list[str]:
    """Query crt.sh for newest valid <agency>.teletalk.com.bd subdomains (SSRF-guarded)."""
    cap = max(1, min(100, int(max_hosts or 25)))
    try:
        _, body, _ = net_guard.safe_fetch(
            None,
            CRT_SH_URL,
            max_bytes=2_000_000,
            allowed_types=("application/json",),
            timeout=15.0,
        )
        entries = json.loads(body.decode("utf-8", errors="replace"))
    except (httpx.HTTPError, net_guard.UnsafeURL, ValueError, OSError):
        return []
    if not isinstance(entries, list):
        return []

    def _sort_key(item: dict) -> tuple[str, int]:
        if not isinstance(item, dict):
            return ("", 0)
        ts = str(item.get("entry_timestamp") or item.get("not_before") or "")
        try:
            cert_id = int(item.get("id") or 0)
        except (TypeError, ValueError):
            cert_id = 0
        return (ts, cert_id)

    ordered = sorted(entries, key=_sort_key, reverse=True)
    hosts: list[str] = []
    seen: set[str] = set()
    for item in ordered:
        if not isinstance(item, dict):
            continue
        candidates: list[str] = []
        raw_nv = str(item.get("name_value") or "")
        if raw_nv:
            candidates.extend(raw_nv.splitlines())
        raw_cn = str(item.get("common_name") or "")
        if raw_cn:
            candidates.append(raw_cn)
        for cand in candidates:
            host = _valid_teletalk_host(cand)
            if host and host not in seen:
                seen.add(host)
                hosts.append(host)
                if len(hosts) >= cap:
                    return hosts
    return hosts


def _extract_agency_org(soup: BeautifulSoup, agency_code: str) -> str:
    raw_title = " ".join(soup.title.stripped_strings) if soup.title else ""
    if raw_title:
        cleaned = re.split(r"\s*\|\s*Powered\s+By\s+Teletalk", raw_title, flags=re.IGNORECASE)[0]
        cleaned = re.sub(r"\s*[-–|]\s*Teletalk.*$", "", cleaned, flags=re.IGNORECASE).strip()
        if len(cleaned) >= 3 and cleaned.lower() not in ("home", "index", "login", "teletalk"):
            return cleaned[:160]
    for tag in soup.select("h1, h2"):
        txt = " ".join(tag.stripped_strings).strip()
        if len(txt) >= 3 and "teletalk" not in txt.lower():
            return txt[:160]
    return agency_code.upper()


def _extract_future_deadline(text: str, cur_today: str) -> tuple[str | None, int | None]:
    if not text:
        return None, None
    for m in _DEADLINE_WINDOW_RE.finditer(text):
        window = text[max(0, m.start() - 20) : m.end() + 120]
        day, closes = dynamic_sources.extract_date_any(window)
        if day and day >= cur_today:
            return day, closes
    day, closes = dynamic_sources.extract_date_any(text)
    if day and day >= cur_today:
        return day, closes
    day2, closes2 = dynamic_sources.find_deadline_in_text(text)
    if day2 and day2 >= cur_today:
        return day2, closes2
    return None, None


def _safe_circular_url(base_url: str, href: str) -> str:
    raw = (href or "").strip()
    if not raw or raw.startswith(("#", "javascript:", "mailto:", "tel:")):
        return base_url
    candidate = urljoin(base_url, raw).split("#", 1)[0]
    try:
        return net_guard.validate_public_url(candidate, resolve_dns=False)
    except net_guard.UnsafeURL:
        return base_url


def parse_teletalk_html(
    html_bytes: bytes | str,
    page_url: str,
    source_name: str,
) -> list[dict]:
    """Parse active Bangladesh government circulars from a Teletalk agency portal HTML page."""
    if not html_bytes:
        return []
    body = (
        html_bytes
        if isinstance(html_bytes, (bytes, bytearray))
        else str(html_bytes).encode("utf-8", errors="replace")
    )
    host = (urlsplit(page_url).hostname or "").strip().lower().rstrip(".")
    agency = host.split(".", 1)[0] if host else source_name

    # 1. Check JSON-LD JobPosting first if present on the portal
    jsonld_rows = structured_jobs.extract_jsonld_jobs(
        body,
        page_url,
        source_name,
        default_sector="govt",
        origin_kind="teletalk_harvest",
    )
    if jsonld_rows:
        for row in jsonld_rows:
            row["sector"] = "govt"
            row["origin_kind"] = "teletalk_harvest"
            row["trust_tier"] = scam_guard.trust_tier_for(
                row.get("url") or page_url,
                source=source_name,
                origin_kind="teletalk_harvest",
            )
        return jsonld_rows

    soup = BeautifulSoup(body.decode("utf-8", errors="replace"), "html.parser")
    for tag in soup.select("script,style,noscript"):
        tag.decompose()
    page_text = " ".join(soup.stripped_strings)
    if len(page_text) < 20:
        return []

    org = _extract_agency_org(soup, agency)
    cur_today = today()
    page_day, page_closes = _extract_future_deadline(page_text, cur_today)

    rows: list[dict] = []
    seen: set[tuple[str, str, str]] = set()
    pdf_or_notice_links: list[tuple[str, str, str]] = []

    for a in soup.select("a[href]"):
        href = (a.get("href") or "").strip()
        link_text = " ".join(a.stripped_strings).strip()
        parent_text = (
            " ".join(a.parent.stripped_strings).strip() if a.parent else link_text
        )
        combined = f"{href} {link_text}"
        if not _CIRCULAR_LINK_RE.search(combined):
            continue
        item_url = _safe_circular_url(page_url, href)
        pdf_or_notice_links.append((item_url, link_text, parent_text[:450]))

        day, closes = _extract_future_deadline(parent_text, cur_today)
        if not day:
            # Skip links that explicitly carry an older/expired date
            own_day, _ = dynamic_sources.extract_date_any(link_text)
            if own_day and own_day < cur_today:
                continue
            day, closes = page_day, page_closes
        if not day or day < cur_today:
            continue

        title = link_text if len(link_text) >= 5 else f"{org} Recruitment Circular"
        if title.lower() in (
            "download",
            "pdf",
            "click here",
            "circular",
            "download circular",
            "view circular",
            "apply online",
            "advertisement",
        ):
            title = f"{org} Recruitment Circular"

        key = (normalize(title), day, item_url)
        if key in seen:
            continue
        seen.add(key)

        verdict = scam_guard.evaluate(
            title,
            org,
            info=parent_text[:300],
            text=page_text[:600],
            url=item_url,
            source=source_name,
            origin_kind="teletalk_harvest",
        )
        if verdict["blocked"]:
            continue

        row = record(
            source_name,
            "govt",
            item_url,
            title,
            org,
            day,
            location="Bangladesh",
            info=parent_text[:320],
            closes=closes,
        )
        row["scope"] = "public"
        row["owner_id"] = None
        row["origin_kind"] = "teletalk_harvest"
        row["trust"] = "verified"
        row["trust_tier"] = scam_guard.trust_tier_for(
            item_url, source=source_name, origin_kind="teletalk_harvest"
        )
        row["scam_flags"] = verdict["flags"]
        row["raw_excerpt"] = parent_text[:900] or page_text[:900]
        rows.append(row)
        if len(rows) >= 10:
            break

    # 2. Fallback: page has an active future deadline + recruitment cues without matching anchor text
    if not rows and page_day and page_day >= cur_today and _CIRCULAR_LINK_RE.search(page_text):
        best_url = pdf_or_notice_links[0][0] if pdf_or_notice_links else page_url
        title = f"{org} Recruitment Circular"
        verdict = scam_guard.evaluate(
            title,
            org,
            info=page_text[:300],
            url=best_url,
            source=source_name,
            origin_kind="teletalk_harvest",
        )
        if not verdict["blocked"]:
            row = record(
                source_name,
                "govt",
                best_url,
                title,
                org,
                page_day,
                location="Bangladesh",
                info=page_text[:320],
                closes=page_closes,
            )
            row["scope"] = "public"
            row["owner_id"] = None
            row["origin_kind"] = "teletalk_harvest"
            row["trust"] = "verified"
            row["trust_tier"] = scam_guard.trust_tier_for(
                best_url, source=source_name, origin_kind="teletalk_harvest"
            )
            row["scam_flags"] = verdict["flags"]
            row["raw_excerpt"] = page_text[:900]
            rows.append(row)

    return rows


def probe_teletalk_portal(host: str) -> list[dict]:
    """Probe a single verified <agency>.teletalk.com.bd portal for active recruitment circulars."""
    clean_host = _valid_teletalk_host(host)
    if not clean_host:
        return []
    agency = clean_host.split(".", 1)[0]
    source_name = f"{agency.upper()} · Teletalk"
    portal_url = f"https://{clean_host}/"

    try:
        final_url, body, _ctype = net_guard.safe_fetch(
            None,
            portal_url,
            timeout=10.0,
            max_bytes=600_000,
            allowed_types=("text/html",),
        )
    except (httpx.HTTPError, net_guard.UnsafeURL, ValueError, OSError):
        return []

    final_host = (urlsplit(final_url).hostname or "").strip().lower().rstrip(".")
    if not final_host.endswith((".teletalk.com.bd", ".gov.bd")):
        return []
    return parse_teletalk_html(body, final_url, source_name)


def harvest_teletalk(max_hosts: int = 25) -> dict:
    """Discover recent *.teletalk.com.bd portals, probe politely, and upsert official circulars."""
    hosts = discover_teletalk_subdomains(max_hosts=max_hosts)
    probed = 0
    ingested = 0
    merged = 0
    new_ids: list[str] = []

    for idx, host in enumerate(hosts):
        if idx > 0 and POLITE_DELAY_SEC > 0:
            time.sleep(POLITE_DELAY_SEC)
        rows = probe_teletalk_portal(host)
        probed += 1
        if not rows:
            continue
        with Session.begin() as db:
            for row in rows:
                job, is_new, was_merged = dedup.upsert_canonical_job(db, row)
                if job and is_new:
                    ingested += 1
                    new_ids.append(job.id)
                elif job and was_merged:
                    merged += 1

    return {
        "discovered": len(hosts),
        "probed": probed,
        "ingested": ingested,
        "merged": merged,
        "new_ids": new_ids,
    }
