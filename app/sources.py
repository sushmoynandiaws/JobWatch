"""Public listing adapters. Only use known source hosts, never user-supplied URLs."""

import hashlib
import logging
import re
import time
import unicodedata
from datetime import date, datetime, timedelta
from datetime import time as clock
from urllib.parse import parse_qsl, urlencode, urljoin, urlsplit
from zoneinfo import ZoneInfo

import httpx
from bs4 import BeautifulSoup

DH = ZoneInfo("Asia/Dhaka")
BDJOBS_API = "https://api.bdjobs.com/Jobs/api/JobSearch/GetJobSearch"
BDJOBS_IT = "BDJobs · CSE & IT"
UNJOBS_BD = "https://unjobs.org/duty_stations/bangladesh"
LIVE = "https://www.bdjobslive.com/bdjobs-circular/"
GOV = "https://bdgovtjob.net/category/government-jobs-circular/"
TBS = "https://www.tbsnews.net/jobs"
MONTHS = [
    "জানুয়ারি",
    "ফেব্রুয়ারি",
    "মার্চ",
    "এপ্রিল",
    "মে",
    "জুন",
    "জুলাই",
    "আগস্ট",
    "সেপ্টেম্বর",
    "অক্টোবর",
    "নভেম্বর",
    "ডিসেম্বর",
]


def normalize(value):
    return unicodedata.normalize("NFC", " ".join(value.split()).casefold()).translate(
        str.maketrans("০১২৩৪৫৬৭৮৯", "0123456789")
    )


def today():
    return datetime.now(DH).date().isoformat()


def date_from_bn(value):
    value = normalize(value)
    for num, month in enumerate(MONTHS, 1):
        result = re.search(
            r"(?<!\d)(\d{1,2})\s+" + normalize(month) + r"\s+(\d{4})", value
        )
        if result:
            try:
                d = date(int(result[2]), num, int(result[1]))
                stamp = None
                match = re.search(
                    r"(সকাল|বিকাল|বিকেল|দুপুর|রাত)\s*(\d{1,2})[:.](\d{2})",
                    value[result.end() :],
                )
                if match and 1 <= int(match[2]) <= 12:
                    hour = int(match[2]) % 12 + (12 if match[1] != "সকাল" else 0)
                    if match[1] == "রাত" and int(match[2]) == 12:
                        hour = 0
                    stamp = int(
                        datetime.combine(d, clock(hour, int(match[3])), DH).timestamp()
                    )
                return d.isoformat(), stamp
            except ValueError:
                return None, None
    return None, None


def record(
    source,
    sector,
    url,
    title,
    org,
    day,
    location="",
    info="",
    grade=None,
    closes=None,
    work_mode="",
    seniority="",
    salary_text="",
):
    # ActionAid issues a new opaque detail URL on each refresh.
    identity = (
        day + "|" + normalize(location)
        if source == "ActionAid Bangladesh"
        else url.split("?")[0]
    )
    if source != "ActionAid Bangladesh":
        # Some ATS detail links differ only by requisition ID.
        params = sorted(
            (k.lower(), v) for k, v in parse_qsl(urlsplit(url).query)
            if k.lower() in {"id", "jid", "jobid", "job_id", "job", "gh_jid", "requisitionid"}
        )
        if params:
            identity += "?" + urlencode(params)
    key = "|".join([normalize(org), normalize(title), identity])
    row = {
        "id": hashlib.sha256(key.encode()).hexdigest()[:24],
        "source": source,
        "sector": sector,
        "url": url,
        "title": title[:240],
        "org": org[:240],
        "deadline": day,
        "location": location[:140],
        "info": info[:350],
        "grade": grade,
        "closes": closes,
    }
    if work_mode:
        row["work_mode"] = work_mode
    if seniority:
        row["seniority"] = seniority
    if salary_text:
        row["salary_text"] = salary_text
    return row


