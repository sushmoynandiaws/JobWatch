"""Discover career links published by Bangladesh employers and read their public boards."""

import re
from datetime import date, timedelta
from urllib.parse import urljoin, urlsplit, urlunsplit
from urllib.robotparser import RobotFileParser

import httpx
from bs4 import BeautifulSoup

from . import net_guard, structured_jobs
from .matching import _it_role
from .sources import record, today

_CAREER = re.compile(
    r"\b(?:careers?|jobs?|job openings?|open positions|vacancies|join us|join (?:our|the) team|work with us|we.re hiring)\b|ক্যারিয়ার|ক্যারিয়ার|নিয়োগ|নিয়োগ|চাকরি",
    re.IGNORECASE,
)
_BLOCK = (
    "facebook.com",
    "linkedin.com",
    "twitter.com",
    "instagram.com",
    "youtube.com",
    "t.me",
    "x.com",
    "google.com",
    "bdjobs.com",
    "jobstreet.com",
    "github.com",
    "linktr.ee",
    "wa.me",
    "whatsapp.com",
    "medium.com",
    "wordpress.com",
    "blogspot.com",
)
_HTML = ("text/html", "application/xhtml+xml")


def clean_url(value, base=""):
    """Normalize public business URLs. DNS is checked by the pinned fetcher."""
    if not isinstance(value, str) or not value.strip():
        return ""
    value = value.strip()
    if "\\" in value or len(value) > 1000 or value.startswith(("#", "mailto:", "tel:")):
        return ""
    if not base and "://" not in value:
        value = "https://" + value.lstrip("/")
    try:
        p = urlsplit(urljoin(base, value))
        if p.scheme not in ("http", "https"):
            return ""
        host = (p.hostname or "").lower().rstrip(".")
        if "." not in host or not re.fullmatch(r"[a-z0-9.-]+\.[a-z]{2,}", host):
            return ""
        if any(host == domain or host.endswith("." + domain) for domain in _BLOCK):
            return ""
        link = urlunsplit(("https", p.netloc.lower(), p.path or "/", p.query, ""))
        return net_guard.validate_public_url(link, resolve_dns=False)
    except ValueError:
        return ""


def domain(url):
    return (urlsplit(url).hostname or "").removeprefix("www.")


def same_site(a, b):
    x, y = domain(a), domain(b)
    return bool(x and y and (x == y or x.endswith("." + y) or y.endswith("." + x)))


def ats(url):
    board = structured_jobs.detect_board(url) or {}
    return board if board.get("kind") == "ats" else None


def discover(html, base):
    soup = (
        html if isinstance(html, BeautifulSoup) else BeautifulSoup(html, "html.parser")
    )
    links = {}
    for el in soup.select("a[href], iframe[src]"):
        href = clean_url(el.get("href") or el.get("src"), base)
        if not href or href.rstrip("/") == base.rstrip("/"):
            continue
        p = urlsplit(href)
        caption = (
            " ".join(el.stripped_strings)
            or el.get("aria-label")
            or el.get("title")
            or ""
        )
        path = p.path.replace("-", " ").replace("_", " ")
        if re.search(r"\.(?:jpg|png|webp|svg|css|js|pdf|zip)$", path, re.IGNORECASE):
            continue
        if re.search(
            r"/(?:news|blog|articles?|courses?|events?|training|tags?|category|archives|products?|webinar|services?|book|contact|sign-up|portfolio|work|case-stud\w+|seo-tools)/"
            r"|career[-_](?:counsel|track|club|placement|resource)|jobs?[-_](?:fair|placement|prep)|post-a-job",
            p.path,
            re.IGNORECASE,
        ):
            continue
        if ats(href):
            links[href] = 0
        elif same_site(href, base) and (
            (
                len(caption) <= 45
                and _CAREER.search(caption)
                and not _JOB_LINK.search(p.path)
            )
            or _CAREER.fullmatch(path.strip("/"))
            or (
                domain(href).split(".")[0] in ("jobs", "careers", "career")
                and not p.path.strip("/")
            )
        ):
            links[href] = 1 if _CAREER.fullmatch(caption.strip()) else 2
    return sorted(links, key=lambda link: (links[link], len(link)))[:3]


