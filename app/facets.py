"""Deterministic bilingual (Bangla/English) job facet tagger — zero LLM, never guesses."""

import re
import unicodedata

from sqlalchemy import or_, select

from .db import Job, Session
from .sources import today

_BN_DIGITS = str.maketrans("০১২৩৪৫৬৭৮৯", "0123456789")


def _nfc(text: str) -> str:
    return unicodedata.normalize("NFC", text or "")


_HYBRID_RE = re.compile(
    _nfc(r"(?:\bhybrid\b|হাইব্রিড)"),
    re.IGNORECASE,
)
_REMOTE_RE = re.compile(
    _nfc(
        r"(?:(?<!non-)(?<!not )\b(?:fully\s+remote|remote|work\s+from\s+home|working\s+from\s+home|"
        r"wfh|telecommut(?:e|ing)|anywhere\s+in\s+the\s+world)\b|"
        r"রিমোট|বাসা\s*থেকে(?:\s*কাজ)?|ঘরে\s*বসে)"
    ),
    re.IGNORECASE,
)
_ONSITE_RE = re.compile(
    _nfc(
        r"(?:\b(?:on-?site|in-?office|work\s+from\s+office|wfo)\b|"
        r"ঢাকায়\s*অফিস|অফিসে\s*এসে|সশরীরে)"
    ),
    re.IGNORECASE,
)

# Seniority patterns (checked on title first, then body for explicit cues)
_FRESHER_TITLE_RE = re.compile(
    _nfc(
        r"(?:\b(?:management\s+trainee(?:\s+officer)?|mto|probationary\s+officer|"
        r"fresher(?:s)?|entry[- ]?level|junior|jr\.?|graduate\s+(?:trainee|engineer|developer|analyst|program))\b|"
        r"ফ্রেশার|অভিজ্ঞতা\s*ছাড়াই|সদ্য\s*স্নাতক)"
    ),
    re.IGNORECASE,
)
_INTERN_TITLE_RE = re.compile(
    _nfc(r"(?:\b(?:intern(?:ship)?|trainee)\b|ইন্টার্নি|শিক্ষানবিশ)"),
    re.IGNORECASE,
)
_SENIOR_TITLE_RE = re.compile(
    _nfc(
        r"(?:\b(?:senior|sr\.?|lead|principal|staff|head\s+of|manager|director|"
        r"svp|vp|chief|cto|ceo|cfo)\b|সিনিয়র|প্রিন্সিপাল)"
    ),
    re.IGNORECASE,
)
_MID_TITLE_RE = re.compile(
    _nfc(r"(?:\b(?:mid[- ]?level|intermediate)\b|মিড[- ]?লেভেল)"),
    re.IGNORECASE,
)

_INTERN_BODY_RE = re.compile(
    _nfc(r"(?:\b(?:internship|intern\s+position|summer\s+intern)\b|ইন্টার্নি|শিক্ষানবিশ)"),
    re.IGNORECASE,
)
_FRESHER_BODY_RE = re.compile(
    _nfc(
        r"(?:\b(?:fresher(?:s)?(?:\s+are)?(?:\s+encouraged)?|entry[- ]?level|"
        r"no\s+experience\s+(?:required|needed)|0\s*[-–]\s*1\s*years?|"
        r"management\s+trainee|probationary\s+officer)\b|"
        r"ফ্রেশার|অভিজ্ঞতা\s*ছাড়াই|সদ্য\s*স্নাতক)"
    ),
    re.IGNORECASE,
)
_SENIOR_BODY_RE = re.compile(
    _nfc(
        r"(?:\b(?:senior[- ]?level|(?:[5-9]|1[0-5])\+?\s*years?\s+(?:of\s+)?experience)\b|"
        r"সিনিয়র\s*লেভেল)"
    ),
    re.IGNORECASE,
)
_MID_BODY_RE = re.compile(
    _nfc(
        r"(?:\b(?:mid[- ]?level|[2-4]\s*[-–]\s*[4-6]\s*years?\s+(?:of\s+)?experience|"
        r"[2-4]\+?\s*years?\s+(?:of\s+)?experience)\b|মিড[- ]?লেভেল)"
    ),
    re.IGNORECASE,
)

