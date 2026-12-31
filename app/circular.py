"""One bounded LangGraph per public circular. Cached text survives model outages."""

import hashlib
import json
import os
import re
import subprocess
import sys
import threading
from pathlib import Path
from typing import TypedDict
from urllib.parse import urlsplit

import httpx
from langgraph.graph import END, START, StateGraph

from . import gateway
from .attachments import BITAC, QUAL, permitted
from .db import ROOT
from .sources import normalize

MAX_BYTES = 12 * 1024 * 1024


def download(client, url):
    if not permitted(url):
        raise ValueError("Unapproved PDF origin")
    data = bytearray()
    with client.stream("GET", url, follow_redirects=False) as resp:
        resp.raise_for_status()
        if int(resp.headers.get("content-length", "0")) > MAX_BYTES:
            raise ValueError("PDF too large")
        for chunk in resp.iter_bytes(65536):
            data.extend(chunk)
            if len(data) > MAX_BYTES:
                raise ValueError("PDF too large")
    if not data.startswith((b"%PDF-", b"\x89PNG\r\n\x1a\n", b"\xff\xd8\xff")) and not (
        data[:4] == b"RIFF" and data[8:12] == b"WEBP"
    ):
        raise ValueError("Expected PDF or image")
    return bytes(data)


def read_pdf(data):
    digest = hashlib.sha256(data).hexdigest()
    filename = ROOT / "data" / "ocr" / ("v1-" + digest + ".json")
    if not filename.exists():
        result = subprocess.run(
            [sys.executable, str(Path(__file__).with_name("pdf_reader.py"))],
            input=data,
            capture_output=True,
            check=True,
            timeout=250,
        )
        filename.parent.mkdir(exist_ok=True)
        part = filename.with_name(
            f"{filename.name}.{os.getpid()}.{threading.get_ident()}.part"
        )
        part.write_bytes(result.stdout)
        part.replace(filename)
    return json.loads(filename.read_bytes())


class State(TypedDict, total=False):
    url: str
    title: str
    grade: int | None
    document: dict
    candidates: dict
    allow_ai: bool
    evidence: dict
    gateway_status: str
    source: str
    ai_fact: str
    result: dict


ROLES = r"(?:(?:assistant |associate )?professor|lecturer|director)"
HEADINGS = re.compile(
    r"\bqualifications? for (?:the (?:post of )?)?(" + ROLES + r")s?\b", re.IGNORECASE
)


def university_section(text, title):
    target = normalize(title.split(",")[0])
    headers = list(HEADINGS.finditer(text))
    if headers:
        matches = [i for i, h in enumerate(headers) if normalize(h[1]) == target]
        if len(matches) != 1:
            return ""
        i = matches[0]
        end = headers[i + 1].start() if i + 1 < len(headers) else len(text)
        return text[headers[i].start() : end]
    listing = re.sub(
        r"(?:office of|reach|addressed to) the director\b",
        "",
        text,
        flags=re.IGNORECASE,
    )
    positions = {
        normalize(m[1])
        for m in re.finditer(r"\b(" + ROLES + r")s?\b", listing, re.IGNORECASE)
    }
    if target == "director" and "পরিচালক" in text and not positions:
        return text
    if positions != {target}:
        return ""
    return (
        text[text.rfind("UNIVERSITY OF DHAKA:") :]
        if "UNIVERSITY OF DHAKA:" in text
        else text
    )


def comparable(text):
    return re.sub(r"[^a-z0-9\u0980-\u09ff]", "", normalize(text))


def gov_row(text, title):
    rows = re.split(r"(?m)^\s*[\(\|।'’ ]*\d{1,2}[।.)\s|]+\s*", text)
    target = comparable(title)
    hits = [
        row
        for row in rows
        if target and comparable(row[: len(title) + 18]).startswith(target)
    ]
    if len(hits) != 1:
        return ""
    row = hits[0][:580]
    if (
        not re.search("স্বীকৃত|ডিগ্রি|স্নাতক|পাস|সমমান|অভিজ্ঞতা|যোগ্যতা", row)
        or len(re.findall(r"গ্রেড\s*[-–]?\s*\d+", row)) > 1
    ):
        return ""
    return row


def focus(state):
    pages = state["document"]["pages"]
    candidates = {}
    host = urlsplit(state["url"]).hostname
    source = state.get("source")
    title = state["title"]
    cover = pages[0]["text"] if pages else ""
    table = source == "BD Govt Job" or (
        source == "BDJobs Live" and re.search("[\u0980-\u09ff]", title)
    )
    single = not table and source in {
        "ActionAid Bangladesh",
        "Eastern University",
        "UNICEF Bangladesh",
        "icddr,b",
        "The Business Standard",
        "BDJobs Live",
        "Presidency University",
    }
    if single and (
        len(comparable(title)) < 4 or comparable(title) not in comparable(cover)
    ):
        return {"candidates": {}}
    for i, p in enumerate(pages, 1):
        text = p["text"]
        if state["url"].startswith(BITAC):
            # The reviewed Teletalk position is serial 02. Never borrow an adjacent row.
            m = re.search(r"(?m)^\s*\([০0][২2]\)[^\n]*প্রোগ্রামার", text)
            if not m:
                continue
            text = re.split(r"\n\s*\([\d০-৯]{2}\)", text[m.start() :], maxsplit=1)[0][
                :1100
            ]
        elif host == "jobs.du.ac.bd":
            text = university_section(" ".join(text.split()), state["title"])
        elif table:
            text = gov_row(text, title)
        elif single:
            text = " ".join(text.split())
            if (
                len(re.findall(r"(?i)\b(?:position|job title|name of post)\s*:", text))
                > 1
            ):
                continue
            hit = re.search(
                r"(?i)educational qualification|education and experience|required qualification|minimum qualification|academic qualification|qualifications?\s*[:&]|education\s*[:•]|শিক্ষাগত যোগ্যতা",
                text,
            )
            if not hit:
                continue
            text = text[hit.start() : hit.start() + 1500]
        else:
            continue
        if not text:
            continue
        candidates[str(i)] = " ".join(text.split())[:4700]
        if len(candidates) == 3:
            break
    return {"candidates": candidates}


