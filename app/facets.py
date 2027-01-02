"""Deterministic bilingual (Bangla/English) job facet tagger — zero LLM, never guesses."""

import re
import unicodedata

from sqlalchemy import or_, select
from sqlalchemy.orm import lazyload, load_only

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

# Seniority patterns (checked on title + explicit experience rules)
_FRESHER_TITLE_RE = re.compile(
    _nfc(
        r"(?:\b(?:management\s+trainee(?:\s+officer)?|mto|probationary\s+officer|"
        r"trainee\s+assistant\s+officer|tao|fresher(?:s)?|entry[- ]?level|junior|jr\.?|"
        r"graduate\s+(?:trainee|engineer|developer|analyst|program))\b|"
        r"ফ্রেশার|জুনিয়র|জুনিয়র|অভিজ্ঞতা\s*ছাড়াই|অভিজ্ঞতা\s*ছাড়াই|সদ্য\s*স্নাতক|"
        r"স্নাতক\s*পাসেই\s*আবেদন|এইচএসসি\s*পাসেই\s*আবেদন)"
    ),
    re.IGNORECASE,
)
_INTERN_ONLY_TITLE_RE = re.compile(
    _nfc(r"(?:\b(?:intern(?:ship)?)\b|ইন্টার্নি|ইন্টার্ন|শিক্ষানবিশ)"),
    re.IGNORECASE,
)
_TRAINEE_TITLE_RE = re.compile(
    _nfc(r"(?:\b(?:trainee|apprentice)\b|অ্যাপ্রেন্টিস)"),
    re.IGNORECASE,
)
_SENIOR_TITLE_RE = re.compile(
    _nfc(
        r"(?:\b(?:senior|sr\.?|lead|principal|head\s+of|manager|director|"
        r"svp|vp|chief|cto|ceo|cfo|professors?|"
        r"staff\s+(?:[a-z]+\s+)?(?:engineer|developer|software|scientist|designer|"
        r"architect|product|sre|devops|analyst|researcher))\b|সিনিয়র|সিনিয়র|প্রিন্সিপাল|অধ্যাপক)"
    ),
    re.IGNORECASE,
)
_NA_SKIP_TITLE_RE = re.compile(
    _nfc(
        r"(?:\b(?:advocate|advisor|consultant|company\s+secretary|counsel|"
        r"specialist|physician|surgeon|dermatologist|cardiologist|gynecologist|"
        r"dean|registrar|chancellor|chairman)\b|আইনজীবী|পরামর্শক|বিশেষজ্ঞ)"
    ),
    re.IGNORECASE,
)
_MID_TITLE_RE = re.compile(
    _nfc(r"(?:\b(?:mid[- ]?level|intermediate)\b|মিড[- ]?লেভেল)"),
    re.IGNORECASE,
)