def fetch_page(client, url, *, robots=None, **headers):
    """Bounded, robots-aware, HTTPS only. A disallow or unavailable robots server is retryable."""
    cache = {} if robots is None else robots
    root = urljoin(url, "/robots.txt")
    if root not in cache:
        try:
            _, body, _ = net_guard.safe_fetch(
                client,
                root,
                allowed_types=("text/plain", "text/html", "application/octet-stream"),
                timeout=7,
                max_bytes=384_000,
                host_spacing=0.6,
            )
            parser = RobotFileParser()
            parser.parse(body.decode("utf-8", "replace").splitlines())
            cache[root] = parser
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code not in (404, 410):
                raise
            cache[root] = None
    policy = cache[root]
    if policy and not policy.can_fetch("JobWatchBD", url):
        raise PermissionError("Disallowed by robots.txt")
    spacing = max(0.6, (policy.crawl_delay("JobWatchBD") or 0) if policy else 0)
    if spacing > 15:
        raise PermissionError("Crawl delay exceeds page budget")
    return net_guard.safe_fetch_conditional(
        client,
        url,
        allowed_types=_HTML,
        timeout=9,
        max_bytes=2_500_000,
        host_spacing=spacing,
        **headers,
    )


_BD = re.compile(
    r"\b(?:bangladesh|dhaka|uttara|gulshan|banani|mirpur|dhanmondi|chattogram|chittagong|"
    r"sylhet|khulna|cumilla|comilla|rajshahi|rangpur|barishal|mymensingh|gazipur|jashore|"
    r"jessore|bogura|bogra|narayanganj|bd)\b|বাংলাদেশ|ঢাকা|চট্টগ্রাম",
    re.IGNORECASE,
)
_FOREIGN = re.compile(
    r"\b(?:india|kolkata|delhi|bengaluru|bangalore|hyderabad|kathmandu|nepal|pakistan|"
    r"karachi|dubai|uae|usa|uk|london|canada|sri lanka|egypt|new york|singapore|philippines|"
    r"malaysia|japan|tokyo|australia|europe|germany|united states|united kingdom)\b",
    re.IGNORECASE,
)
_ROLE = re.compile(
    r"\b(?:engineer(?:ing)?|developer|programmer|analyst|architect|devops|sqa|designer|"
    r"administrator|officer|specialist|manager|intern(?:ship)?|scientist|consultant|"
    r"tester|lead|technician|executive|trainee|support|associate|expert|researcher|"
    r"admin|staff|instructor|lecturer|auditor|coordinator|head|director)\b|"
    r"ইঞ্জিনিয়ার|প্রোগ্রামার|ডেভেলপার|বিশেষজ্ঞ|কর্মকর্তা",
    re.IGNORECASE,
)
_CLOSED = re.compile(
    r"\b(?:closed|expired|no longer accepting|position filled|vacancy filled|"
    r"applications? (?:ended|over)|not hiring|apply closed)\b|আবেদন শেষ",
    re.IGNORECASE,
)
_CUE = re.compile(
    r"\b(?:deadline|apply (?:by|before|until)|closing date|last date|expires? (?:on|at))\b"
    r"|আবেদনের শেষ|শেষ তারিখ",
    re.IGNORECASE,
)
_JOB_LINK = re.compile(
    r"/(?:jobs?|careers?|vacanc(?:y|ies)|positions?|openings?|opportunities|recruitment)"
    r"(?:[-_](?:post|details?|openings?|view))?[/=?-][^/?#]+|[?&](?:job_?id|jid)=\w+",
    re.IGNORECASE,
)
_TITLE = ".job-title, .job_title, .position-title, .hs_active_job_cat_name, h2, h3, h4, h5, h6"


def _text(el):
    return " ".join(el.get_text(" ", strip=True).split()) if el else ""


def _local(location, text):
    if location:
        return bool(_BD.search(location)) or (
            not _FOREIGN.search(location)
            and structured_jobs.matches_location_filter(
                location, "worldwide,anywhere,global,remote"
            )
        )
    return not _FOREIGN.search(text) or bool(_BD.search(text))


def _card(a):
    # Prefer a bounded card over text from neighbouring vacancies and footer links.
    node = a
    candidate = a
    for _ in range(6):
        if node is None or node.name in ("body", "html", "main", "nav", "footer"):
            break
        text = _text(node)
        if len(text) > 1900:
            break
        if (
            len(
                {
                    link.get("href")
                    for link in node.select("a[href]")
                    if _JOB_LINK.search(link["href"])
                    or re.fullmatch(
                        r"apply now|view details", _text(link), re.IGNORECASE
                    )
                }
            )
            > 1
        ):
            break
        if (
            node.select_one(_TITLE)
            or node.has_attr("data-job-title")
            or node.name == "tr"
        ):
            candidate = node
            if (
                node.name in ("article", "li", "tr")
                or node.has_attr("data-portal-title")
                or node.has_attr("data-job-title")
                or _CLOSED.search(text)
                or _CUE.search(text)
                or re.search(
                    r"(?:job|vacancy|position)[-_ ](?:item|card|listing)",
                    " ".join(node.get("class", [])),
                    re.IGNORECASE,
                )
            ):
                return node
        node = node.parent
    return candidate


