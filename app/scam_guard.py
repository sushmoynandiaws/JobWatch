"""Bangladesh job scam/spam classifier and source trust tier assignment."""

import re
from urllib.parse import urlsplit

from .sources import normalize

_OFFICIAL_SUFFIXES = (
    ".gov.bd",
    ".teletalk.com.bd",
    ".bb.org.bd",
    ".ac.bd",
    ".edu.bd",
    ".unicef.org",
    ".icddrb.org",
    ".actionaidbd.org",
    ".reliefweb.int",
    ".greenhouse.io",
    ".lever.co",
    ".ashbyhq.com",
    ".workable.com",
)

_OFFICIAL_EXACT = {
    "teletalk.com.bd",
    "bb.org.bd",
    "unicef.org",
    "icddrb.org",
    "actionaidbd.org",
    "reliefweb.int",
    "boards-api.greenhouse.io",
    "greenhouse.io",
    "lever.co",
    "ashbyhq.com",
    "workable.com",
}

_SOCIAL_HOSTS = {
    "facebook.com",
    "www.facebook.com",
    "m.facebook.com",
    "mbasic.facebook.com",
    "fb.com",
    "www.fb.com",
    "linkedin.com",
    "www.linkedin.com",
    "t.me",
    "telegram.me",
}

_SHORTLINK_HOSTS = (
    "bit.ly",
    "tinyurl.com",
    "cutt.ly",
    "t.ly",
    "rb.gy",
    "shorturl.at",
)

_GENERIC_ORGS = {
    "",
    "captured post",
    "see listing",
    "unknown",
    "public social post",
    "n/a",
    "na",
    "none",
    "hiring",
    "job circular",
    "telegram channel",
}

# Legitimate Bangladesh government / Teletalk official application fee phrasing
_OFFICIAL_FEE_EXEMPT_RE = re.compile(
    r"(?:teletalk\.com\.bd|teletalk\s+prepaid|টেলিটক\s*প্রিপেইড|টেলিটক\s*সিম|ট্রেজারি\s*চালান|ব্যাংক\s*ড্রাফট|পে[-\s]?অর্ডার|bb\.org\.bd|\.gov\.bd)",
    re.IGNORECASE,
)

# Mobile-money fee / personal send-money demands — NEVER exempt, even if .gov.bd/teletalk appears in text
_MOBILE_MONEY_SCAM_RE = re.compile(
    r"(?:"
    r"(?:pay|send|deposit|transfer)\s+(?:money|fee|tk|taka|bdt|\d[\d,]*\s*(?:tk|taka|bdt)?)?\s*(?:via|to|by|on)?\s*(?:bkash|nagad|rocket)"
    r"|(?:bkash|nagad|rocket)\s*(?:personal|agent|number|fee|payment|send\s+money)"
    r"|(?:registration|joining|training|processing|interview|verification|application|id\s*card)\s+fee\s*(?:of\s*)?(?:\d[\d,]*\s*(?:tk|taka|bdt)?\s*)?(?:via|through|by|on)\s*(?:bkash|nagad|rocket)"
    r"|বিকাশে?\s*(?:টাকা|ফি|সেন্ড\s*মানি|পাঠান|পাঠাতে|পেমেন্ট)"
    r"|নগদে?\s*(?:টাকা|ফি|সেন্ড\s*মানি|পাঠান|পাঠাতে|পেমেন্ট)"
    r"|রকেটে?\s*(?:টাকা|ফি|পাঠান)"
    r")",
    re.IGNORECASE,
)

# Generic upfront fee / deposit demands (checked with negation & official govt application-fee exemption)
_GENERIC_FEE_SCAM_RE = re.compile(
    r"(?:"
    r"(?:registration|joining|training|processing|interview|verification|application|id\s*card)\s+fee"
    r"|security\s+deposit"
    r"|ভর্তি\s*ফি"
    r"|রেজিস্ট্রেশন\s*ফি"
    r"|আবেদন\s*ফি"
    r"|জামানত\s*(?:দিতে|লাগবে|বাধ্যতামূলক|টাকা)"
    r")",
    re.IGNORECASE,
)

_FEE_NEGATION_PREFIX_RE = re.compile(
    r"(?:\b(?:no|without|zero|free\s+of|never|not|don'?t\s+pay|do\s+not\s+pay)\b|"
    r"(?:কোনো|কোন).{0,18}(?:নেই|নাই|লাগবে\s*না|প্রয়োজন\s*নেই|প্রয়োজন\s*নেই)|বিনামূল্যে|সম্পূর্ণ\s*ফ্রি)",
    re.IGNORECASE,
)

_FEE_NEGATION_SUFFIX_RE = re.compile(
    r"(?:\b(?:is\s+not\s+required|not\s+required|not\s+needed|waived|free|0\s*(?:tk|taka|bdt)?)\b|"
    r"(?:নেই|নাই|লাগবে\s*না|প্রয়োজন\s*নেই|প্রয়োজন\s*নেই))",
    re.IGNORECASE,
)

