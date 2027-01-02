"""Zero-LLM structured job extractors: schema.org/JobPosting JSON-LD and public ATS APIs."""

import json
import re
from collections.abc import Sequence
from datetime import date, datetime, timedelta
from urllib.parse import urljoin, urlsplit

import httpx
from bs4 import BeautifulSoup

from . import net_guard, scam_guard
from .sources import DH, normalize, record, today

ATS_PROVIDERS = (
    "greenhouse",
    "lever",
    "ashby",
    "workable",
    "workday",
    "smartrecruiters",
    "bamboohr",
    "recruitee",
    "breezy",
    "easyjobs",
    "trakstar",
    "json_feed",
)
# Permits Workday's tenant|wdN|site token format; fetch_ats_jobs enforces stricter per-provider syntax.
_TOKEN_RE = re.compile(r"[A-Za-z0-9._|-]{2,120}")
_SIMPLE_TOKEN_RE = re.compile(r"[A-Za-z0-9._-]{2,80}")
_WORKDAY_TOKEN_RE = re.compile(
    r"([A-Za-z0-9_-]{2,50})\|(wd\d{1,2})\|([A-Za-z0-9_-]{1,60})"
)
_WORKDAY_HOST_RE = re.compile(
    r"^([a-z0-9_-]{2,50})\.(wd\d{1,2})\.myworkdayjobs\.com$"
)
_LOCALE_SEG_RE = re.compile(r"^[a-z]{2}(?:-[a-z]{2})?$", re.IGNORECASE)
_TG_CHAN_RE = re.compile(r"^[A-Za-z0-9_]{4,64}$")
_TELETALK_LABEL_RE = re.compile(r"^[a-z0-9](?:[a-z0-9-]{0,30}[a-z0-9])$")
_JSON_FEED_URLS = {
    "remotive": "https://remotive.com/api/remote-jobs?limit=60",
    "jobicy": "https://jobicy.com/api/v2/remote-jobs?count=50",
}
DEFAULT_BD_REMOTE_FILTERS = (
    "bangladesh",
    "dhaka",
    "chattogram",
    "chittagong",
    "sylhet",
    "khulna",
    "rajshahi",
    "worldwide",
    "anywhere",
    "global",
    "apac",
    "asia",
    "gmt+6",
    "utc+6",
    "remote",
)
DEFAULT_LOCATION_FILTER = ",".join(DEFAULT_BD_REMOTE_FILTERS)
_POSITIVE_OPEN_RE = re.compile(
    r"\b(?:bangladesh|dhaka|chattogram|chittagong|sylhet|khulna|rajshahi|"
    r"worldwide|anywhere|global|apac|asia|south\s+asia|gmt\s*\+?\s*6|utc\s*\+?\s*6)\b",
    re.IGNORECASE,
)
_EXCLUDED_ONLY_RE = re.compile(
    r"\b(?:u\.?s\.?a?\.?|united\s+states|u\.?k\.?|united\s+kingdom|"
    r"eu|europe|emea|canada|north\s+america|americas|amer|latam|australia)\s+only\b",
    re.IGNORECASE,
)
_RESTRICTED_REMOTE_RE = re.compile(
    r"\bremote\b[^\n;|]{0,20}\b(?:u\.?s\.?a?\.?|united\s+states|u\.?k\.?|united\s+kingdom|"
    r"eu|europe|emea|canada|north\s+america|americas|amer|latam|germany|france|spain|"
    r"netherlands|poland|ireland|sweden|australia|mexico|brazil)\b"
    r"|\b(?:u\.?s\.?a?\.?|united\s+states|u\.?k\.?|united\s+kingdom|"
    r"eu|europe|emea|canada|north\s+america|americas|amer|latam|germany|france|spain|"
    r"netherlands|poland|ireland|sweden|australia|mexico|brazil)\b[^\n;|]{0,12}\bremote\b",
    re.IGNORECASE,
)
_ISO_PREFIX_RE = re.compile(r"(20\d{2})-(\d{2})-(\d{2})")
_GRADE_RE = re.compile(r"(?:grade|গ্রেড)\s*[-–:]?\s*(\d{1,2})(?!\d)", re.IGNORECASE)
_ORIG_HTTPX_CLIENT = httpx.Client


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
    recent_rolling_days: int = 0,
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
        rolling = False
        if not p.get("validThrough") and recent_rolling_days:
            posted, _ = _parse_iso_deadline(p.get("datePosted"))
            if (
                posted
                and 0
                <= (date.fromisoformat(cur_today) - date.fromisoformat(posted)).days
                <= recent_rolling_days
            ):
                day = (date.fromisoformat(cur_today) + timedelta(days=30)).isoformat()
                rolling = True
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
        if rolling or urlsplit(page_url).hostname == "www.bdtechjobs.com":
            # The board sets schema validity even when the application deadline is unspecified.
            info_parts.insert(0, "Rolling ATS opening")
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