# Salary extraction patterns (prefix-currency and suffix-currency)
_NUM = r"[0-9০-৯]{1,3}(?:,[0-9০-৯]{2,3})*(?:\.[0-9০-৯]+)?|[0-9০-৯]+(?:\.[0-9০-৯]+)?"
_MULT = r"(?:\s*(?:k|K|lakh|lac|লাখ))?"
_AMT = rf"(?:{_NUM}){_MULT}"
_UNIT = r"(?:\s*(?:/\s*(?:mo(?:nth)?|yr|year|annum)|per\s+(?:month|year|annum)|monthly|মাসিক))?"

_PREFIX_CUR = r"(?:\b(?:BDT\b|Tk\.?(?=[\s0-9০-৯])|Taka\b|USD\b|EUR\b|GBP\b)|US\$|৳|\$|€|£)"
_SALARY_PREFIX_RE = re.compile(
    rf"(?P<cur>{_PREFIX_CUR})\s*(?P<lo>{_AMT})"
    rf"(?:\s*(?:[-–—~]|to|থেকে)\s*(?:{_PREFIX_CUR}\s*)?(?P<hi>{_AMT}))?"
    rf"(?P<unit>{_UNIT})",
    re.IGNORECASE,
)
_SUFFIX_CUR = r"(?:\b(?:BDT\b|Tk\.?(?![A-Za-z])|Taka\b|USD\b)|(?<![\u0980-\u09ff])টাকা(?![\u0980-\u09ff]))"
_SALARY_SUFFIX_RE = re.compile(
    rf"(?P<lo>{_AMT})"
    rf"(?:\s*(?:[-–—~]|to|থেকে)\s*(?P<hi>{_AMT}))?"
    rf"\s*(?P<cur>{_SUFFIX_CUR})(?P<unit>{_UNIT})",
    re.IGNORECASE,
)
_FEE_CTX_RE = re.compile(
    _nfc(
        r"(?:\b(?:application\s+fee|exam\s+fee|processing\s+fee|fee|charge|deposit)\b|"
        r"আবেদন\s*ফি|পরীক্ষার\s*ফি|(?<![\u0980-\u09ff])ফি(?![\u0980-\u09ff])|"
        r"(?<![\u0980-\u09ff])চার্জ(?![\u0980-\u09ff]))"
    ),
    re.IGNORECASE,
)
_SALARY_CTX_RE = re.compile(
    _nfc(r"(?:\b(?:salary|pay|remuneration|compensation|stipend|package)\b|বেতন|ভাতা|সম্মানী)"),
    re.IGNORECASE,
)


def _parse_amount(raw: str) -> float:
    s = raw.translate(_BN_DIGITS).replace(",", "").strip().lower()
    mult = 1.0
    if s.endswith(("lakh", "lac", "লাখ")):
        mult = 100_000.0
        s = re.sub(r"(?:lakh|lac|লাখ)$", "", s).strip()
    elif s.endswith("k"):
        mult = 1_000.0
        s = s[:-1].strip()
    try:
        return float(s) * mult
    except ValueError:
        return 0.0


def _compact_unit(raw: str) -> str:
    s = " ".join((raw or "").strip().lower().split())
    if not s:
        return ""
    if "mo" in s or "মাসিক" in s:
        return "/mo"
    if "yr" in s or "year" in s or "annum" in s:
        return "/yr"
    return ""


def _extract_work_mode(primary: str, secondary: str) -> str:
    for scope in (primary, secondary):
        if not scope:
            continue
        if _HYBRID_RE.search(scope):
            return "hybrid"
        if _REMOTE_RE.search(scope):
            return "remote"
        if _ONSITE_RE.search(scope):
            return "onsite"
    return ""


def _extract_seniority(title: str, body: str) -> str:
    if title:
        if _FRESHER_TITLE_RE.search(title):
            return "fresher"
        if _INTERN_TITLE_RE.search(title):
            return "intern"
        if _SENIOR_TITLE_RE.search(title):
            return "senior"
        if _MID_TITLE_RE.search(title):
            return "mid"
    if body:
        if _INTERN_BODY_RE.search(body):
            return "intern"
        if _FRESHER_BODY_RE.search(body):
            return "fresher"
        if _SENIOR_BODY_RE.search(body):
            return "senior"
        if _MID_BODY_RE.search(body):
            return "mid"
    return ""