_INTERN_BODY_RE = re.compile(
    _nfc(
        r"(?:\b(?:paid\s+internship|internship\s+(?:opportunity|program|position|role|vacancy)|"
        r"intern\s+position|summer\s+intern|job\s*type\s*:\s*intern)\b|ইন্টার্নি|শিক্ষানবিশ)"
    ),
    re.IGNORECASE,
)
_FRESHER_BODY_RE = re.compile(
    _nfc(
        r"(?:\b(?:fresher(?:s)?(?:\s+are)?(?:\s+(?:also\s+|highly\s+)?(?:encouraged|welcome))?|"
        r"entry[- ]?level|no\s+(?:prior\s+)?experience\s+(?:is\s+)?(?:required|needed)|"
        r"experience\s+(?:is\s+)?not\s+(?:required|mandatory)|"
        r"at\s+most\s+1\s*years?|0\s*(?:[-–—]|to)\s*[1-3]\s*years?|"
        r"management\s+trainee|probationary\s+officer)\b|"
        r"ফ্রেশার|অভিজ্ঞতা\s*ছাড়াই|অভিজ্ঞতা\s*ছাড়াই|অভিজ্ঞতা\s*নিষ্প্রয়োজন|অভিজ্ঞতা\s*লাগবে\s*না|"
        r"সদ্য\s*স্নাতক|স্নাতক\s*পাসেই\s*আবেদন|এইচএসসি\s*পাসেই\s*আবেদন)"
    ),
    re.IGNORECASE,
)
_NA_EXP_RE = re.compile(r"(?:^|·\s*)NA(?:\s*·|$)")
_EXP_RANGE_RE = re.compile(
    r"(?<!\d)([0-9]{1,2})\s*(?:[-–—]|to|থেকে)\s*([0-9]{1,2})\s*(?:years?|yrs?|বছর)\b",
    re.IGNORECASE,
)
_EXP_MIN_RE = re.compile(
    r"(?:\b(?:at\s+least|min(?:imum)?)|কমপক্ষে|ন্যূনতম)\s*([0-9]{1,2})\+?\s*(?:years?|yrs?|বছর)\b|"
    r"(?<!\d)([1-9]|1[0-5])\+\s*(?:years?|yrs?)\b",
    re.IGNORECASE,
)
_EXP_NON_WORK_BEFORE_RE = re.compile(
    r"(?:\b(?:age|aged|old|bachelor|honours|honors|degree|diploma|course|ssc|hsc|"
    r"graduation|valid|contract|bond|probation)\b|বয়স|বয়স)",
    re.IGNORECASE,
)
_EXP_NON_WORK_AFTER_RE = re.compile(
    r"^\s*(?:old|of\s+age|bachelor|honours|honors|degree|diploma|graduation|"
    r"program|course|contract|probation|বয়স|বয়স)\b",
    re.IGNORECASE,
)
_SENIOR_BODY_RE = re.compile(
    _nfc(
        r"(?:\b(?:senior[- ]?level|(?:[5-9]|1[0-5])\+?\s*years?\s+(?:of\s+)?experience)\b|"
        r"সিনিয়র\s*লেভেল|সিনিয়র\s*লেভেল)"
    ),
    re.IGNORECASE,
)
_MID_BODY_RE = re.compile(
    _nfc(
        r"(?:\b(?:mid[- ]?level|[2-4]\s*(?:[-–—]|to)\s*[4-6]\s*years?\s+(?:of\s+)?experience|"
        r"[2-4]\+?\s*years?\s+(?:of\s+)?experience)\b|মিড[- ]?লেভেল)"
    ),
    re.IGNORECASE,
)

# Salary extraction patterns (prefix-currency and suffix-currency)
_NUM = r"[0-9০-৯]{1,3}(?:,[0-9০-৯]{2,3})+(?:\.[0-9০-৯]+)?|[0-9০-৯]+(?:\.[0-9০-৯]+)?"
_MULT = r"(?:\s*(?:k|K|lakh|lac|লাখ))?"
_AMT = rf"(?:{_NUM}){_MULT}"
_UNIT = r"(?:\s*\(?\s*(?:/\s*(?:mo(?:nth)?|yr|year|annum)|per\s+(?:month|year|annum)|monthly|মাসিক)\s*\)?)?"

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