def page(client, url):
    resp = client.get(url)
    resp.raise_for_status()
    return BeautifulSoup(resp.content.decode("utf8", errors="replace"), "html.parser")


def live_items(doc, sector):
    for a in doc.select('a[href^="/bdjobs-details/"]'):
        parts = list(a.stripped_strings)
        if len(parts) < 6 or not a.select_one("h3"):
            continue
        try:
            day = datetime.strptime(parts[-1], "%b %d, %Y").date().isoformat()
        except ValueError:
            continue

        # Internships can omit the employment type. Read by label icon, not position.
        def field(marker, anchor=a):
            node = anchor.select_one(".lucide-" + marker)
            return node.parent.get_text(" ", strip=True) if node else ""

        info = [field(k) for k in ("clock", "briefcase", "graduation-cap")]
        yield record(
            "BDJobs Live",
            sector,
            urljoin(LIVE, a["href"]),
            parts[0],
            parts[1],
            day,
            field("map-pin"),
            " · ".join(v for v in info if v and not v.startswith("null")),
        )


def tbs_items(doc):
    for card in doc.select(".card-section"):
        a = card.select_one('a[href^="/job/"]')
        dt = card.select_one(".date-display-single")
        if not a or not dt:
            continue
        try:
            day = (
                datetime.strptime(dt.get_text(strip=True), "%d/%m/%Y")
                .date()
                .isoformat()
            )
        except ValueError:
            continue
        title, _, org = a.get_text(" ", strip=True).partition("|")
        yield record(
            "The Business Standard",
            "private",
            urljoin(TBS, a["href"]),
            title.strip(),
            org.strip() or "See listing",
            day,
        )


def govt_items(doc, url):
    facts = {}
    for row in doc.select("table tr"):
        th, td = row.find("th"), row.find("td")
        if th and td:
            facts[normalize(th.get_text(strip=True))] = td.get_text(" ", strip=True)

    def get(key):
        return next((v for k, v in facts.items() if normalize(key) in k), "")

    org = get("প্রতিষ্ঠানের নাম")
    ending = get("আবেদনের শেষ")
    day, closes = date_from_bn(ending)
    if not org or not day or len(re.findall(r"\d{4}", normalize(ending))) > 1:
        return
    sector_info = get("চাকরির ধরন")
    if any(x in sector_info for x in ("বেসরকারি", "প্রাইভেট", "এনজিও")):
        return
    location = get("লোকেশন")
    for row in doc.select("table tr"):
        cell = row.select_one(".jc-post-info")
        tds = row.find_all("td")
        if cell and cell.find("strong"):
            title = cell.strong.get_text(" ", strip=True)
            info = cell.get_text(" ", strip=True).removeprefix(title).strip()
        elif (
            len(tds) == 4
            and "গ্রেড" in tds[-1].text
            and normalize(tds[0].text).strip(".").isdigit()
        ):
            title, info = (
                tds[1].get_text(" ", strip=True),
                tds[3].get_text(" ", strip=True),
            )
        else:
            continue
        grade = re.search(r"(\d{1,2})(?:তম|ম|য়|য়|র্থ|ষ্ঠ|শ)?\s*গ্রেড", normalize(info))
        number = int(grade[1]) if grade and 0 < int(grade[1]) <= 20 else None
        yield record(
            "BD Govt Job", "govt", url, title, org, day, location, info, number, closes
        )