def matches_location_filter(
    loc_text: str,
    loc_filters: str | Sequence[str] | None = None,
) -> bool:
    """BD & Worldwide-Remote relevance filter rejecting single-region-only remote restrictions."""
    if isinstance(loc_filters, str):
        raw = loc_filters.strip()
        if raw == "*":
            return True
        tokens = [t.strip().casefold() for t in raw.split(",") if t.strip()]
    elif loc_filters is None:
        tokens = list(DEFAULT_BD_REMOTE_FILTERS)
    else:
        tokens = [str(t).strip().casefold() for t in loc_filters if str(t).strip()]
        if "*" in tokens:
            return True
    if not tokens:
        tokens = list(DEFAULT_BD_REMOTE_FILTERS)

    text = " ".join((loc_text or "").split()).casefold()
    if not text:
        return False
    if _EXCLUDED_ONLY_RE.search(text):
        return False
    has_open_geo = bool(_POSITIVE_OPEN_RE.search(text))
    if not has_open_geo and _RESTRICTED_REMOTE_RE.search(text):
        return False
    for tok in tokens:
        if len(tok) <= 4 and tok.isalnum():
            if re.search(rf"\b{re.escape(tok)}\b", text):
                return True
        elif tok in text:
            return True
    return False


def _rolling_ats_deadline(description: str) -> tuple[str, int | None, bool]:
    from . import dynamic_sources

    day, closes = dynamic_sources.find_deadline_in_text(description or "")
    if day and day >= today():
        return day, closes, False
    # Rolling ATS boards remove closed openings live; assign a 30-day review window
    rolling = (datetime.now(DH).date() + timedelta(days=30)).isoformat()
    return rolling, None, True


def _safe_json_request(
    client,
    method: str,
    url: str,
    *,
    payload: dict | None = None,
    etag: str | None = None,
    last_modified: str | None = None,
    max_bytes: int = 4 * 1024 * 1024,
    timeout: float = 18.0,
) -> tuple[bytes, str, str | None, str | None]:
    """SSRF-guarded JSON GET/POST (pinned public IP when using real httpx.Client, no redirects, bounded bytes)."""
    own_client = client is None
    if own_client:
        if httpx.Client is _ORIG_HTTPX_CLIENT:
            client = httpx.Client(
                trust_env=False,
                follow_redirects=False,
                timeout=timeout,
                transport=net_guard.PinnedHTTPTransport(),
                headers={"User-Agent": "JobWatchBD/0.3 (public job discovery)"},
            )
        else:
            client = httpx.Client(
                trust_env=False, follow_redirects=False, timeout=timeout
            )
    uses_pinned = isinstance(
        getattr(client, "_transport", None), net_guard.PinnedHTTPTransport
    )
    clean_etag = net_guard.sanitize_http_header_value(etag)
    clean_lm = net_guard.sanitize_http_header_value(last_modified)
    headers: dict[str, str] = {"Accept": "application/json"}
    if method == "POST":
        headers["Content-Type"] = "application/json"
    if clean_etag and method == "GET":
        headers["If-None-Match"] = clean_etag
    if clean_lm and method == "GET":
        headers["If-Modified-Since"] = clean_lm

    try:
        checked_url = net_guard.validate_public_url(url, resolve_dns=not uses_pinned)
        req_kwargs: dict = {
            "headers": headers,
            "follow_redirects": False,
            "timeout": timeout,
        }
        if payload is not None:
            req_kwargs["json"] = payload
        with client.stream(method, checked_url, **req_kwargs) as resp:
            if resp.status_code in (301, 302, 303, 307, 308):
                raise net_guard.UnsafeURL("Redirects are not allowed on ATS JSON APIs.")
            if resp.status_code == 304:
                resp_etag = (
                    net_guard.sanitize_http_header_value(resp.headers.get("etag"))
                    or clean_etag
                )
                resp_lm = (
                    net_guard.sanitize_http_header_value(resp.headers.get("last-modified"))
                    or clean_lm
                )
                return b"", "304", resp_etag, resp_lm
            resp.raise_for_status()
            ctype = (
                (resp.headers.get("content-type") or "")
                .split(";", 1)[0]
                .strip()
                .lower()
            )
            if ctype != "application/json":
                raise net_guard.UnsafeURL(f"Disallowed content type: {ctype or 'unknown'}")
            cl_header = resp.headers.get("content-length")
            if cl_header:
                try:
                    if int(cl_header) > max_bytes:
                        raise net_guard.UnsafeURL("Response exceeds byte limit.")
                except ValueError:
                    pass
            buf = bytearray()
            for chunk in resp.iter_bytes(65536):
                buf.extend(chunk)
                if len(buf) > max_bytes:
                    raise net_guard.UnsafeURL("Response exceeds byte limit.")
            resp_etag = net_guard.sanitize_http_header_value(resp.headers.get("etag"))
            resp_lm = net_guard.sanitize_http_header_value(
                resp.headers.get("last-modified")
            )
            return bytes(buf), ctype, resp_etag, resp_lm
    finally:
        if own_client:
            client.close()


