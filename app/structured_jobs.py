"""Zero-LLM structured job extractors: schema.org/JobPosting JSON-LD and public ATS APIs."""

import json
import re
from datetime import date, datetime, timedelta
from urllib.parse import urljoin, urlsplit

from bs4 import BeautifulSoup

from . import net_guard, scam_guard
from .sources import DH, normalize, record, today

ATS_PROVIDERS = ("greenhouse", "lever", "ashby", "workable")
_TOKEN_RE = re.compile(r"[A-Za-z0-9._-]{2,80}")
_ISO_PREFIX_RE = re.compile(r"(20\d{2})-(\d{2})-(\d{2})")
_GRADE_RE = re.compile(r"(?:grade|গ্রেড)\s*[-–:]?\s*(\d{1,2})(?!\d)", re.IGNORECASE)


def _strip_html(raw: str) -> str:
    if not raw:
        return ""
    if "<" not in raw and "&" not in raw:
        return " ".join(raw.split())
    soup = BeautifulSoup(raw, "html.parser")
    for tag in soup.select("script,style,noscript"):
        tag.decompose()
    return " ".join(soup.stripped_strings)


def _parse_iso_deadline(raw) -> tuple[str | None, int | None]:
    if not raw:
        return None, None
    s = str(raw).strip()
    if not s:
        return None, None
    # Try full ISO datetime first (e.g. 2027-06-15T23:59:59+06:00 or ...Z)
    try:
        dt = datetime.fromisoformat(s)
        if dt.tzinfo is not None:
            dt_dh = dt.astimezone(DH)
            return dt_dh.date().isoformat(), int(dt_dh.timestamp())
        return dt.date().isoformat(), None
    except ValueError:
        pass
    m = _ISO_PREFIX_RE.search(s)
    if m:
        try:
            return date(int(m[1]), int(m[2]), int(m[3])).isoformat(), None
        except ValueError:
            return None, None
    from . import dynamic_sources

    return dynamic_sources.extract_date_any(s)


def _collect_job_postings(obj, out: list[dict]) -> None:
    if isinstance(obj, list):
        for item in obj:
            _collect_job_postings(item, out)
        return
    if not isinstance(obj, dict):
        return
    raw_type = obj.get("@type")
    is_job = False
    if isinstance(raw_type, str) and raw_type.strip().lower() == "jobposting" or isinstance(raw_type, list) and any(
        isinstance(t, str) and t.strip().lower() == "jobposting" for t in raw_type
    ):
        is_job = True
    if is_job:
        out.append(obj)
        return
    for key, val in obj.items():
        if key == "@graph" or isinstance(val, (dict, list)):
            _collect_job_postings(val, out)


def _extract_location(posting: dict) -> str:
    parts: list[str] = []
    loc_type = str(posting.get("jobLocationType") or "").strip().upper()
    if loc_type == "TELECOMMUTE":
        parts.append("Remote")
    raw_loc = posting.get("jobLocation")
    locs = raw_loc if isinstance(raw_loc, list) else ([raw_loc] if raw_loc else [])
    for loc in locs:
        if isinstance(loc, str) and loc.strip():
            parts.append(loc.strip())
            continue
        if not isinstance(loc, dict):
            continue
        addr = loc.get("address")
        if isinstance(addr, str) and addr.strip():
            parts.append(addr.strip())
        elif isinstance(addr, dict):
            seg = [
                str(addr.get(k) or "").strip()
                for k in ("addressLocality", "addressRegion", "addressCountry")
                if addr.get(k)
            ]
            # Normalize nested Country object if present
            cleaned_seg = []
            for item in seg:
                if item.startswith("{"):
                    continue
                cleaned_seg.append(item)
            country = addr.get("addressCountry")
            if isinstance(country, dict) and country.get("name"):
                cleaned_seg.append(str(country["name"]).strip())
            if cleaned_seg:
                parts.append(", ".join(dict.fromkeys(cleaned_seg)))
        elif loc.get("name"):
            parts.append(str(loc["name"]).strip())
    deduped = list(dict.fromkeys(p for p in parts if p))
    return " · ".join(deduped)[:140]


def _extract_salary(posting: dict) -> str:
    sal = posting.get("baseSalary")
    if not sal:
        return ""
    if isinstance(sal, (str, int, float)):
        return f"Salary: {sal}"
    if not isinstance(sal, dict):
        return ""
    currency = str(sal.get("currency") or "").strip()
    val = sal.get("value")
    unit = ""
    amount = ""
    if isinstance(val, dict):
        unit = str(val.get("unitText") or "").strip()
        if val.get("value") is not None:
            amount = str(val["value"])
        elif val.get("minValue") is not None or val.get("maxValue") is not None:
            lo = val.get("minValue")
            hi = val.get("maxValue")
            amount = f"{lo or ''}–{hi or ''}".strip("–")
    elif val is not None:
        amount = str(val)
    if not amount:
        return ""
    piece = " ".join(x for x in (currency, amount, f"/ {unit}" if unit else "") if x)
    return f"Salary: {piece}"