def _extract_salary(text: str) -> str:
    if not text:
        return ""
    for rx, is_prefix in ((_SALARY_PREFIX_RE, True), (_SALARY_SUFFIX_RE, False)):
        for m in rx.finditer(text):
            before = text[max(0, m.start() - 40) : m.start()]
            fee_m = list(_FEE_CTX_RE.finditer(before))
            if fee_m:
                sal_m = list(_SALARY_CTX_RE.finditer(before))
                if not sal_m or sal_m[-1].end() < fee_m[-1].end():
                    continue
            cur = m.group("cur").strip()
            lo = " ".join(m.group("lo").split())
            hi = " ".join((m.group("hi") or "").split())
            val_lo = _parse_amount(lo)
            val_hi = _parse_amount(hi) if hi else val_lo
            top = max(val_lo, val_hi)
            cur_low = cur.lower().rstrip(".")
            if cur_low in ("bdt", "tk", "taka", "৳", "টাকা"):
                if top < 3_000:
                    continue
            else:
                if top < 200:
                    continue

            unit = _compact_unit(m.group("unit") or "")
            if cur_low in ("tk", "taka"):
                cur_fmt = "Tk"
            elif cur_low == "bdt":
                cur_fmt = "BDT"
            elif cur_low == "usd":
                cur_fmt = "USD"
            elif cur_low == "us$":
                cur_fmt = "$"
            elif cur_low == "eur":
                cur_fmt = "EUR"
            elif cur_low == "gbp":
                cur_fmt = "GBP"
            else:
                cur_fmt = cur

            if is_prefix:
                sep = "" if cur_fmt in ("$", "€", "£") else " "
                if hi:
                    hi_part = f"{cur_fmt}{hi}" if cur_fmt in ("$", "€", "£") else hi
                    out = f"{cur_fmt}{sep}{lo}–{hi_part}{unit}"
                else:
                    out = f"{cur_fmt}{sep}{lo}{unit}"
            else:
                band = f"{lo}–{hi}" if hi else lo
                out = f"{band} {cur_fmt}{unit}"
            out = " ".join(out.split())
            if len(out) <= 60:
                return out
            return out[:60].rstrip()
    return ""


def extract_facets(
    title: str,
    info: str = "",
    location: str = "",
    raw_text: str = "",
) -> dict[str, str]:
    """Deterministically extract work_mode, seniority, and salary_text from job fields."""
    t = _nfc(title).strip()
    loc = _nfc(location).strip()
    inf = _nfc(info).strip()
    raw = _nfc(raw_text)[:2000].strip()

    primary = f"{t} {loc}".strip()
    secondary = f"{inf} {raw}".strip()
    combined = f"{primary} {secondary}".strip()

    return {
        "work_mode": _extract_work_mode(primary, secondary),
        "seniority": _extract_seniority(t, secondary),
        "salary_text": _extract_salary(combined),
    }


def backfill_facets(batch_size: int = 250) -> int:
    """Deterministically populate facets on open jobs that have all three fields empty."""
    updated = 0
    cur_today = today()
    last_id = ""
    chunk = max(1, min(500, int(batch_size or 250)))

    while True:
        with Session.begin() as db:
            rows = list(
                db.scalars(
                    select(Job)
                    .where(
                        Job.deadline >= cur_today,
                        Job.id > last_id,
                        or_(Job.work_mode == "", Job.work_mode.is_(None)),
                        or_(Job.seniority == "", Job.seniority.is_(None)),
                        or_(Job.salary_text == "", Job.salary_text.is_(None)),
                    )
                    .order_by(Job.id)
                    .limit(chunk)
                )
            )
            if not rows:
                break
            last_id = rows[-1].id
            for job in rows:
                extracted = extract_facets(
                    job.title or "",
                    info=job.info or "",
                    location=job.location or "",
                    raw_text=job.raw_excerpt or "",
                )
                changed = False
                if extracted["work_mode"]:
                    job.work_mode = extracted["work_mode"]
                    changed = True
                if extracted["seniority"]:
                    job.seniority = extracted["seniority"]
                    changed = True
                if extracted["salary_text"]:
                    job.salary_text = extracted["salary_text"]
                    changed = True
                if changed:
                    updated += 1
        if len(rows) < chunk:
            break
    return updated