def _linked_roles(soup, base, name, org):
    from .dynamic_sources import extract_date_any

    for a in soup.select("a[href]"):
        if a.find_parent(["nav", "header", "footer"]):
            continue
        url = clean_url(a["href"], base)
        if not url or not same_site(base, url) or url.rstrip("/") == base.rstrip("/"):
            continue
        if not (
            _JOB_LINK.search(urlsplit(url).path + "?" + urlsplit(url).query)
            or a.has_attr("data-portal-title")
            or re.fullmatch(r"apply now|view details", _text(a), re.IGNORECASE)
        ):
            continue
        if re.search(
            r"/(?:blog|news|services?|courses?|categories|training|contact|contact-us|sign-in|coming-soon|login)(?:/|\?|$)|\.(?:zip|exe|docx?)$",
            url,
            re.IGNORECASE,
        ):
            continue
        node = _card(a)
        text = _text(node)
        if _CLOSED.search(text):
            continue
        title = node.get("data-job-title") or _text(node.select_one(_TITLE)) or _text(a)
        title = re.split(
            r"\s+(?:deadline|apply now|view details|vacancy|[—-] view the role)\b",
            title,
            flags=re.IGNORECASE,
        )[0].strip()
        if (
            not 4 <= len(title) <= 140
            or not _ROLE.search(title)
            or not _it_role(title, "")
        ):
            continue
        if re.search(
            r"\b(?:hire|hiring process|profile|salary|how to|training|course|team of|join our|learn|blog|subject matter expert)\b",
            title,
            re.IGNORECASE,
        ):
            continue
        loc = node.get("data-portal-location") or _text(
            node.select_one(".job-location, .location, [itemprop=jobLocation]")
        )
        if not _local(loc, text):
            continue
        if not loc and (city := _BD.search(text)):
            loc = city[0]
        cue = _CUE.search(text)
        deadline = text[cue.end() : cue.end() + 55] if cue else text
        day, closes = extract_date_any(deadline)
        if day and day < today():
            continue
        if not day and not (
            node.has_attr("data-portal-title")
            or re.search(
                r"apply now|view (?:details|more)|full[ -]?time|part[ -]?time|openings?|vacanc(?:y|ies)",
                text,
                re.IGNORECASE,
            )
            or _BD.search(text)
        ):
            continue
        info = ""
        if not day or (
            not cue and not (node.has_attr("data-job-title") or node.name == "tr")
        ):
            day = (date.fromisoformat(today()) + timedelta(days=30)).isoformat()
            closes = None
            info = "Rolling ATS opening"
        row = record(
            name,
            "private",
            url,
            title,
            org,
            day,
            location=loc,
            info=info,
            closes=closes,
        )
        row.update(
            origin_kind="company_career", raw_excerpt=text[:900], trust="unverified"
        )
        yield row


def _detail_links(soup, base, known):
    """Some companies show only the role name on the index. Confirm details before publishing."""
    pending = {}
    for a in soup.select("a[href]"):
        title = _text(a)
        if (
            not 4 <= len(title) <= 110
            or not _ROLE.search(title)
            or not _it_role(title, "")
        ):
            continue
        if a.find_parent(["nav", "header", "footer"]) or _CLOSED.search(title):
            continue
        link = clean_url(a["href"], base)
        if not link or not same_site(base, link) or link in known or link == base:
            continue
        path = urlsplit(link).path
        if not _JOB_LINK.search(path) or re.search(
            r"/(?:blog|services?|news|events?|training|courses?|tags?)/|\.(?:zip|exe|pdf|docx?)$",
            path,
            re.IGNORECASE,
        ):
            continue
        if _CLOSED.search(_text(_card(a))):
            continue
        pending.setdefault(link, title)
    return pending


def _detail_role(body, url, org, name, title):
    from .dynamic_sources import extract_date_any

    html = body.decode("utf8", "replace")
    soup = BeautifulSoup(html, "html.parser")
    for el in soup.select("nav, footer, header, aside, .related-jobs, .other-jobs"):
        el.decompose()
    text = _text(soup.select_one("main") or soup)[:14000]
    if _CLOSED.search(text) or title.casefold() not in text.casefold():
        return None
    cue = _CUE.search(text)
    day, closes = (
        extract_date_any(text[cue.end() : cue.end() + 70]) if cue else (None, None)
    )
    if day and day < today():
        return None
    city = _BD.search(text)
    if not _local("", text) or not re.search(
        r"\b(?:responsibilities|qualifications?|requirements?|experience)\b",
        text,
        re.IGNORECASE,
    ):
        return None
    if not day:
        return None
    return {
        **record(
            name,
            "private",
            url,
            title,
            org,
            day,
            location=city[0] if city else "",
            closes=closes,
        ),
        "trust": "unverified",
        "origin_kind": "company_career",
        "raw_excerpt": text[:900],
    }