def _extract_org(posting: dict, fallback: str) -> str:
    org = posting.get("hiringOrganization")
    if isinstance(org, str) and org.strip():
        return org.strip()
    if isinstance(org, dict):
        name = str(org.get("name") or org.get("legalName") or "").strip()
        if name:
            return name
    return fallback


def _extract_grade(text: str) -> int | None:
    m = _GRADE_RE.search(normalize(text or ""))
    if m and 1 <= int(m[1]) <= 20:
        return int(m[1])
    return None


def extract_jsonld_jobs(
    html_bytes_or_str: bytes | str,
    page_url: str,
    source_name: str,
    default_sector: str = "private",
    origin_kind: str = "admin_source",
) -> list[dict]:
    """Extract schema.org/JobPosting entries from JSON-LD script tags."""
    html = (
        html_bytes_or_str.decode("utf-8", errors="replace")
        if isinstance(html_bytes_or_str, (bytes, bytearray))
        else str(html_bytes_or_str or "")
    )
    if "ld+json" not in html.lower():
        return []

    soup = BeautifulSoup(html, "html.parser")
    postings: list[dict] = []
    for script in soup.find_all("script", attrs={"type": re.compile(r"ld\+json", re.IGNORECASE)}):
        raw = (script.string or script.get_text() or "").strip()
        if not raw or len(raw) > 512_000:
            continue
        try:
            data = json.loads(raw)
        except (json.JSONDecodeError, ValueError):
            continue
        _collect_job_postings(data, postings)

    cur_today = today()
    rows: list[dict] = []
    seen: set[tuple[str, str, str]] = set()
    for p in postings[:30]:
        title = " ".join(str(p.get("title") or p.get("name") or "").split()).strip()
        if len(title) < 3:
            continue
        day, closes = _parse_iso_deadline(p.get("validThrough"))
        if not day or day < cur_today:
            continue
        org = _extract_org(p, source_name)
        location = _extract_location(p)
        desc = _strip_html(str(p.get("description") or ""))
        salary = _extract_salary(p)

        raw_url = str(p.get("url") or "").strip()
        item_url = page_url
        if raw_url and not any(ch.isspace() or ord(ch) < 32 for ch in raw_url):
            candidate = urljoin(page_url, raw_url).split("#", 1)[0]
            try:
                item_url = net_guard.validate_public_url(candidate, resolve_dns=False)
            except net_guard.UnsafeURL:
                item_url = page_url

        info_parts = [x for x in (salary, desc[:260]) if x]
        info = " · ".join(info_parts)[:350]
        sector = (
            "govt"
            if default_sector == "govt"
            or (urlsplit(item_url).hostname or "").lower().endswith((".gov.bd", ".teletalk.com.bd"))
            else "private"
        )
        key = (normalize(org), normalize(title), day)
        if key in seen:
            continue
        seen.add(key)

        row = record(
            source_name,
            sector,
            item_url,
            title,
            org,
            day,
            location=location,
            info=info,
            grade=_extract_grade(f"{title} {desc[:500]}"),
            closes=closes,
        )
        row["scope"] = "public"
        row["owner_id"] = None
        row["origin_kind"] = origin_kind
        row["trust"] = "verified"
        row["trust_tier"] = scam_guard.trust_tier_for(
            item_url, source=source_name, origin_kind=origin_kind
        )
        row["raw_excerpt"] = desc[:900] if desc else title
        rows.append(row)
    return rows


def _matches_location_filter(
    tokens: list[str], location: str, workplace: str, description: str
) -> bool:
    if not tokens:
        return True
    haystack = " ".join((location or "", workplace or "", (description or "")[:800])).casefold()
    return any(tok in haystack for tok in tokens)


def _rolling_ats_deadline(description: str) -> tuple[str, int | None, bool]:
    from . import dynamic_sources

    day, closes = dynamic_sources.find_deadline_in_text(description or "")
    if day and day >= today():
        return day, closes, False
    # Rolling ATS boards remove closed openings live; assign a 30-day review window
    rolling = (datetime.now(DH).date() + timedelta(days=30)).isoformat()
    return rolling, None, True