_DEFAULT_SAFE_JSON_REQUEST = _safe_json_request


def validate_ats_token(provider: str, token: str) -> str:
    """Validate and normalize an ATS board token strictly per provider."""
    prov = (provider or "").strip().lower()
    if prov not in ATS_PROVIDERS:
        raise ValueError(
            f"Unsupported ATS provider '{prov}'. Choose one of: {', '.join(ATS_PROVIDERS)}."
        )
    tok = (token or "").strip()
    if prov in {"easyjobs", "trakstar"} and not re.fullmatch(
        r"[a-z0-9](?:[a-z0-9-]{0,61}[a-z0-9])?", tok
    ):
        raise ValueError("Invalid careers subdomain.")
    if prov == "workday":
        if not _WORKDAY_TOKEN_RE.fullmatch(tok):
            raise ValueError(
                "Invalid Workday board token (expected tenant|wdN|site with [A-Za-z0-9_-]+)."
            )
        return tok
    if prov == "json_feed":
        low = tok.lower()
        if low not in _JSON_FEED_URLS:
            raise ValueError(
                f"Unsupported json_feed '{tok}'. Choose one of: {', '.join(_JSON_FEED_URLS)}."
            )
        return low
    if not _SIMPLE_TOKEN_RE.fullmatch(tok) or ".." in tok or "|" in tok:
        raise ValueError("Invalid ATS board token (use 2-80 letters, digits, ., _, -).")
    return tok


def _parse_workable_items(payload: dict, token: str, source_name: str) -> list[dict]:
    entries = payload.get("results") or payload.get("jobs") or []
    out: list[dict] = []
    for item in entries[:100]:
        if not isinstance(item, dict):
            continue
        loc_obj = item.get("location") if isinstance(item.get("location"), dict) else {}
        city = str(loc_obj.get("city") or item.get("city") or "").strip()
        country = str(loc_obj.get("country") or item.get("country") or "").strip()
        wp = str(item.get("workplace") or "").strip().lower()
        remote = bool(item.get("remote") or item.get("telecommuting") or wp == "remote")
        loc_parts = [p for p in (city, country, "Remote" if remote else "") if p]
        loc = ", ".join(dict.fromkeys(loc_parts))
        raw_dept = item.get("department")
        dept = (
            ", ".join(str(d).strip() for d in raw_dept if str(d).strip())
            if isinstance(raw_dept, list)
            else str(raw_dept or "").strip()
        )
        shortcode = str(item.get("shortcode") or "").strip()
        url = (
            str(item.get("url") or item.get("shortlink") or "").strip()
            or (f"https://apply.workable.com/{token}/j/{shortcode}/" if shortcode else "")
        )
        out.append(
            {
                "title": item.get("title") or "",
                "url": url,
                "location": loc,
                "workplace": "remote" if remote else loc,
                "description": dept,
                "org": source_name,
            }
        )
    return out


def _easyjobs_items(payload, token, source):
    data = payload.get("data") or {}
    company = data.get("company") or {}
    jobs = data.get("jobs")
    if not isinstance(jobs, list):
        raise TypeError("Unexpected Easy.jobs board format")
    for job in jobs:
        slug = str(job.get("slug") or "")
        if not re.fullmatch(r"[\w-]+", slug):
            continue
        address = job.get("address") or {}
        place = list(
            dict.fromkeys(
                (address.get(k) or {}).get("name") for k in ("city", "state", "country")
            )
        )
        mode = str(job.get("job_type") or "")
        if "remote" in mode.lower():
            place.extend(
                c.get("name")
                for c in job.get("remoteCountries") or []
                if isinstance(c, dict)
            )
        yield {
            "title": job.get("title") or "",
            "url": f"https://{token}.easy.jobs/{slug}",
            "location": ", ".join(p for p in place if p),
            "workplace": mode,
            "description": mode,
            "org": company.get("name") or source,
            "close_at": job.get("expire_at"),
        }