def parse_page(body, url, name, org, *, soup=None):
    """Only publish technical roles with a concrete public vacancy URL."""
    html = body.decode("utf-8", "replace") if isinstance(body, bytes) else body
    soup = soup or BeautifulSoup(html, "html.parser")
    linked = {
        (r["url"], r["title"].casefold()): r
        for r in _linked_roles(soup, url, name, org)
    }
    for row in structured_jobs.extract_jsonld_jobs(
        html, url, org, origin_kind="company_career", recent_rolling_days=60
    ):
        link = clean_url(row["url"])
        if not link or not (same_site(url, link) or ats(link)):
            continue
        if not _it_role(row["title"], "") or not _local(row["location"], row["title"]):
            continue
        if _CLOSED.search(row.get("raw_excerpt", "")):
            continue
        row.update(source=name, trust="unverified", url=link)
        linked[link, row["title"].casefold()] = row
    more = []
    for a in soup.select("a[href]"):
        href = clean_url(a["href"], url)
        if not href or not same_site(href, url) or href.rstrip("/") == url.rstrip("/"):
            continue
        if (
            "next" in a.get("rel", []) and _CAREER.search(urlsplit(href).path)
        ) or re.fullmatch(
            r"(?:next(?: page)?|(?:see|view|explore|browse) (?:all |open )?(?:jobs|openings|positions|vacancies))\s*[›→»]?",
            _text(a),
            re.IGNORECASE,
        ):
            more.append(href)
    return list(linked.values()), list(dict.fromkeys(more))


def fetch_career(client, name, url, config):
    """Revisit the head every pass and rotate through any deeper listing pages."""
    from .dynamic_sources import fetch_ats

    org = config.get("org") or name
    if config.get("_company"):
        name = f"{org} · Careers"
    if config.get("provider"):
        rows, warnings = fetch_ats(client, org, "private", config)
        for row in rows:
            row["source"] = name
        return rows, [w for w in warnings if "outside location filter" not in w]
    config.pop("scan_status", None)
    policy, results, seen, details = {}, {}, set(), {}
    cursor = clean_url(config.get("_more"), url)
    queue = [url]
    if cursor and same_site(cursor, url) and cursor != url:
        queue.append(cursor)
    while queue and len(seen) < 4:
        page = queue.pop(0)
        if page in seen:
            continue
        seen.add(page)
        try:
            final, body, _, _, _ = fetch_page(client, page, robots=policy)
        except (ValueError, httpx.HTTPError, OSError):
            if page == url:
                raise
            # An obsolete pagination link must not discard new jobs on the first page.
            config["_more"] = ""
            config["scan_status"] = "pagination_retry"
            break
        if ats(final):
            config["linked_ats"] = [final]
            config["scan_status"] = "linked_ats"
            return [], []
        if not same_site(final, url):
            raise ValueError("Career page changed domains")
        html = body.decode("utf8", "replace")
        soup = BeautifulSoup(html, "html.parser")
        rows, more = parse_page(html, final, name, org, soup=soup)
        results.update({r["id"]: r for r in rows})
        details.update(_detail_links(soup, final, {r["url"] for r in rows}))
        if page == url:
            if not rows:
                visible = _text(soup)[:2000]
                if len(visible) < 40 or re.search(
                    r"\b(?:sign in to|log in to|access denied|just a moment|enable javascript)\b",
                    visible,
                    re.IGNORECASE,
                ):
                    config["scan_status"] = "needs_review"
                else:
                    config["scan_status"] = "no_parsed_roles"
            config["linked_ats"] = [link for link in discover(soup, final) if ats(link)]
        if page != url or not cursor:
            queue.extend(p for p in more if p not in seen and p not in queue)
    if config.get("scan_status") != "pagination_retry":
        config["_more"] = next((p for p in queue if p not in seen), "")
    if details:
        start = int(config.get("_detail_offset", 0)) % len(details)
        batch = list(details.items())[start : start + 4]
        config["_detail_offset"] = (start + len(batch)) % len(details)
        for link, title in batch:
            try:
                actual, content, _, _, _ = fetch_page(client, link, robots=policy)
                if same_site(actual, url):
                    row = _detail_role(content, actual, org, name, title)
                    if row:
                        results[row["id"]] = row
            except (ValueError, httpx.HTTPError, OSError) as exc:
                config["scan_status"] = "detail_retry"
                if isinstance(
                    exc, httpx.HTTPStatusError
                ) and exc.response.status_code in (403, 429, 503):
                    break
    if results and config.get("scan_status") not in (
        "detail_retry",
        "pagination_retry",
    ):
        config["scan_status"] = "roles_found"
    return list(results.values()), []