def fetch_ats_jobs(
    client,
    ats_provider: str,
    board_token: str,
    *,
    source_name: str,
    sector: str = "private",
    location_filter: str = "bangladesh,dhaka,remote,anywhere",
    etag: str | None = None,
    last_modified: str | None = None,
    fetch_meta: dict | None = None,
) -> tuple[list[dict], list[str]]:
    """Fetch open roles from public Greenhouse, Lever, Ashby, or Workable JSON boards."""
    provider = (ats_provider or "").strip().lower()
    if provider not in ATS_PROVIDERS:
        raise ValueError(
            f"Unsupported ATS provider '{provider}'. Choose one of: {', '.join(ATS_PROVIDERS)}."
        )
    token = (board_token or "").strip()
    if not _TOKEN_RE.fullmatch(token):
        raise ValueError("Invalid ATS board token (use 2-80 letters, digits, ., _, -).")

    if provider == "greenhouse":
        api_url = f"https://boards-api.greenhouse.io/v1/boards/{token}/jobs?content=true"
    elif provider == "lever":
        api_url = f"https://api.lever.co/v0/postings/{token}?mode=json"
    elif provider == "ashby":
        api_url = f"https://api.ashbyhq.com/posting-api/job-board/{token}"
    else:
        api_url = f"https://apply.workable.com/api/v1/widget/accounts/{token}"

    _, body, ctype, resp_etag, resp_lm = net_guard.safe_fetch_conditional(
        client,
        api_url,
        etag=etag,
        last_modified=last_modified,
        allowed_types=("application/json",),
    )
    if fetch_meta is not None:
        fetch_meta.update(
            etag=resp_etag,
            last_modified=resp_lm,
            not_modified=(ctype == "304"),
        )
    if ctype == "304":
        return [], []
    try:
        payload = json.loads(body.decode("utf-8", errors="replace"))
    except (json.JSONDecodeError, ValueError) as exc:
        raise ValueError(f"Malformed JSON from {provider} ATS board.") from exc

    raw_filter = (location_filter or "").strip()
    if not raw_filter or raw_filter == "*":
        filter_tokens: list[str] = []
    else:
        filter_tokens = [
            t.strip().casefold() for t in raw_filter.split(",") if t.strip()
        ]

    normalized_items: list[dict] = []
    if provider == "greenhouse":
        for item in (payload.get("jobs") or [])[:100]:
            loc = (
                (item.get("location") or {}).get("name", "")
                if isinstance(item.get("location"), dict)
                else str(item.get("location") or "")
            )
            normalized_items.append(
                {
                    "title": item.get("title") or "",
                    "url": item.get("absolute_url") or "",
                    "location": loc,
                    "workplace": loc,
                    "description": _strip_html(str(item.get("content") or "")),
                    "org": source_name,
                }
            )
    elif provider == "lever":
        entries = payload if isinstance(payload, list) else []
        for item in entries[:100]:
            cats = item.get("categories") or {}
            loc = str(cats.get("location") or "")
            wp = str(item.get("workplaceType") or "")
            normalized_items.append(
                {
                    "title": item.get("text") or "",
                    "url": item.get("hostedUrl") or item.get("applyUrl") or "",
                    "location": loc or wp,
                    "workplace": f"{loc} {wp}",
                    "description": str(item.get("descriptionPlain") or ""),
                    "org": source_name,
                }
            )
    elif provider == "ashby":
        for item in (payload.get("jobs") or [])[:100]:
            loc = str(item.get("location") or "")
            is_remote = bool(item.get("isRemote"))
            if is_remote and "remote" not in loc.lower():
                loc = f"{loc} (Remote)".strip()
            desc = str(item.get("descriptionPlain") or "") or _strip_html(
                str(item.get("descriptionHtml") or "")
            )
            normalized_items.append(
                {
                    "title": item.get("title") or "",
                    "url": item.get("jobUrl") or item.get("applyUrl") or "",
                    "location": loc,
                    "workplace": "remote" if is_remote else loc,
                    "description": desc,
                    "org": source_name,
                }
            )
    elif provider == "workable":
        for item in (payload.get("jobs") or [])[:100]:
            city = str(item.get("city") or "").strip()
            country = str(item.get("country") or "").strip()
            remote = bool(item.get("telecommuting"))
            loc_parts = [p for p in (city, country, "Remote" if remote else "") if p]
            loc = ", ".join(loc_parts)
            dept = str(item.get("department") or "").strip()
            normalized_items.append(
                {
                    "title": item.get("title") or "",
                    "url": item.get("url") or item.get("shortlink") or "",
                    "location": loc,
                    "workplace": "remote" if remote else loc,
                    "description": dept,
                    "org": source_name,
                }
            )

    rows: list[dict] = []
    warnings: list[str] = []
    filtered_out = 0
    for item in normalized_items:
        title = " ".join(str(item["title"]).split()).strip()
        url = str(item["url"]).strip()
        if len(title) < 3 or not url.startswith("https://"):
            continue
        if not _matches_location_filter(
            filter_tokens, item["location"], item["workplace"], item["description"]
        ):
            filtered_out += 1
            continue
        day, closes, is_rolling = _rolling_ats_deadline(item["description"])
        info_prefix = "Rolling ATS opening · " if is_rolling else ""
        info = (info_prefix + item["description"])[:350].strip(" ·")
        row = record(
            source_name,
            "govt" if sector == "govt" else "private",
            url,
            title,
            item["org"],
            day,
            location=item["location"][:140],
            info=info,
            closes=closes,
        )
        row["scope"] = "public"
        row["owner_id"] = None
        row["origin_kind"] = "admin_source"
        row["trust"] = "verified"
        row["trust_tier"] = "official"
        row["raw_excerpt"] = item["description"][:900] if item["description"] else title
        rows.append(row)
        if len(rows) >= 40:
            break

    if filtered_out and not rows:
        warnings.append(
            f"All {filtered_out} ATS openings were outside location filter '{location_filter}'."
        )
    return rows, warnings
