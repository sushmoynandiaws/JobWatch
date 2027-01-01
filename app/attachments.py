"""Read only known public listing pages and vacancy-related attachments."""

import re
from urllib.parse import urldefrag, urljoin, urlsplit

from .sources import EASTERN, PRESIDENCY, clean, normalize, page

BITAC = "https://bitac.teletalk.com.bd/bitac2026/"
PAGES = {
    "jobs.du.ac.bd": r"/job_details/\d+",
    "bitac.teletalk.com.bd": r"/bitac2026/",
    "bdgovtjob.net": r"/[\w-]+/",
    "www.bdjobslive.com": r"/bdjobs-details/[\w.-]+",
    "www.tbsnews.net": r"/job/[\w.-]+",
    "career.icddrb.org": r"/vacancy-preview/\d+",
    "easternuni.edu.bd": r"/career",
    "pu.edu.bd": r"/careers",
    "jobs.actionaidbd.org": r"/job-details/[\w=-]+",
    "jobs.unicef.org": r"/jobs/[\w-]+",
    "api.bdjobs.com": r"/Jobs/api/JobSearch/GetJobSearch",
    "unjobs.org": r"/vacancies/\d+",
}
FILES = {
    "jobs.du.ac.bd": r"/storage/circular/",
    "bitac.teletalk.com.bd": r"/bitac2026/docs/",
    "webapi.easternuni.edu.bd": r"/media/career/",
    "jobs.actionaidbd.org": r"/uploads/circular/",
    "i0.wp.com": r"/bdgovtjobnet\d*\.wordpress\.com/wp-content/uploads/\d{4}/\d\d/",
    "bdgovtjob.net": r"/wp-content/uploads/\d{4}/\d\d/",
    "www.tbsnews.net": r"/sites/default/files/",
    "www.bdjobslive.com": r"/(?:media/v1/job_files|uploads|storage|files)/",
    "career.icddrb.org": r"/(?:uploads|attachments|files|storage|images)/",
    "pu.edu.bd": r"/(?:uploads|images|storage|assets)/",
    "easternuni.edu.bd": r"/(?:media|uploads)/",
    "jobs.unicef.org": r"/(?:uploads|files|assets)/",
    "www.unicef.org": r"/(?:bangladesh|careers)/media/",
    "api.bdjobs.com": r"/(?:uploads|files|attachments)/",
    "unjobs.org": r"/(?:uploads|files|attachments)/",
}
SCOPES = {
    "www.bdjobslive.com": "main",
    "www.tbsnews.net": "article.node-jobs .section-content",
    "career.icddrb.org": ".job-details",
    "jobs.unicef.org": ".job-description",
}
QUAL = re.compile(
    r"education(?:al)?(?: qualifications?| requirements?)?|required qualification|qualifications?|academic requirements?|experience requirements?|requirements|person specification|to qualify|what you bring|skills and experience|শিক্ষাগত যোগ্যতা|অভিজ্ঞতা",
    re.IGNORECASE,
)


def allowed(url, patterns):
    u = urlsplit(url)
    return bool(
        u.scheme == "https"
        and not u.query
        and not u.fragment
        and u.netloc in patterns
        and not re.search(r"(?:^|/)\.{1,2}(?:/|$)|%2[ef]|%5c|\\", u.path, re.IGNORECASE)
    )


def permitted(url):
    if not allowed(url, FILES):
        return False
    u = urlsplit(url)
    return bool(
        re.fullmatch(
            FILES[u.netloc] + r"[\w%.,()+-]+(?:/[\w%.,()+-]+)*\.(?:pdf|jpe?g|png|webp)",
            u.path,
            re.IGNORECASE,
        )
    )


def detail(client, url):
    u = urlsplit(url)
    if not allowed(url, PAGES) or not re.fullmatch(PAGES[u.netloc], u.path):
        raise ValueError("Unapproved listing origin")
    return page(client, url)