def gov_fetch(client, url, *, cursor=None):
    doc = page(client, url)
    links = [a["href"] for a in doc.select("article .bdg-card-title a[href]")]
    if not links:
        raise ValueError("No government circular links")
    # Retain the original watched bulletin while the initial archive sweep catches up.
    if today() <= "2027-01-14":
        links.append("https://bdgovtjob.net/bitac-job-circular/")
    yield from _read_gov_links(client, links)
    if cursor is not None and url == GOV:
        pages = [int(m[1]) for a in doc.select("a[href]")
                 if (m := re.fullmatch(re.escape(GOV) + r"page/(\d+)/?", a["href"]))]
        if pages:
            total = max(pages)
            pg = min(total, max(2, int(cursor.get("next_page", 2))))
            archive = page(client, f"{GOV}page/{pg}/")
            archive_links = [a["href"] for a in archive.select("article .bdg-card-title a[href]")]
            if not archive_links:
                raise ValueError("Empty government archive page")
            yield from _read_gov_links(client, [link for link in archive_links if link not in links])
            cursor.update(total_pages=total, next_page=pg + 1 if pg < total else 2)


def _read_gov_links(client, links):
    failed = 0
    for link in dict.fromkeys(links):
        if urlsplit(link).netloc != "bdgovtjob.net" or not link.startswith("https://"):
            continue
        time.sleep(0.9)
        try:
            for row in govt_items(page(client, link), link):
                if row["deadline"] >= today():
                    yield row
        except httpx.HTTPStatusError as exc:
            if exc.response.status_code in {403, 429}:
                raise
            failed += 1
        except httpx.RequestError:
            failed += 1
    if failed:
        raise ValueError(f"{failed} detail pages unavailable")


def official(client, url):
    # This is a manually checked, notice-specific adapter. Stop on a new circular.
    a = page(client, url).select_one('a[href*="20261213.pdf"]')
    if not a:
        return
    m = re.search(
        r"(\d{1,2} \w{3} \d{4}) (\d+:\d+:\d+ [AP]M)", a.get_text(" ", strip=True)
    )
    if not m:
        return
    cutoff = datetime.strptime(m[0], "%d %b %Y %I:%M:%S %p").replace(tzinfo=DH)
    yield record(
        "BITAC · Teletalk",
        "govt",
        url,
        "Assistant Programmer",
        "BITAC",
        cutoff.date().isoformat(),
        "",
        "CS / CSE / EEE / ICT · honours or equivalent · "
        "minimum second class · 18–32 on 1 Dec 2026 · Circular 269, post 02",
        9,
        int(cutoff.timestamp()),
    )


def live(sector):
    return lambda client, url: live_items(page(client, url), sector)


DU = "https://jobs.du.ac.bd/"
ICDDR = "https://career.icddrb.org/"


def university(client, url):
    for card in page(client, url).select(".card-block-info"):
        title = card.select_one("h6 a[href]")
        deadline = card.select_one("li .text-success")
        if (
            not title
            or not deadline
            or not title["href"].startswith(DU + "job_details/")
        ):
            continue
        line = deadline.get_text(" ", strip=True)
        if "(Open)" not in line:
            continue
        day = date.fromisoformat(line.split()[0]).isoformat()
        meta = " ".join(card.select_one("li").get_text(" ", strip=True).split())
        grade = re.search(r"Grade\s*(\d+)", meta, re.IGNORECASE)
        yield record(
            "University of Dhaka",
            "govt",
            title["href"],
            title.get_text(" ", strip=True),
            "University of Dhaka",
            day,
            "Dhaka",
            meta,
            int(grade[1]) if grade else None,
        )


def research(client, url):
    for row in page(client, url).select("tr"):
        a = row.select_one("a[href*='vacancy-preview/']")
        cells = row.select("td")
        if (
            not a
            or len(cells) < 3
            or not a["href"].startswith(ICDDR + "vacancy-preview/")
        ):
            continue
        try:
            day = (
                datetime.strptime(cells[-1].get_text(strip=True), "%B %d, %Y")
                .date()
                .isoformat()
            )
        except ValueError:
            continue  # No invented cutoff for 'Until filled'.
        yield record(
            "icddr,b",
            "private",
            a["href"],
            a.get_text(" ", strip=True),
            "icddr,b",
            day,
            info=cells[-2].get_text(" ", strip=True),
        )