# Hard-block unrealistic income / typing / crypto / betting spam patterns
_INCOME_SPAM_RE = re.compile(
    r"(?:"
    r"ঘরে\s*বসে\s*(?:দৈনিক|দিনে|প্রতিদিন|মাসে)\s*[০-৯0-9,]{3,}\s*(?:টাকা|tk|bdt)?"
    r"|ঘরে\s*বসে\s*(?:মোবাইল\s*দিয়ে|মোবাইলে|সহজে)\s*(?:আয়|ইনকাম)"
    r"|earn\s*(?:\$|tk|taka|bdt)?\s*\d[\d,]{2,}\s*(?:daily|per\s*day|every\s*day|weekly)"
    r"|part[\s-]*time\s+(?:typing|data\s*entry|online)\s+job.{0,40}whatsapp"
    r"|typing\s+job.{0,40}(?:whatsapp|wa\.me|telegram)"
    r"|(?:telegram|whatsapp)\s*(?:crypto|betting|casino|forex\s*signal)"
    r"|(?:1xbet|melbet|betting\s+agent|casino\s+agent|mlm\s+income)"
    r")",
    re.IGNORECASE,
)

_WHATSAPP_RE = re.compile(
    r"(?:whatsapp|wa\.me|হোয়াটসঅ্যাপ|হোয়াটসঅ্যাপ)", re.IGNORECASE
)

_SHORTLINK_RE = re.compile(
    r"https?://(?:www\.)?(?:" + "|".join(re.escape(h) for h in _SHORTLINK_HOSTS) + r")/",
    re.IGNORECASE,
)


def _host_of(url: str) -> str:
    if not url:
        return ""
    return (urlsplit(url.strip()).hostname or "").lower().rstrip(".")


def trust_tier_for(url: str, source: str = "", origin_kind: str = "") -> str:
    """Classify provenance into 'official' | 'portal' | 'social'."""
    host = _host_of(url)
    if host and (
        host in _OFFICIAL_EXACT
        or any(host.endswith(suffix) for suffix in _OFFICIAL_SUFFIXES)
    ):
        return "official"

    if source == "Employer Verified":
        return "portal"

    if (
        host in _SOCIAL_HOSTS
        or host.endswith((".facebook.com", ".linkedin.com", ".t.me"))
        or origin_kind in ("social_capture", "employer_post")
        or source in ("Captured Post", "Telegram Channel")
    ):
        return "social"

    return "portal"


def evaluate(
    title: str,
    org: str,
    info: str = "",
    text: str = "",
    url: str = "",
    *,
    source: str = "",
    origin_kind: str = "",
) -> dict:
    """Score a job candidate for Bangladesh recruitment scams and assign trust tier."""
    tier = trust_tier_for(url, source=source, origin_kind=origin_kind)
    combined = " ".join(part for part in (title, org, info, text) if part).strip()
    norm = normalize(combined)
    host = _host_of(url)

    flags: list[str] = []
    score = 0

    is_official_govt = (
        tier == "official"
        and (
            host.endswith((".gov.bd", ".teletalk.com.bd", ".bb.org.bd"))
            or host in ("teletalk.com.bd", "bb.org.bd")
        )
    )
    has_official_fee_cue = is_official_govt or bool(_OFFICIAL_FEE_EXEMPT_RE.search(combined))

    mobile_money_hit = bool(_MOBILE_MONEY_SCAM_RE.search(combined))
    generic_fee_hit = False
    if not mobile_money_hit:
        for m in _GENERIC_FEE_SCAM_RE.finditer(combined):
            prefix = combined[max(0, m.start() - 40) : m.start()]
            suffix = combined[m.end() : m.end() + 28]
            if _FEE_NEGATION_PREFIX_RE.search(prefix) or _FEE_NEGATION_SUFFIX_RE.search(
                suffix
            ):
                continue
            matched_low = m.group(0).lower()
            is_app_fee = "application fee" in matched_low or "আবেদন ফি" in matched_low
            if is_app_fee and has_official_fee_cue:
                continue
            generic_fee_hit = True
            break

    if mobile_money_hit or generic_fee_hit:
        flags.append("payment_fee_demand")
        score += 80

    if _INCOME_SPAM_RE.search(combined) or _INCOME_SPAM_RE.search(norm):
        flags.append("unrealistic_income_spam")
        score += 80

    has_shortlink = bool(
        (host and host in _SHORTLINK_HOSTS) or _SHORTLINK_RE.search(combined)
    )
    if has_shortlink and _WHATSAPP_RE.search(combined):
        flags.append("shady_shortlink")
        score += 35

    norm_org = normalize(org or "")
    has_non_social_url = bool(
        url
        and url.strip().startswith("https://")
        and host not in _SOCIAL_HOSTS
        and not host.endswith((".facebook.com", ".linkedin.com", ".t.me"))
    )
    if norm_org in _GENERIC_ORGS and tier != "official" and not has_non_social_url:
        flags.append("missing_employer")
        score += 25

    score = min(100, score)
    blocked = (
        "payment_fee_demand" in flags
        or "unrealistic_income_spam" in flags
        or score >= 75
    )
    return {
        "blocked": blocked,
        "score": score,
        "flags": flags,
        "trust_tier": tier,
    }