def excerpt(state, text):
    if (
        state["url"].startswith(BITAC)
        or state.get("source") == "BD Govt Job"
        or (
            state.get("source") == "BDJobs Live"
            and re.search("[\u0980-\u09ff]", state["title"])
        )
    ):
        return text[:850]
    hit = re.search(
        r"(?i)following area|eligibility criteria|educational qualification|applicants must|candidates must|qualification|যোগ্যতা|প্রার্থীদের|প্রার্থীকে|স্নাতক",
        text,
    ) or QUAL.search(text)
    return text[hit.start() : hit.start() + 810] if hit else ""


def verified_fact(raw, quote):
    # Recover original source punctuation and reject paraphrases, numbers alone and pay scales.
    if not isinstance(raw, str) or not 5 <= len(raw) <= 260:
        return ""
    if not re.search(
        r"(?i)\b(?:degree|cgpa|bachelor|master|mba|bba|bsc|msc|ph\.?d|graduate|diploma)\b|স্নাতক|ডিগ্রি|ডিপ্লোমা|সমমান|এইচএসসি",
        raw,
    ):
        return ""
    start = quote.replace("’", "'").find(raw.replace("’", "'"))
    return quote[start : start + len(raw)] if start >= 0 else ""


def ask(state):
    try:
        if gateway.provider() == "local":
            for text in state["candidates"].values():
                quote = excerpt(state, text)
                if quote:
                    raw = gateway.local_ai.extract_fact(quote)
                    fact = verified_fact(raw, quote)
                    return {
                        "gateway_status": "verified" if fact else "abstained",
                        "ai_fact": fact,
                    }
            return {"gateway_status": "abstained"}
        response = gateway.extract(state["title"], state["candidates"])
        if response:
            return {"evidence": response.model_dump(), "gateway_status": "received"}
        return {"gateway_status": "abstained"}
    except gateway.ContentBlocked:
        return {"gateway_status": "content-blocked"}
    except (
        httpx.HTTPError,
        ValueError,
        KeyError,
        TypeError,
        IndexError,
        OSError,
        RuntimeError,
        AttributeError,
    ):
        return {"gateway_status": "unavailable"}


def grade_in(text):
    match = re.search(r"(?:grade|গ্রেড)\s*[-–:]?\s*(\d{1,2})(?!\d)", normalize(text))
    return int(match[1]) if match and 1 <= int(match[1]) <= 20 else None


def validate(state):
    proposed = state.get("evidence", {})
    candidates = state["candidates"]
    outcome = {
        "url": state["url"],
        "status": "review",
        "gateway": state.get("gateway_status", "off"),
        "methods": sorted({p["method"] for p in state["document"]["pages"]}),
        "truncated": state["document"]["truncated"],
    }
    page_no = proposed.get("page", 0)
    text = candidates.get(str(page_no), "")
    if proposed:
        role = normalize(proposed["role"])
        target = normalize(state["title"].split(",")[0])
        related = (
            target == role
            or (target == "assistant programmer" and "প্রোগ্রামার" in role)
            or (target == "director" and role == "পরিচালক")
        )
        if (
            related
            and len(proposed["qualification"].strip()) >= 6
            and all(proposed[k] in text for k in ("role", "qualification", "grade"))
        ):
            outcome.update(gateway="verified", quote=proposed["qualification"])
        else:
            outcome["gateway"] = "rejected"
    if not outcome.get("quote") and candidates:
        for key, text in candidates.items():
            page_no = int(key)
            quote = excerpt(state, text)
            if not quote:
                continue
            outcome["quote"] = quote
            break
    if outcome.get("quote"):
        page_data = state["document"]["pages"][page_no - 1]
        grade = grade_in(text)
        conflict = bool(grade and state.get("grade") and grade != state["grade"])
        outcome.update(
            page=page_no,
            method=page_data["method"],
            confidence=page_data.get("confidence"),
            grade=grade,
            conflict=conflict,
        )
        if not conflict and page_data.get("confidence", 100) >= 65:
            outcome["status"] = "evidence"
            if state.get("ai_fact") and state["ai_fact"] in outcome["quote"]:
                outcome["ai_fact"] = state["ai_fact"]
            if state.get("source") == "Eastern University" and " / " in state["title"]:
                outcome["multiple_roles"] = True
    return {"result": outcome}


def build():
    graph = StateGraph(State)
    graph.add_node("read", lambda s: {"document": read_pdf(s["document"]["data"])})
    graph.add_node("isolate_position", focus)
    graph.add_node("gateway", ask)
    graph.add_node("check_quotes", validate)
    graph.add_edge(START, "read")
    graph.add_edge("read", "isolate_position")
    graph.add_conditional_edges(
        "isolate_position",
        lambda s: (
            "gateway" if s.get("allow_ai") and s["candidates"] else "check_quotes"
        ),
    )
    graph.add_edge("gateway", "check_quotes")
    graph.add_edge("check_quotes", END)
    return graph.compile()


pipeline = build()


def analyze(url, data, job, allow_ai=False):
    return pipeline.invoke(
        {
            "url": url,
            "document": {"data": data},
            "title": job.title,
            "source": getattr(job, "source", ""),
            "grade": job.grade,
            "allow_ai": allow_ai,
        }
    )["result"]