EASTERN = "https://easternuni.edu.bd/career"
PRESIDENCY = "https://pu.edu.bd/careers"
ACTION = "https://jobs.actionaidbd.org/vacancy"
UNICEF = "https://jobs.unicef.org/sitemap.xml"


def clean(node):
    return " ".join(node.stripped_strings) if node else ""


def cutoff(text):
    m = re.search(r"Deadline:\s*(\d{1,2} \w+ \d{4})", text, re.IGNORECASE)
    if m:
        for fmt in ("%d %b %Y", "%d %B %Y"):
            try:
                return datetime.strptime(m[1], fmt).date().isoformat()
            except ValueError:
                continue
    return None


def campuses(client, url):
    d = page(client, url)
    if url == PRESIDENCY:
        for card in d.select(".job-card"):
            title = clean(card.select_one(".job-title"))
            day = cutoff(clean(card.select_one(".job-deadline")))
            if day and title:
                yield record(
                    "Presidency University",
                    "private",
                    url,
                    title,
                    "Presidency University",
                    day,
                    "Dhaka",
                    clean(card.select_one(".job-meta span")),
                )
    else:
        for title in d.select("h3"):
            card = title.find_parent("div", class_="rounded-xl")
            day = cutoff(clean(card))
            if day and clean(title):
                yield record(
                    "Eastern University",
                    "private",
                    url,
                    clean(title),
                    "Eastern University",
                    day,
                    "Savar, Dhaka",
                    clean(title.parent.select_one("p:last-child")),
                )


def actionaid(client, url):
    for card in page(client, url).select(".job-card"):
        name = card.select_one(".job-title")
        a = card.select_one("a.view-details-btn[href]")
        day = cutoff(clean(card))
        if (
            not name
            or not day
            or not a
            or not a["href"].startswith("https://jobs.actionaidbd.org/job-details/")
        ):
            continue
        title = " ".join(
            s.strip() for s in name.find_all(string=True, recursive=False)
        ).strip()
        if title:
            yield record(
                "ActionAid Bangladesh",
                "private",
                a["href"],
                title,
                "ActionAid Bangladesh",
                day,
                clean(card.select_one(".job-detail")),
            )


def unicef(client, url):
    r = client.get(url)
    r.raise_for_status()
    for link in dict.fromkeys(
        re.findall(
            r"<loc>(https://jobs\.unicef\.org/jobs/[\w-]*bangladesh[\w-]*)</loc>",
            r.text,
        )
    ):
        time.sleep(5)
        d = page(client, link)
        # The structured-data expiry is the page lifetime. Use the visible closing time.
        m = re.search(
            r"Closing at:\s*(\d{1,2} \w+ \d{4} - \d{2}:\d{2}) \+06\b", clean(d)
        )
        title = clean(d.select_one("h1.job-title"))
        if m and title:
            end = datetime.strptime(m[1], "%d %b %Y - %H:%M").replace(tzinfo=DH)
            yield record(
                "UNICEF Bangladesh",
                "private",
                link,
                title,
                "UNICEF",
                end.date().isoformat(),
                closes=int(end.timestamp()),
            )


_BDJOBS_GOVT_ORG_RE = re.compile(
    r"\b(?:government of|govt\.? of|ministry of|directorate of)\b|"
    r"গণপ্রজাতন্ত্রী|মন্ত্রণালয়|মন্ত্রণালয়|অধিদপ্তর|সরকারি",
    re.IGNORECASE,
)


def _plain_snippet(raw: str, limit: int = 240) -> str:
    if not raw:
        return ""
    if "<" in raw or "&" in raw:
        text = " ".join(BeautifulSoup(raw, "html.parser").stripped_strings)
    else:
        text = " ".join(raw.split())
    return text[:limit]