def excerpt(scope, host):
    if host == "www.bdjobslive.com":
        return " · ".join(
            clean(x)
            for x in scope.select(
                "#section-education,#section-experience,#section-skills,#section-requirements"
            )
        )[:1250]
    if host in ("bdgovtjob.net", "jobs.du.ac.bd", "bitac.teletalk.com.bd"):
        return ""
    if host == "pu.edu.bd":
        heading = scope.find("h4", string=re.compile("Requirements", re.IGNORECASE))
        if heading and heading.find_next_sibling():
            return ("Requirements " + clean(heading.find_next_sibling()))[:1250]
    text = clean(scope)
    if host == "www.tbsnews.net":
        for node in scope.select("strong,b,h2,h3,h4"):
            header = clean(node)
            if re.match(
                r"^(?:\d+[. ]+\s*)?(?:education|qualifications?\b|academic qualification)",
                header,
                re.IGNORECASE,
            ):
                start = text.find(header)
                if start >= 0:
                    return text[start : start + 1250]
    hit = re.search(
        r"\b(?:to qualify|minimum requirements|experience requirement:|required qualification|educational qualification|requirements PhD|qualifications required|education:)",
        text,
        re.IGNORECASE,
    ) or QUAL.search(text)
    return text[hit.start() : hit.start() + 1250] if hit else ""


def discover(client, job, doc=None):
    host = urlsplit(job.url).netloc
    doc = doc or detail(client, job.url)
    if job.url == PRESIDENCY:
        scope = next(
            (
                x
                for x in doc.select(".job-card")
                if normalize(clean(x.select_one(".job-title"))) == normalize(job.title)
            ),
            None,
        )
    elif job.url == EASTERN:
        scope = next(
            (
                x.find_parent("div", class_="rounded-xl")
                for x in doc.select("h3")
                if normalize(clean(x)) == normalize(job.title)
            ),
            None,
        )
    elif host == "bdgovtjob.net":
        scope = doc.select_one(".jc-media-section") or doc.select_one(".entry-content")
    elif host in SCOPES:
        scope = doc.select_one(SCOPES[host])
    else:
        scope = doc
    if not scope:
        return {"links": [], "text": "", "status": "review"}
    links = []
    unsupported = False
    for node in scope.select("a[href],iframe[src],img[src],embed[src],object[data]"):
        raw = (
            node.get("href")
            or node.get("data-src")
            or node.get("src")
            or node.get("data")
            or ""
        )
        if raw.startswith("data:"):
            continue
        url = urldefrag(urljoin(job.url, raw)).url
        if host == "jobs.du.ac.bd" and "/storage/circular/" not in url:
            continue
        if job.url == BITAC and not url.endswith("/20261213.pdf"):
            continue
        if not re.search(r"\.(pdf|png|jpe?g|webp)$", urlsplit(url).path, re.IGNORECASE):
            continue
        desc = clean(node) + " " + node.get("alt", "") + " " + urlsplit(url).path
        if re.search(
            r"application[ _-]form|competency.framework|logo|icon|avatar|facebook|banner[-_]ad|-\d{2,3}x\d{2,3}\.",
            desc,
            re.IGNORECASE,
        ):
            continue
        if (
            node.name == "img"
            and host not in ("jobs.du.ac.bd", "bdgovtjob.net")
            and not re.search(
                r"job|circular|vacanc|বিজ্ঞপ্তি|career|recruitment", desc, re.IGNORECASE
            )
        ):
            continue
        if permitted(url):
            if url not in links:
                links.append(url)
        else:
            unsupported = True
    links.sort(key=lambda x: not x.lower().endswith(".pdf"))
    return {"links": links, "text": excerpt(scope, host), "unsupported": unsupported}


def html_result(job, listing):
    if listing.get("status") == "review":
        return {"status": "review", "url": job.url}
    result = {"status": "review" if listing.get("unsupported") else "no_attachment"}
    if listing.get("unsupported"):
        result.update(url=job.url, unsupported=True)
    if listing["text"]:
        result.update(
            status="evidence", method="HTML", quote=listing["text"], url=job.url
        )
    return result