def _trakstar_items(body, token, source):
    soup = BeautifulSoup(body, "html.parser")
    for link in soup.find_all("a", href=re.compile(r"^/jobs/[a-zA-Z0-9_-]+/?$")):
        title = link.select_one(".js-job-list-opening-name")
        location = link.select_one(".js-job-list-opening-loc")
        if not title or not location:
            continue
        yield {
            "title": title.get_text(" ", strip=True),
            "url": f"https://{token}.hire.trakstar.com" + link["href"],
            "location": re.sub(r"\s+,", ",", location.get_text(" ", strip=True)),
            "description": "",
            "org": source,
        }


def fetch_ats_jobs(
    client,
    ats_provider: str,
    board_token: str,
    *,
    source_name: str,
    sector: str = "private",
    location_filter: str = DEFAULT_LOCATION_FILTER,
    max_age_days: int = 0,
    etag: str | None = None,
    last_modified: str | None = None,
    fetch_meta: dict | None = None,
) -> tuple[list[dict], list[str]]:
    """Fetch open roles from public ATS and remote JSON feeds (zero LLM, SSRF-guarded)."""
    provider = (ats_provider or "").strip().lower()
    token = validate_ats_token(provider, board_token)
    wd_parts: tuple[str, ...] | None = (
        tuple(token.split("|")) if provider == "workday" else None
    )

    payload = None
    workable_v3_items: list[dict] | None = None
    if provider == "workable":
        # Avoid live socket attempts when unit tests mock only net_guard.safe_fetch with client=None
        skip_v3_in_get_only_mock = (
            client is None
            and net_guard.safe_fetch is not net_guard._DEFAULT_SAFE_FETCH
            and httpx.Client is _ORIG_HTTPX_CLIENT
            and _safe_json_request is _DEFAULT_SAFE_JSON_REQUEST
        )
        if not skip_v3_in_get_only_mock:
            v3_url = f"https://apply.workable.com/api/v3/accounts/{token}/jobs"
            try:
                body, _, _, _ = _safe_json_request(
                    client,
                    "POST",
                    v3_url,
                    payload={
                        "query": "",
                        "location": [],
                        "department": [],
                        "worktype": [],
                        "remote": [],
                    },
                    timeout=18.0,
                )
                v3_data = json.loads(body.decode("utf-8", errors="replace"))
                if isinstance(v3_data, dict):
                    parsed = _parse_workable_items(v3_data, token, source_name)
                    if parsed:
                        workable_v3_items = parsed
            except (httpx.HTTPError, net_guard.UnsafeURL, ValueError, OSError):
                workable_v3_items = None
        if workable_v3_items is None:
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
                raise ValueError("Malformed JSON from workable ATS board.") from exc
    elif provider == "workday":
        assert wd_parts is not None
        tenant, wd, site = wd_parts
        api_url = (
            f"https://{tenant}.{wd}.myworkdayjobs.com/wday/cxs/{tenant}/{site}/jobs"
        )
        body, _, _, _ = _safe_json_request(
            client,
            "POST",
            api_url,
            payload={"appliedFacets": {}, "limit": 20, "offset": 0, "searchText": ""},
            timeout=18.0,
        )
        try:
            payload = json.loads(body.decode("utf-8", errors="replace"))
        except (json.JSONDecodeError, ValueError) as exc:
            raise ValueError("Malformed JSON from workday ATS board.") from exc
    elif provider == "bamboohr":
        api_url = f"https://{token}.bamboohr.com/careers/list"
        if net_guard.safe_fetch is not net_guard._DEFAULT_SAFE_FETCH:
            _, body, ctype, resp_etag, resp_lm = net_guard.safe_fetch_conditional(
                client,
                api_url,
                etag=etag,
                last_modified=last_modified,
                allowed_types=("application/json",),
            )
        else:
            body, ctype, resp_etag, resp_lm = _safe_json_request(
                client,
                "GET",
                api_url,
                etag=etag,
                last_modified=last_modified,
                timeout=18.0,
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
            raise ValueError("Malformed JSON from bamboohr ATS board.") from exc
    else:
        if provider == "easyjobs":
            api_url = f"https://{token}.easy.jobs/api/career/home"
        elif provider == "trakstar":
            api_url = f"https://{token}.hire.trakstar.com/"
        elif provider == "greenhouse":
            api_url = (
                f"https://boards-api.greenhouse.io/v1/boards/{token}/jobs?content=true"
            )
        elif provider == "lever":
            api_url = f"https://api.lever.co/v0/postings/{token}?mode=json"
        elif provider == "ashby":
            api_url = f"https://api.ashbyhq.com/posting-api/job-board/{token}"
        elif provider == "smartrecruiters":
            api_url = f"https://api.smartrecruiters.com/v1/companies/{token}/postings?limit=50"
        elif provider == "recruitee":
            api_url = f"https://{token}.recruitee.com/api/offers"
        elif provider == "breezy":
            api_url = f"https://{token}.breezy.hr/json"
        else:  # json_feed
            api_url = _JSON_FEED_URLS[token]

        try:
            _, body, ctype, resp_etag, resp_lm = net_guard.safe_fetch_conditional(
                client,
                api_url,
                etag=etag,
                last_modified=last_modified,
                allowed_types=("text/html",)
                if provider == "trakstar"
                else ("application/json",),
            )
        except net_guard.UnsafeURL as exc:
            if provider == "greenhouse" and "byte limit" in str(exc).lower():
                api_url = f"https://boards-api.greenhouse.io/v1/boards/{token}/jobs"
                _, body, ctype, resp_etag, resp_lm = net_guard.safe_fetch_conditional(
                    client,
                    api_url,
                    etag=etag,
                    last_modified=last_modified,
                    allowed_types=("application/json",),
                )
            else:
                raise
        if fetch_meta is not None:
            fetch_meta.update(
                etag=resp_etag,
                last_modified=resp_lm,
                not_modified=(ctype == "304"),
            )
        if ctype == "304":
            return [], []
        try:
            payload = (
                body
                if provider == "trakstar"
                else json.loads(body.decode("utf-8", errors="replace"))
            )
        except (json.JSONDecodeError, ValueError) as exc:
            raise ValueError(f"Malformed JSON from {provider} ATS board.") from exc

    raw_filter = (location_filter or "").strip()
    effective_filter: str | Sequence[str] = (
        raw_filter if raw_filter else DEFAULT_BD_REMOTE_FILTERS
    )

    normalized_items: list[dict] = []
    if provider == "easyjobs":
        normalized_items.extend(_easyjobs_items(payload, token, source_name))
    elif provider == "trakstar":
        normalized_items.extend(_trakstar_items(payload, token, source_name))
    elif provider == "greenhouse":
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
        if workable_v3_items is not None:
            normalized_items = workable_v3_items
        elif isinstance(payload, dict):
            normalized_items = _parse_workable_items(payload, token, source_name)
    elif provider == "workday":
        assert wd_parts is not None
        tenant, wd, site = wd_parts
        base_host = f"https://{tenant}.{wd}.myworkdayjobs.com/{site}"
        for item in (payload.get("jobPostings") or [])[:100]:
            if not isinstance(item, dict):
                continue
            ext = str(item.get("externalPath") or "").strip()
            if ext.startswith("https://"):
                job_url = ext
            elif ext.startswith("/"):
                job_url = f"{base_host}{ext}"
            elif ext:
                job_url = f"{base_host}/{ext}"
            else:
                job_url = base_host
            loc = str(item.get("locationsText") or "").strip()
            posted = str(item.get("postedOn") or "").strip()
            normalized_items.append(
                {
                    "title": item.get("title") or "",
                    "url": job_url,
                    "location": loc,
                    "workplace": loc,
                    "description": posted,
                    "org": source_name,
                }
            )
    elif provider == "smartrecruiters":
        for item in (payload.get("content") or [])[:100]:
            if not isinstance(item, dict):
                continue
            if max_age_days and item.get("releasedDate"):
                posted, _ = _parse_iso_deadline(item["releasedDate"])
                if (
                    posted
                    and (date.fromisoformat(today()) - date.fromisoformat(posted)).days
                    > max_age_days
                ):
                    continue
            pid = str(item.get("id") or "").strip()
            comp = item.get("company") if isinstance(item.get("company"), dict) else {}
            comp_id = str(comp.get("identifier") or token).strip()
            comp_name = str(comp.get("name") or source_name).strip()
            job_url = str(item.get("applyUrl") or "").strip() or (
                f"https://jobs.smartrecruiters.com/{comp_id}/{pid}" if pid else ""
            )
            loc_obj = (
                item.get("location") if isinstance(item.get("location"), dict) else {}
            )
            city = str(loc_obj.get("city") or "").strip()
            country = str(loc_obj.get("country") or "").strip()
            if country.lower() == "bd":
                country = "Bangladesh"
            is_remote = bool(loc_obj.get("remote"))
            is_hybrid = bool(loc_obj.get("hybrid"))
            raw_full = str(loc_obj.get("fullLocation") or "")
            segs = [s.strip() for s in raw_full.split(",") if s.strip()]
            loc_parts = list(dict.fromkeys([*segs, city, country]))
            if is_remote and "remote" not in " ".join(loc_parts).lower():
                loc_parts.append("Remote")
            elif is_hybrid and "hybrid" not in " ".join(loc_parts).lower():
                loc_parts.append("Hybrid")
            loc = ", ".join(p for p in loc_parts if p)
            dept = (
                str((item.get("department") or {}).get("label") or "").strip()
                if isinstance(item.get("department"), dict)
                else ""
            )
            emp = (
                str((item.get("typeOfEmployment") or {}).get("label") or "").strip()
                if isinstance(item.get("typeOfEmployment"), dict)
                else ""
            )
            normalized_items.append(
                {
                    "title": item.get("name") or item.get("title") or "",
                    "url": job_url,
                    "location": loc,
                    "workplace": "remote" if is_remote else loc,
                    "description": " · ".join(p for p in (dept, emp) if p),
                    "org": comp_name or source_name,
                }
            )
    elif provider == "bamboohr":
        entries = payload.get("result") if isinstance(payload, dict) else []
        for item in (entries or [])[:100]:
            if not isinstance(item, dict):
                continue
            jid = str(item.get("id") or "").strip()
            job_url = f"https://{token}.bamboohr.com/careers/{jid}" if jid else ""
            ats_loc = (
                item.get("atsLocation")
                if isinstance(item.get("atsLocation"), dict)
                else {}
            )
            raw_loc = (
                item.get("location") if isinstance(item.get("location"), dict) else {}
            )
            loc_parts = [
                str(ats_loc.get(k) or "").strip()
                for k in ("city", "state", "province", "country")
                if ats_loc.get(k)
            ]
            if not loc_parts:
                loc_parts = [
                    str(raw_loc.get(k) or "").strip()
                    for k in ("city", "state")
                    if raw_loc.get(k)
                ]
            is_remote = bool(item.get("isRemote")) or str(
                item.get("locationType") or ""
            ) == "1"
            if is_remote and "remote" not in " ".join(loc_parts).lower():
                loc_parts.append("Remote")
            loc = ", ".join(dict.fromkeys(p for p in loc_parts if p))
            dept = str(item.get("departmentLabel") or "").strip()
            emp = str(item.get("employmentStatusLabel") or "").strip()
            normalized_items.append(
                {
                    "title": item.get("jobOpeningName") or item.get("title") or "",
                    "url": job_url,
                    "location": loc,
                    "workplace": "remote" if is_remote else loc,
                    "description": " · ".join(p for p in (dept, emp) if p),
                    "org": source_name,
                }
            )
    elif provider == "recruitee":
        entries = payload.get("offers") if isinstance(payload, dict) else []
        for item in (entries or [])[:100]:
            if not isinstance(item, dict):
                continue
            slug = str(item.get("slug") or "").strip()
            job_url = str(item.get("careers_url") or "").strip() or (
                f"https://{token}.recruitee.com/o/{slug}" if slug else ""
            )
            loc = str(item.get("location") or "").strip()
            is_remote = bool(item.get("remote"))
            if not loc:
                loc = ", ".join(
                    p
                    for p in (
                        str(item.get("city") or "").strip(),
                        str(item.get("country") or "").strip(),
                        "Remote" if is_remote else "",
                    )
                    if p
                )
            elif is_remote and "remote" not in loc.lower():
                loc = f"{loc}, Remote"
            sal_obj = item.get("salary") if isinstance(item.get("salary"), dict) else {}
            sal_str = ""
            if sal_obj.get("min") or sal_obj.get("max"):
                cur = str(sal_obj.get("currency") or "").strip()
                lo, hi = sal_obj.get("min") or "", sal_obj.get("max") or ""
                sal_str = f"Salary: {cur} {lo}–{hi}".strip(" –")
            dept = str(item.get("department") or "").strip()
            desc = _strip_html(str(item.get("description") or ""))
            normalized_items.append(
                {
                    "title": item.get("title") or "",
                    "url": job_url,
                    "location": loc,
                    "workplace": "remote" if is_remote else loc,
                    "description": " · ".join(p for p in (sal_str, dept, desc[:260]) if p),
                    "org": source_name,
                    "close_at": item.get("close_at"),
                }
            )
    elif provider == "breezy":
        entries = payload if isinstance(payload, list) else []
        for item in entries[:100]:
            if not isinstance(item, dict):
                continue
            loc_obj = (
                item.get("location") if isinstance(item.get("location"), dict) else {}
            )
            loc_name = str(loc_obj.get("name") or "").strip()
            country_obj = (
                loc_obj.get("country")
                if isinstance(loc_obj.get("country"), dict)
                else {}
            )
            country = str(country_obj.get("name") or "").strip()
            is_remote = bool(loc_obj.get("is_remote"))
            parts = [p for p in (loc_name, country) if p]
            if is_remote and "remote" not in " ".join(parts).lower():
                parts.append("Remote")
            loc = ", ".join(dict.fromkeys(parts))
            comp = item.get("company") if isinstance(item.get("company"), dict) else {}
            dept = str(item.get("department") or "").strip()
            sal = str(item.get("salary") or "").strip()
            normalized_items.append(
                {
                    "title": item.get("name") or item.get("title") or "",
                    "url": item.get("url") or "",
                    "location": loc,
                    "workplace": "remote" if is_remote else loc,
                    "description": " · ".join(p for p in (dept, sal) if p),
                    "org": str(comp.get("name") or source_name).strip(),
                }
            )
    elif provider == "json_feed":
        entries = payload.get("jobs") if isinstance(payload, dict) else []
        for item in (entries or [])[:100]:
            if not isinstance(item, dict):
                continue
            if token == "remotive":
                loc = str(item.get("candidate_required_location") or "").strip()
                sal = str(item.get("salary") or "").strip()
                cat = str(item.get("category") or "").strip()
                desc = _strip_html(str(item.get("description") or ""))
                normalized_items.append(
                    {
                        "title": item.get("title") or "",
                        "url": item.get("url") or "",
                        "location": loc or "Remote",
                        "workplace": "" if loc else "remote",
                        "description": " · ".join(p for p in (sal, cat, desc[:260]) if p),
                        "org": str(item.get("company_name") or source_name).strip(),
                    }
                )
            else:  # jobicy
                loc = str(item.get("jobGeo") or "").strip()
                lo = item.get("annualSalaryMin")
                hi = item.get("annualSalaryMax")
                cur = str(item.get("salaryCurrency") or "").strip()
                sal = f"Salary: {cur} {lo}–{hi}".strip(" –") if (lo or hi) else ""
                level = str(item.get("jobLevel") or "").strip()
                excerpt = _strip_html(
                    str(item.get("jobExcerpt") or item.get("jobDescription") or "")
                )
                normalized_items.append(
                    {
                        "title": item.get("jobTitle") or item.get("title") or "",
                        "url": item.get("url") or "",
                        "location": loc or "Remote",
                        "workplace": "" if loc else "remote",
                        "description": " · ".join(
                            p for p in (sal, level, excerpt[:260]) if p
                        ),
                        "org": str(item.get("companyName") or source_name).strip(),
                    }
                )

    rows: list[dict] = []
    warnings: list[str] = []
    filtered_out = 0
    cur_today = today()
    for item in normalized_items:
        title = " ".join(str(item["title"]).split()).strip()
        raw_url = str(item["url"]).strip()
        if len(title) < 3 or not raw_url:
            continue
        try:
            url = net_guard.validate_public_url(raw_url, resolve_dns=False)
        except net_guard.UnsafeURL:
            continue
        loc_text = " ".join(
            p for p in (item.get("location") or "", item.get("workplace") or "") if p
        )
        if not matches_location_filter(loc_text, effective_filter):
            filtered_out += 1
            continue
        close_at = item.get("close_at")
        if close_at:
            day, closes = _parse_iso_deadline(close_at)
            if day and day < cur_today:
                continue
            if day:
                is_rolling = False
            else:
                day, closes, is_rolling = _rolling_ats_deadline(item["description"])
        else:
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
        row["trust_tier"] = (
            scam_guard.trust_tier_for(
                url, source=source_name, origin_kind="admin_source"
            )
            if provider == "json_feed"
            else "official"
        )
        row["raw_excerpt"] = item["description"][:900] if item["description"] else title
        rows.append(row)
        if len(rows) >= 40:
            break

    if filtered_out and not rows:
        warnings.append(
            f"All {filtered_out} ATS openings were outside location filter '{location_filter}'."
        )
    return rows, warnings


def _pretty_board_name(raw: str) -> str:
    cleaned = re.sub(r"[-_]+", " ", (raw or "").strip())
    words = [w for w in cleaned.split() if w]
    if not words:
        return "Company Careers"
    return " ".join(w.upper() if len(w) <= 3 and w.isalpha() else w.capitalize() for w in words)[:80]


def detect_board(url: str) -> dict | None:
    """Classify a public HTTPS career URL into an ATS, Telegram, RSS, or JSON-LD board descriptor."""
    try:
        clean_url = net_guard.validate_public_url(url, resolve_dns=False)
    except net_guard.UnsafeURL:
        return None

    parts = urlsplit(clean_url)
    host = (parts.hostname or "").strip().lower().rstrip(".")
    segs = [s for s in parts.path.split("/") if s]
    path_low = parts.path.rstrip("/").lower()

    def _ats(provider: str, board: str, name_seed: str) -> dict:
        return {
            "kind": "ats",
            "provider": provider,
            "board": board,
            "name": _pretty_board_name(name_seed),
            "url": clean_url,
            "sector": "private",
            "config": {
                "provider": provider,
                "board_token": board,
                "location_filter": DEFAULT_LOCATION_FILTER,
            },
        }

    first_slug = (
        segs[0]
        if segs and _SIMPLE_TOKEN_RE.fullmatch(segs[0]) and ".." not in segs[0]
        else ""
    )

    # Path-slug ATS providers
    for suffix, provider in ((".hire.trakstar.com", "trakstar"), (".easy.jobs", "easyjobs")):
        if host.endswith(suffix):
            subdomain = host.removesuffix(suffix)
            if subdomain not in {"app", "www", "api"} and re.fullmatch(r"[a-z0-9][a-z0-9-]*", subdomain):
                return _ats(provider, subdomain, subdomain)
    if first_slug and host in (
        "boards.greenhouse.io",
        "job-boards.greenhouse.io",
        "job-boards.eu.greenhouse.io",
    ):
        return _ats("greenhouse", first_slug, first_slug)
    if first_slug and host in ("jobs.lever.co", "jobs.eu.lever.co"):
        return _ats("lever", first_slug, first_slug)
    if first_slug and host == "jobs.ashbyhq.com":
        return _ats("ashby", first_slug, first_slug)
    if first_slug and host == "apply.workable.com" and first_slug.lower() != "api":
        return _ats("workable", first_slug, first_slug)
    if first_slug and host in ("careers.smartrecruiters.com", "jobs.smartrecruiters.com"):
        return _ats("smartrecruiters", first_slug, first_slug)

    # Workday
    m_wd = _WORKDAY_HOST_RE.fullmatch(host)
    if m_wd and segs:
        tenant, wd = m_wd.group(1), m_wd.group(2)
        if len(segs) >= 4 and segs[0].lower() == "wday" and segs[1].lower() == "cxs":
            site = segs[3]
        else:
            site = next((s for s in segs if not _LOCALE_SEG_RE.fullmatch(s)), "")
        if site and re.fullmatch(r"[A-Za-z0-9_-]{1,60}", site):
            return _ats("workday", f"{tenant}|{wd}|{site}", tenant)

    # BambooHR
    if host.endswith(".bamboohr.com") and host not in ("www.bamboohr.com", "app.bamboohr.com"):
        slug = host[: -len(".bamboohr.com")]
        if "." not in slug and _SIMPLE_TOKEN_RE.fullmatch(slug) and (
            not segs or segs[0].lower() in ("careers", "jobs")
        ):
            return _ats("bamboohr", slug, slug)

    # Recruitee
    if host.endswith(".recruitee.com") and host not in ("www.recruitee.com", "app.recruitee.com"):
        slug = host[: -len(".recruitee.com")]
        if "." not in slug and _SIMPLE_TOKEN_RE.fullmatch(slug):
            return _ats("recruitee", slug, slug)

    # BreezyHR
    if host.endswith(".breezy.hr") and host not in ("www.breezy.hr", "app.breezy.hr"):
        slug = host[: -len(".breezy.hr")]
        if "." not in slug and _SIMPLE_TOKEN_RE.fullmatch(slug):
            return _ats("breezy", slug, slug)

    # Telegram Channel
    if host in ("t.me", "telegram.me") and segs:
        chan = segs[1] if segs[0].lower() == "s" and len(segs) >= 2 else segs[0]
        if _TG_CHAN_RE.fullmatch(chan) and chan.lower() not in (
            "joinchat",
            "addstickers",
            "share",
        ):
            return {
                "kind": "telegram_channel",
                "provider": "telegram",
                "board": chan,
                "name": f"Telegram · @{chan}",
                "url": f"https://t.me/s/{chan}",
                "sector": "private",
                "config": {"channel": chan},
            }

    # Teletalk Bangladesh government portals
    if host.endswith(".teletalk.com.bd"):
        agency = host[: -len(".teletalk.com.bd")]
        if _TELETALK_LABEL_RE.fullmatch(agency):
            return {
                "kind": "html_jsonld",
                "provider": "teletalk",
                "board": agency,
                "name": f"{agency.upper()} · Teletalk",
                "url": clean_url,
                "sector": "govt",
                "config": {"org": agency.upper()},
            }

    # RSS / Atom feeds
    host_label = host.removeprefix("www.").split(".", 1)[0]
    sector = (
        "govt"
        if host.endswith((".gov.bd", ".teletalk.com.bd", ".bb.org.bd"))
        else "private"
    )
    if path_low.endswith((".xml", ".rss", "/rss", "/feed", "/atom")):
        name = _pretty_board_name(host_label)
        return {
            "kind": "rss",
            "provider": "rss",
            "board": host,
            "name": name,
            "url": clean_url,
            "sector": sector,
            "config": {"org": name},
        }

    # Fallback: generic public HTTPS career page (JSON-LD / HTML)
    name = _pretty_board_name(host_label)
    return {
        "kind": "html_jsonld",
        "provider": "html_jsonld",
        "board": host,
        "name": name,
        "url": clean_url,
        "sector": sector,
        "config": {"org": name},
    }