def _bdjobs_deadline(item: dict) -> str | None:
    raw_iso = str(item.get("deadlineDB") or "").strip()
    if len(raw_iso) >= 10 and re.fullmatch(r"20\d{2}-\d{2}-\d{2}", raw_iso[:10]):
        try:
            return date.fromisoformat(raw_iso[:10]).isoformat()
        except ValueError:
            pass
    raw_txt = str(item.get("deadline") or "").strip()
    for fmt in ("%b %d, %Y", "%d %b %Y", "%Y-%m-%d"):
        try:
            return datetime.strptime(raw_txt, fmt).date().isoformat()
        except ValueError:
            continue
    return None


def bdjobs_official(
    client,
    url,
    *,
    pages: int = 3,
    cursor: dict | None = None,
    keyword: str = "",
    category: int | None = None,
    source_name: str = "BDJobs.com Official",
):
    """Fetch newest live Bangladesh listings directly from BDJobs.com's public JSON API."""
    cur_today = today()
    seen_ids: set[str] = set()
    base = url.split("?")[0] or BDJOBS_API
    kw_qs = f"&keyword={keyword}" if keyword else ""
    if category is not None:
        kw_qs += f"&category={category}"
    headers = {
        "Accept": "application/json",
        "Origin": "https://jobs.bdjobs.com",
        "Referer": "https://jobs.bdjobs.com/",
    }
    # Always cover the head. Sweep the rest with one overlapping page, even
    # when the first page is unchanged. The caller commits cursor + jobs together.
    start = max(2, int(cursor.get("next_page", 2))) if cursor is not None else 2
    for pg in [1, *range(start, start + max(0, pages - 1))]:
        resp = client.get(
            f"{base}?pg={pg}&rpp=50&isPro=0{kw_qs}",
            headers=headers,
        )
        resp.raise_for_status()
        payload = resp.json()
        if "data" not in payload or str(payload.get("statuscode", "1")) != "1":
            raise ValueError("Unexpected Bdjobs response")
        total = int((payload.get("common") or {}).get("totalpages") or 0)
        items = [*(payload.get("data") or []), *(payload.get("premiumData") or [])]
        if not items:
            if total and pg <= total:
                raise ValueError("Empty page within Bdjobs result set")
            if cursor is not None:
                cursor["next_page"] = 2
            break
        for it in items:
            if not isinstance(it, dict):
                continue
            jid = str(it.get("Jobid") or "").strip()
            if not jid.isdigit() or jid in seen_ids:
                continue
            seen_ids.add(jid)
            title = " ".join(
                str(it.get("jobTitle") or it.get("JobTitleBng") or "").split()
            ).strip()
            org = " ".join(str(it.get("companyName") or "").split()).strip()
            day = _bdjobs_deadline(it)
            if len(title) < 3 or not org or not day or day < cur_today:
                continue
            loc = " ".join(str(it.get("location") or "Bangladesh").split()).strip()
            exp_raw = _plain_snippet(str(it.get("experience") or ""), 60)
            exp_label = (
                "No experience required"
                if exp_raw.strip().upper() == "NA"
                else exp_raw
            )
            wp_tokens = {
                p.strip().lower()
                for p in str(it.get("WorkPlace") or "").split(",")
                if p.strip()
            }
            if "home" in wp_tokens and "office" in wp_tokens:
                work_mode = "hybrid"
            elif "home" in wp_tokens:
                work_mode = "remote"
            elif "office" in wp_tokens:
                work_mode = "onsite"
            else:
                work_mode = ""
            job_type = str(it.get("JobType") or "").lower()
            seniority = "intern" if "intern" in job_type else ""
            raw_sal = " ".join(str(it.get("Salary") or "").split()).strip()
            sal_snippet = "" if raw_sal in ("", "--", "-") else raw_sal[:60]
            bits = [
                _plain_snippet(str(it.get("eduRec") or ""), 210),
                exp_label,
                sal_snippet,
                _plain_snippet(str(it.get("jobContext") or ""), 80),
            ]
            info = " · ".join(b for b in bits if b)
            sector = "govt" if _BDJOBS_GOVT_ORG_RE.search(org) else "private"
            yield record(
                source_name,
                sector,
                f"https://bdjobs.com/h/details/{jid}",
                title,
                org,
                day,
                location=loc or "Bangladesh",
                info=info,
                work_mode=work_mode,
                seniority=seniority,
            )
        if cursor is not None:
            cursor["total_pages"] = total
            if (total and pg >= total) or (not total and len(payload["data"] or []) < 50):
                cursor["next_page"] = 2
                break
            if pg > 1:
                cursor["next_page"] = max(start + 1, pg)