def _experience_years(body: str) -> tuple[int | None, int | None]:
    """Return (min_years, max_years) from explicit work-experience clauses, ignoring age/degree."""
    if not body:
        return None, None
    norm = body.translate(_BN_DIGITS)
    best_lo: int | None = None
    best_hi: int | None = None

    for m in _EXP_RANGE_RE.finditer(norm):
        lo, hi = int(m.group(1)), int(m.group(2))
        if lo > hi or lo > 18 or hi > 22:
            continue
        before = re.split(r"[·\n.।]", norm[max(0, m.start() - 28) : m.start()])[-1]
        after = re.split(r"[·\n.।]", norm[m.end() : m.end() + 24])[0]
        if _EXP_NON_WORK_BEFORE_RE.search(before) or _EXP_NON_WORK_AFTER_RE.search(after):
            continue
        if best_lo is None or lo < best_lo:
            best_lo, best_hi = lo, hi

    for m in _EXP_MIN_RE.finditer(norm):
        raw_num = m.group(1) or m.group(2)
        if not raw_num:
            continue
        lo = int(raw_num)
        if lo > 18:
            continue
        before = re.split(r"[·\n.।]", norm[max(0, m.start() - 28) : m.start()])[-1]
        after = re.split(r"[·\n.।]", norm[m.end() : m.end() + 24])[0]
        if _EXP_NON_WORK_BEFORE_RE.search(before) or _EXP_NON_WORK_AFTER_RE.search(after):
            continue
        if best_lo is None or lo < best_lo:
            best_lo, best_hi = lo, None

    return best_lo, best_hi


def _extract_seniority(title: str, body: str, info: str = "") -> str:
    min_exp, max_exp = _experience_years(body)

    if title:
        if _INTERN_ONLY_TITLE_RE.search(title) and (min_exp is None or min_exp <= 1):
            return "intern"
        if _SENIOR_TITLE_RE.search(title):
            return "senior"

    # Explicit required experience overrides noisy "Junior/Trainee/Fresher" titles.
    if min_exp is not None:
        if min_exp >= 5:
            return "senior"
        if min_exp >= 2:
            return "mid"
        if min_exp == 1:
            if max_exp is not None and max_exp >= 3:
                return "mid"
            return ""

    if title:
        if _FRESHER_TITLE_RE.search(title):
            return "fresher"
        if _TRAINEE_TITLE_RE.search(title):
            return "intern"
        if _MID_TITLE_RE.search(title):
            return "mid"

    if body:
        if _INTERN_BODY_RE.search(body):
            return "intern"
        if min_exp == 0 or _FRESHER_BODY_RE.search(body):
            return "fresher"
        # BDJobs API uses "NA" in experience when no prior experience is required.
        if info and _NA_EXP_RE.search(info) and not _NA_SKIP_TITLE_RE.search(title):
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
        "seniority": _extract_seniority(t, secondary, info=inf),
        "salary_text": _extract_salary(combined),
    }


def backfill_facets(batch_size: int = 250, recompute: bool = False) -> int:
    """Deterministically populate (or recompute) facets on open jobs."""
    updated = 0
    cur_today = today()
    last_id = ""
    chunk = max(1, min(500, int(batch_size or 250)))

    while True:
        with Session.begin() as db:
            conds = [Job.deadline >= cur_today, Job.id > last_id]
            if not recompute:
                conds.extend(
                    [
                        or_(Job.work_mode == "", Job.work_mode.is_(None)),
                        or_(Job.seniority == "", Job.seniority.is_(None)),
                        or_(Job.salary_text == "", Job.salary_text.is_(None)),
                    ]
                )
            rows = list(
                db.scalars(
                    select(Job)
                    .where(*conds)
                    .options(
                        lazyload(Job.analysis),
                        load_only(
                            Job.id,
                            Job.title,
                            Job.info,
                            Job.location,
                            Job.raw_excerpt,
                            Job.work_mode,
                            Job.seniority,
                            Job.salary_text,
                        ),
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
                if extracted["work_mode"] and job.work_mode != extracted["work_mode"]:
                    job.work_mode = extracted["work_mode"]
                    changed = True
                if recompute:
                    if (job.seniority or "") != extracted["seniority"]:
                        job.seniority = extracted["seniority"]
                        changed = True
                elif extracted["seniority"]:
                    job.seniority = extracted["seniority"]
                    changed = True
                if extracted["salary_text"] and job.salary_text != extracted["salary_text"]:
                    job.salary_text = extracted["salary_text"]
                    changed = True
                if changed:
                    updated += 1
        if len(rows) < chunk:
            break
    return updated