_TEXTILE_KEYWORDS = ("textile", "garments", "merchandiser", "apparel")
_BDJOBS_SECTOR_KEYWORDS = (
    "fresher",
    "intern",
    "trainee",
    "hybrid",
    "remote",
    "software",
    "bank",
    "accounts",
    "engineer",
    "ngo",
    "marketing",
    "human resources",
    "supply chain",
    "designer",
    "pharma",
    "lecturer",
    "agriculture",
    "legal",
)


def bdjobs_it(client, url, *, cursor=None):
    """Scan Bdjobs' IT & Telecommunication category, including cross-listed IT positions."""
    yield from bdjobs_official(
        client, url, category=8, pages=6, cursor=cursor, source_name=BDJOBS_IT
    )


def bdjobs_textile_rmg(client, url, *, pages_per_kw: int = 2):
    """Fetch dedicated Bangladesh Textile, RMG, Merchandising & Apparel vacancies."""
    seen_urls: set[str] = set()
    for kw in _TEXTILE_KEYWORDS:
        for row in bdjobs_official(
            client,
            url,
            pages=pages_per_kw,
            keyword=kw,
            source_name="BDJobs · Textile & RMG",
        ):
            if row["url"] in seen_urls:
                continue
            seen_urls.add(row["url"])
            yield row


def bdjobs_all_sectors(client, url, *, keywords=_BDJOBS_SECTOR_KEYWORDS):
    """Fetch freshest openings across all major Bangladesh career sectors from BDJobs API."""
    seen_urls: set[str] = set()
    failures = []
    for kw in keywords:
        try:
            for row in bdjobs_official(
                client,
                url,
                pages=1,
                keyword=kw,
                source_name="BDJobs · Sectors",
            ):
                if row["url"] in seen_urls:
                    continue
                seen_urls.add(row["url"])
                yield row
        except Exception as exc:
            if isinstance(exc, httpx.HTTPStatusError) and exc.response.status_code in (403, 429):
                raise
            failures.append(kw)
            logging.getLogger("jobwatch").debug(
                "BDJobs sector %s skipped: %s", kw, type(exc).__name__
            )
    if failures:
        raise ValueError("Incomplete Bdjobs sector scan")


def unjobs_bd(client, url):
    """Fetch open UN / INGO duty-station vacancies in Bangladesh from UNJobs."""
    doc = page(client, url)
    default_day = (date.fromisoformat(today()) + timedelta(days=14)).isoformat()
    seen_urls: set[str] = set()
    for card in doc.select("div.job"):
        a = card.find("a", class_="jtitle") or card.find("a", href=True)
        if not a:
            continue
        title = " ".join(a.get_text(" ", strip=True).split()).strip()
        href = urljoin(url, a.get("href", ""))
        if len(title) < 4 or not href.startswith("https://unjobs.org/vacancies/"):
            continue
        if href in seen_urls:
            continue
        seen_urls.add(href)
        lines = [ln.strip() for ln in card.stripped_strings if ln.strip()]
        org = "UN / INGO Bangladesh"
        for ln in lines[1:]:
            if ln.lower().startswith("updated"):
                break
            if len(ln) >= 2 and ln != title:
                org = ln[:160]
                break
        yield record(
            "UNJobs Bangladesh",
            "private",
            href,
            title,
            org,
            default_day,
            location="Bangladesh",
            info="UN / INGO opening in Bangladesh",
        )


FEEDS = {
    BDJOBS_IT: (BDJOBS_API + "?category=8&isPro=0", bdjobs_it),
    "BDJobs.com Official": (BDJOBS_API + "?pg=1&rpp=50&isPro=0", bdjobs_official),
    "BDJobs · Textile & RMG": (
        BDJOBS_API + "?keyword=textile&isPro=0",
        bdjobs_textile_rmg,
    ),
    "BDJobs · Sectors": (
        BDJOBS_API + "?isPro=0&sectors=1",
        bdjobs_all_sectors,
    ),
    "UNJobs Bangladesh": (UNJOBS_BD, unjobs_bd),
    "BDJobs Live · Latest": (LIVE + "new-job-circular-in-bangladesh", live("private")),
    "BDJobs Live · Government": (LIVE + "government-jobs-in-bangladesh", live("govt")),
    "The Business Standard": (TBS, lambda c, u: tbs_items(page(c, u))),
    "BITAC · Teletalk": ("https://bitac.teletalk.com.bd/bitac2026/", official),
    "BDJobs Live · IT": (LIVE + "it-telecommunication-jobs", live("private")),
    "BD Govt Job": (GOV, gov_fetch),
    "University of Dhaka": (DU, university),
    "icddr,b": (ICDDR, research),
    "Eastern University": (EASTERN, campuses),
    "Presidency University": (PRESIDENCY, campuses),
    "ActionAid Bangladesh": (ACTION, actionaid),
    "UNICEF Bangladesh": (UNICEF, unicef),
}

for label, slug in {
    "Finance": "accounting-finance",
    "Agriculture": "agriculture-plant-animal-fisheries",
    "Banking": "bank-financial-institution",
    "Education": "education-training",
    "Design": "design-creative",
    "Engineering": "engineer-architects",
    "HR": "hr-organizational-development",
    "Legal": "law-legal",
    "Health": "medical-pharmaceutical",
    "Marketing": "marketing-sales",
    "Development": "ngo-development",
    "Supply chain": "supply-chain-procurement",
    "Support": "customer-service-call-centre",
    "Garments": "garments-textile",
    "Media": "media-advertising-event-management",
    "Administration": "general-management-admin",
    "Research": "research-consultancy",
    "Hospitality": "hospitality-travel-tourism",
    "Commercial": "commercial",
    "Regulatory affairs": "company-secretary-regulatory-affairs",
    "Data entry": "data-entry-operator-bpo",
    "Delivery": "delivery-man",
    "Driving": "driver",
    "E-commerce": "e-commerce-digital-marketing",
    "Construction and repairs": "electrician-construction-repair",
    "Graphic design": "graphic-designer",
    "Healthcare": "healthcare-medical",
    "Technical trades": "mechanic-technician",
    "Nursing": "nurse",
    "Office assistants": "office-assistant-peon",
    "Production": "production-operation",
    "Reception": "receptionist-personal-assistant",
    "Sales representatives": "sales-representative-sr",
    "Security guards": "security-guard",
    "Security services": "security-support-service",
    "Retail": "shopkeeper-showroom-assistant",
    "Other fields": "others",
    "Full time": "full-time",
}.items():
    FEEDS["BDJobs Live · " + label] = (LIVE + slug + "-jobs", live("private"))

for label, slug in {
    "Internships": "internship-opportunity",
    "Part time": "part-time-jobs",
    "Contracts": "contractual-jobs",
    "Entry level": "fresher-jobs",
    "Closing tomorrow": "deadline-tomorrow",
    "Featured": "hot-jobs",
    "Remote": "work-from-home",
}.items():
    FEEDS["BDJobs Live · " + label] = (LIVE + slug, live("private"))
