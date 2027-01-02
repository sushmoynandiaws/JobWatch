import calendar
import re
from datetime import date
from functools import lru_cache

from .sources import normalize, today

# Personal interests, not proof of eligibility. Free-text terms work outside this list.
GROUPS = {
    "CSE / IT": (
        "cse|cs|it|ict|software|developer|programmer|data engineer|database|system engineer|"
        "system analyst|network|cyber|devops|web design|computer science|information technology|"
        "computer engineering|cybersecurity|frontend|front end|front-end|backend|back end|back-end|"
        "full stack|full-stack|fullstack|web engineering|platform engineer|systems engineer|"
        "site reliability|sre|oncall engineer|cloud engineer|cloud architect|cloud infrastructure|"
        "cloud & infrastructure|infrastructure engineer|networking|soc analyst|noc engineer|"
        "sqa|qa automation|test automation|qa tester|automation tester|security analyst|"
        "data engineering|noc|erpnext|erp implementation|erp support|sap consultant|"
        "desktop support|laptop & desktop|service desk|it support|systems administrator|"
        "system administrator|information security|penetration tester|technology officer|"
        "secops|devsecops|cloud security|information systems auditor|data architect|"
        "data scientist|data analyst|data science|machine learning|artificial intelligence|"
        "ai engineer|ml engineer|ai/ml|ai developer|business intelligence|information systems|"
        "android engineer|ios engineer|mobile engineer|ui/ux|ux designer|ui designer|"
        "solution architect|solutions architect|technical writer|prompt engineer|ai automation|"
        "generative ai|genai|ui ux|ux/ui|ios developer|flutter|react native|কম্পিউটার বিজ্ঞান|প্রোগ্রামার|"
        "আইটি|আইসিটি|কম্পিউটার সায়েন্স|সফটওয়্যার|ডেভেলপার|ডাটাবেজ|নেটওয়ার্ক"
    ),
    "Finance / Accounting": "account|accounts|accountant|accounting|finance|financial|audit|auditor|banking|cashier|হিসাব|হিসাবরক্ষক|অর্থ|ব্যাংক|ক্যাশিয়ার",
    "Business / Marketing": "sales|marketing|brand|business|bba|mba|crm|commerce|management|বিপণন|বিক্রয়|ব্যবস্থাপনা|entrepreneurship|digital campaign",
    "Education": "lecturer|teacher|professor|instructor|teaching|education|শিক্ষক|শিক্ষিকা|প্রভাষক|অধ্যাপক|শিক্ষা|ইন্সট্রাকটর|admission officer|admissions officer|tutor|trainer|প্রশিক্ষক",
    "Health": "health|healthcare|nurse|nursing|midwife|dental|medical|medicine|doctor|pharma|pharmacist|pharmacy|clinical|biology|mbbs|biochemist|স্বাস্থ্য|চিকিৎসক|চিকিৎসা|ফার্মাসিস্ট|নার্স|ফার্মেসি|medic|মেডিকেল|ডেন্টাল|স্বাস্থ‍্যকর্মী",
    "Engineering": "engineering|engineer|civil|electrical|eee|mechanical|architect|প্রকৌশল|প্রকৌশলী|ইঞ্জিনিয়ার|স্থপতি",
    "Human resources": "hr|admin|administration|human resources|recruitment|মানবসম্পদ|প্রশাসন",
    "Agriculture": "agriculture|agricultural|agronomy|fisheries|veterinary|কৃষি|মৎস্য|প্রাণিসম্পদ|agri|agronomist|horticulture|পোল্ট্রি|মালী",
    "Law": "law|legal|lawyer|advocate|llb|আইন|আইনজীবী",
    "Design / Media": "design|designer|graphic|graphics|media|editor|content|journalist|ডিজাইন|সাংবাদিক|সম্পাদক",
    "Social sciences": "sociology|economics|social|development|ngo|research|সমাজ|অর্থনীতি|গবেষণা|humanitarian|programme officer|youth leadership|সামাজিক",
    "Science": "science|chemistry|physics|mathematics|statistics|math|biology|botany|zoology|microbiology|biochemistry|biotechnology|geology|গণিত|রসায়ন|পদার্থ|পরিসংখ্যান|বিজ্ঞান|ভূতত্ত্ব",
    "Arts / Humanities": "literature|humanities|history|philosophy|archaeology|linguistics|fine arts|sculpture|painting|translator|translation|চারুকলা|সাহিত্য|ইতিহাস|দর্শন|ভাস্কর্য|ভাষাবিজ্ঞান|অনুবাদক|arabic language|interpreter",
    "Environment": "environment|environmental|geography|climate|forestry|ecology|disaster management|পরিবেশ|ভূগোল|জলবায়ু|বনবিদ্যা|দুর্যোগ",
    "Hospitality / Tourism": "hotel|hospitality|tourism|restaurant|travel|chef|cook|waiter|tour|পর্যটন|হোটেল|রাঁধুনি|বাবুর্চি|কুক|বাবুর্চী",
    "Skilled trades": "mechanic|technician|electrician|welder|plumber|carpenter|fitter|টেকনিশিয়ান|ইলেকট্রিশিয়ান|মেকানিক|কারিগর|মেরিন ফিটার|মিস্ত্রি|প্লাম্বার|লিফটম্যান",
    "Transport / Security": "driver|driving|rider|courier|delivery man|security guard|security officer|watchman|গাড়িচালক|গাড়ি চালক|ড্রাইভার|নিরাপত্তা|প্রহরী|সিকিউরিটি গার্ড|সৈনিক|অফিসার ক্যাডেট",
    "Office support": "office assistant|office support|receptionist|personal assistant|data entry|clerk|typist|peon|অফিস সহকারী|অফিস সহায়ক|মুদ্রাক্ষরিক|সাঁটলিপিকার|কম্পিউটার অপারেটর|office attendant|অ্যাটেনডেন্ট|সেকশন অফিসার",
    "Textile / RMG": "textile|garment|garments|rmg|apparel|merchandiser|merchandising|knitting|dyeing|spinning|weaving|fabric|washing|sewing|cutting|knitwear|denim|woven|buying house|ie engineer|industrial engineering|টেক্সটাইল|গার্মেন্টস|মার্চেন্ডাইজার|নিটিং|ডাইং|স্পিনিং|উইভিং|বস্ত্র|অ্যাপারেল",
    "Operations": "supply chain|procurement|operations|logistics|garments|textile|support|customer service|স্টোর|অপারেটর|call center|call centre|warehouse|কাস্টমার সার্ভিস|ক্রয় কর্মকর্তা",
}
CITIES = {
    "dhaka": "ঢাকা",
    "chattogram": "চট্টগ্রাম|chittagong",
    "sylhet": "সিলেট",
    "khulna": "খুলনা",
    "rajshahi": "রাজশাহী",
    "rangpur": "রংপুর",
    "barishal": "বরিশাল|barisal",
    "mymensingh": "ময়মনসিংহ",
}


@lru_cache(maxsize=1024)
def word_pattern(term):
    return re.compile(r"(?<![a-z0-9])" + re.escape(term) + r"(?![a-z0-9])")


def contains(text, term):
    term = normalize(term)
    if not term:
        return False
    if term.isascii():
        return bool(word_pattern(term).search(text))
    return term in text


DEGREES = {
    "cse": (
        "computer science and engineering",
        "computer science & engineering",
        "কম্পিউটার সায়েন্স এন্ড ইঞ্জিনিয়ারিং",
    ),
    "eee": (
        "electrical and electronic engineering",
        "electrical and electronics engineering",
        "ইলেকট্রিক্যাল এন্ড ইলেকট্রনিক্স",
    ),
    "ict": (
        "information and communication technology",
        "ইনফরমেশন এন্ড কমিউনিকেশন টেকনোলজি",
    ),
    "economics": ("অর্থনীতি",),
    "statistics": ("পরিসংখ্যান",),
    "mathematics": ("গণিত",),
    "physics": ("পদার্থবিজ্ঞান",),
    "chemistry": ("রসায়ন",),
    "finance": ("ফিন্যান্স",),
    "accounting": ("হিসাববিজ্ঞান",),
    "law": ("আইন", "llb"),
    "agriculture": ("কৃষি", "কৃষিবিজ্ঞান"),
    "fisheries": ("মৎস্যবিজ্ঞান",),
    "zoology": ("প্রাণিবিজ্ঞান", "প্রাণীবিজ্ঞান"),
    "botany": ("উদ্ভিদবিজ্ঞান",),
    "biology": ("জীববিজ্ঞান",),
    "microbiology": ("অণুজীববিজ্ঞান",),
    "geography": ("ভূগোল",),
    "environmental science": ("পরিবেশবিজ্ঞান", "পরিবেশ বিজ্ঞান"),
    "political science": ("রাষ্ট্রবিজ্ঞান",),
    "international relations": ("আন্তর্জাতিক সম্পর্ক",),
    "sociology": ("সমাজবিজ্ঞান",),
    "social work": ("সমাজকর্ম",),
    "psychology": ("মনোবিজ্ঞান",),
    "history": ("ইতিহাস",),
    "philosophy": ("দর্শন",),
    "bangla": ("bengali", "বাংলা"),
    "english": ("ইংরেজি",),
    "public administration": ("লোকপ্রশাসন",),
    "pharmacy": ("ফার্মেসি",),
    "nursing": ("নার্সিং",),
    "public health": ("জনস্বাস্থ্য",),
    "marketing": ("বিপণন", "মার্কেটিং"),
    "management": ("ব্যবস্থাপনা",),
    "journalism": ("সাংবাদিকতা",),
    "fine arts": ("চারুকলা",),
    "education": ("শিক্ষা",),
    "literature": ("সাহিত্য",),
    "science": ("বিজ্ঞান",),
    "social science": ("social sciences", "সামাজিক বিজ্ঞান"),
    "humanities": ("মানবিক",),
    "engineering": ("প্রকৌশল",),
    "health": ("স্বাস্থ্য",),
    "environment": ("পরিবেশ",),
    "tourism": ("পর্যটন",),
    "commerce": ("বাণিজ্য",),
    "business administration": ("ব্যবসায় প্রশাসন", "bba", "mba"),
    "civil engineering": ("পুরকৌশল", "সিভিল ইঞ্জিনিয়ারিং"),
    "mechanical engineering": ("যন্ত্রকৌশল", "মেকানিক্যাল ইঞ্জিনিয়ারিং"),
    "textile engineering": ("টেক্সটাইল ইঞ্জিনিয়ারিং", "বস্ত্র প্রকৌশল"),
    "architecture": ("স্থাপত্য",),
    "biochemistry": ("প্রাণরসায়ন",),
    "geology": ("ভূতত্ত্ব",),
    "archaeology": ("প্রত্নতত্ত্ব",),
    "development studies": ("উন্নয়ন অধ্যয়ন",),
    "anthropology": ("নৃবিজ্ঞান",),
    "islamic studies": ("ইসলামিক স্টাডিজ", "ইসলাম শিক্ষা"),
    "arabic": ("আরবি",),
    "linguistics": ("ভাষাবিজ্ঞান",),
}

# A job title may indicate an interest but cannot establish a degree requirement.
OCCUPATIONS = {
    "nursing": ("nurse", "নার্স"),
    "accounting": ("accountant", "হিসাবরক্ষক"),
    "pharmacy": ("pharmacist", "ফার্মাসিস্ট"),
    "journalism": ("journalist", "সাংবাদিক"),
    "geology": ("geologist", "ভূতত্ত্ববিদ"),
    "architecture": ("architect", "স্থপতি"),
    "psychology": ("psychologist", "মনোবিজ্ঞানী"),
    "agriculture": ("agricultural", "agronomist", "কৃষিবিদ"),
    "statistics": ("statistician", "পরিসংখ্যানবিদ"),
    "law": ("legal", "lawyer", "advocate", "আইনজীবী"),
    "economics": ("economist", "অর্থনীতিবিদ"),
    "civil engineering": ("civil engineer", "সিভিল ইঞ্জিনিয়ার"),
    "mechanical engineering": ("mechanical engineer", "মেকানিক্যাল ইঞ্জিনিয়ার"),
}


@lru_cache(maxsize=512)
def aliases_for(term):
    term = normalize(term)
    for key, aliases in DEGREES.items():
        if term in (key, *map(normalize, aliases)):
            return (key, *aliases)
    return (term,)


def degree_match(text, term):
    return any(contains(text, v) for v in aliases_for(term))


def _compile_group_patterns():
    compiled = {}
    for group, raw in GROUPS.items():
        ascii_terms: list[str] = []
        non_ascii_terms: list[str] = []
        for piece in raw.split("|"):
            norm = normalize(piece)
            if not norm:
                continue
            if norm.isascii():
                ascii_terms.append(norm)
            else:
                non_ascii_terms.append(norm)
        ascii_rx = (
            re.compile(
                r"(?<![a-z0-9])(?:"
                + "|".join(re.escape(t) for t in sorted(ascii_terms, key=len, reverse=True))
                + r")(?![a-z0-9])"
            )
            if ascii_terms
            else None
        )
        compiled[group] = (ascii_rx, tuple(non_ascii_terms))
    return compiled


_GROUP_PATTERNS = _compile_group_patterns()
_HR_STRIP_RE = re.compile(r"\b(?:business|public) administration\b")
_SCI_STRIP_RE = re.compile(r"\b(?:bachelor|master) of science\b")
_SOC_STRIP_RE = re.compile(r"\b(?:business|software|sales|product) development\b")
_IT_WORD_RE = re.compile(r"\b(?:it|It)\b")
_NON_TECH_ROLE = re.compile(
    r"\b(?:sales|telesales|business development|marketing|call cent(?:er|re)|"
    r"customer care|customer relations|client acquisition|recruiter|hr|human resources)\b"
)


def _it_role(title, info, education=""):
    """Use role and qualification evidence, not the employer's industry or name."""
    role = normalize(title)
    if _NON_TECH_ROLE.search(role):
        # A software sales vacancy isn't a developer role. Preserve technical pre-sales.
        return subject_match(role, "CSE / IT") and bool(
            re.search(
                r"\b(?:engineer|developer|architect|it support|programmer)\b", role
            )
        )
    if re.search(r"\bqa engineer\b", role) and not re.search(
        r"\b(?:apparel|textile|garments?|fabric|manufacturing|civil)\b",
        normalize(f"{title} {info}"),
    ):
        return True
    details = normalize(_IT_WORD_RE.sub("", info or ""))
    return subject_match(f"{role} {details} {education}", "CSE / IT")


def subject_match(text, subject):
    if subject in _GROUP_PATTERNS:
        if subject == "Human resources":
            text = _HR_STRIP_RE.sub("", text)
        elif subject == "Science":
            text = _SCI_STRIP_RE.sub("", text)
        elif subject == "Social sciences":
            text = _SOC_STRIP_RE.sub("", text)
        ascii_rx, non_ascii = _GROUP_PATTERNS[subject]
        if ascii_rx is not None and ascii_rx.search(text):
            return True
        return any(w in text for w in non_ascii)
    aliases = aliases_for(subject)
    return any(contains(text, v) for v in (*aliases, *OCCUPATIONS.get(aliases[0], ())))


@lru_cache(maxsize=16384)
def job_categories(
    title: str, org: str = "", info: str = "", source: str = ""
) -> tuple[str, ...]:
    """Return up to 3 curated GROUPS categories matching a job listing (cached)."""
    blob = normalize(_IT_WORD_RE.sub("", f"{title} {org} {info}"))
    hits: list[str] = []
    if source == "BDJobs · Textile & RMG":
        hits.append("Textile / RMG")
    for group in _GROUP_PATTERNS:
        if group in hits:
            continue
        matched = (
            _it_role(title, info) if group == "CSE / IT" else subject_match(blob, group)
        )
        if matched:
            hits.append(group)
            if len(hits) >= 3:
                break
    return tuple(hits)


def experience_years(source):
    # A count of years cannot establish experience in a specific field, or which
    # of several acceptable career paths applies. Keep those for manual review.
    return re.search(
        r"(?:at least|minimum(?: of)?|কমপক্ষে|ন্যূনতম)\s+(\d{1,2})"
        r"(?:\s*\([^)]{1,18}\))?\s*(?:years?|বছর|বৎসর).{0,35}?(?:experience|অভিজ্ঞতা)",
        source,
    )


def subject_text(quote, method):
    # Software use and dealer networks in the skills section do not imply an IT role.
    if method == "HTML":
        quote = re.split(
            r" · (?:Experience|Skills|Additional Requirements)\b|(?:Work Experience|Language Requirements|How to Apply|Required Skills|Skills and Competencies|Experience:|Minimum \d+ years)\b",
            quote,
            maxsplit=1,
            flags=re.IGNORECASE,
        )[0]
        quote = quote[:500]
    return normalize(re.sub(r"\b(?:it|It)\b", "", quote))


COMMON_SKILLS = (
    "Python",
    "Django",
    "FastAPI",
    "JavaScript",
    "TypeScript",
    "React",
    "Next.js",
    "Node.js",
    "Java",
    "Spring",
    "C#",
    ".NET",
    "PHP",
    "Laravel",
    "Go",
    "Rust",
    "Flutter",
    "Android",
    "iOS",
    "SQL",
    "PostgreSQL",
    "MySQL",
    "MongoDB",
    "Docker",
    "Kubernetes",
    "AWS",
    "Linux",
    "Git",
    "Machine Learning",
    "Data Analysis",
    "Power BI",
    "Tableau",
    "Excel",
    "Tally",
    "QuickBooks",
    "SAP",
    "AutoCAD",
    "SolidWorks",
    "Photoshop",
    "Illustrator",
    "Figma",
    "SEO",
    "Digital Marketing",
    "SPSS",
    "STATA",
    "DevOps",
    "Cyber Security",
)

_AGE_RANGE_RE = re.compile(
    r"(?<!\d)(\d{1,2})\s*(?:[-–—]|to|থেকে)\s*(\d{1,2})(?:\s*(?:years?|yrs?|বছর|বৎসর))?(?!\d)",
    re.IGNORECASE,
)
_AGE_MAX_RE = re.compile(
    r"(?:maximum(?:\s+age)?|max(?:\s+age)?|up\s*to|not\s+(?:exceeding|more\s+than|over)|"
    r"অনূর্ধ্ব|সর্বোচ্চ|অনধিক)\s*[:\-–]?\s*(\d{1,2})\s*(?:years?|yrs?|বছর|বৎসর)?",
    re.IGNORECASE,
)
_CUTOFF_PRIMARY_RE = re.compile(
    r"(?:(?:as\s+on|as\s+of|on)\s+([^\n.;,]{4,40})|([^\n.;,]{4,35})\s+তারিখে)",
    re.IGNORECASE,
)
_CUTOFF_FALLBACK_RE = re.compile(r"\bby\s+([^\n.;,]{4,40})", re.IGNORECASE)


def _add_years(d: date, years: int) -> date:
    target_year = max(1, min(9999, d.year + years))
    max_day = calendar.monthrange(target_year, d.month)[1]
    return date(target_year, d.month, min(d.day, max_day))


def _evaluate_govt_age(raw_text: str, birth_date_str: str, age_quota: str):
    """Parse explicit BD govt age limit + cutoff date and evaluate applicant eligibility."""
    try:
        bdate = date.fromisoformat(birth_date_str.strip())
    except (AttributeError, ValueError):
        return None
    if bdate.year < 1900 or bdate.year > 2100:
        return None
    norm = normalize(raw_text)
    min_age: int | None = None
    max_age: int | None = None

    for m in _AGE_RANGE_RE.finditer(norm):
        lo, hi = int(m[1]), int(m[2])
        if 16 <= lo <= 25 and 25 <= hi <= 45 and lo < hi:
            # Skip grade ranges like "grade 9-20" or pay scales
            prefix = norm[max(0, m.start() - 18) : m.start()]
            if re.search(r"(?:grade|গ্রেড|bdt|tk|টাকা|salary|বেতন)\s*$", prefix):
                continue
            min_age, max_age = lo, hi
            break

    if max_age is None:
        m = _AGE_MAX_RE.search(norm)
        if m and 25 <= int(m[1]) <= 45:
            max_age = int(m[1])

    if max_age is None:
        return None

    if age_quota in ("freedom_fighter", "disabled") and max_age == 30:
        max_age = 32

    from . import dynamic_sources

    cutoff_iso: str | None = None
    has_cutoff = False
    for rx in (_CUTOFF_PRIMARY_RE, _CUTOFF_FALLBACK_RE):
        for cm in rx.finditer(raw_text):
            seg = cm.group(1) or (cm.group(2) if cm.lastindex and cm.lastindex >= 2 else "") or ""
            parsed_day, _ = dynamic_sources.extract_date_any(seg)
            if parsed_day:
                cutoff_iso = parsed_day
                has_cutoff = True
                break
        if has_cutoff:
            break
    if not cutoff_iso:
        cutoff_iso = today()
    cutoff = date.fromisoformat(cutoff_iso)
    if cutoff < bdate:
        return None

    years = cutoff.year - bdate.year
    months = cutoff.month - bdate.month
    if cutoff.day < bdate.day:
        months -= 1
    if months < 0:
        years -= 1
        months += 12

    eff_min = min_age if min_age is not None else 18
    over_max = cutoff > _add_years(bdate, max_age)
    under_min = cutoff < _add_years(bdate, eff_min)

    if age_quota == "departmental" and over_max and not under_min and years <= 40:
        eligible: bool | None = None
    else:
        eligible = not over_max and not under_min
    near_limit = (
        eligible is True
        and not has_cutoff
        and (max_age * 12 - (years * 12 + months)) <= 6
    )

    return {
        "status": {
            "eligible": eligible,
            "age_years": max(0, years),
            "age_months": max(0, months),
            "min_age": eff_min,
            "max_age": max_age,
            "under_min": under_min,
            "cutoff": cutoff_iso,
        },
        "near_limit": near_limit,
    }


def _skill_overlap(raw_text: str, user_skills: list[str]) -> tuple[int, list[str]]:
    if not user_skills:
        return 0, []
    norm_text = normalize(raw_text)
    user_norm = {normalize(s) for s in user_skills if str(s).strip()}
    matched_user = sum(1 for s in user_norm if contains(norm_text, s))
    missing = [
        skill
        for skill in COMMON_SKILLS
        if contains(norm_text, skill) and normalize(skill) not in user_norm
    ][:6]
    return matched_user, missing


def assess(job, p):
    miss = {
        "reasons": [],
        "review": [],
        "blocked": [],
        "score": 0,
        "missing_skills": [],
        "age_status": None,
    }
    if not p or p["sector"] not in ("all", job.sector):
        return miss
    analysis = getattr(job, "analysis", None)
    evidence = analysis.pdf if analysis and analysis.pdf else {}
    quote = evidence.get("quote", "") if evidence.get("status") == "evidence" else ""
    hits, review, blocked = [], [], []
    used_document = False
    grade_matched = False
    location_matched = False
    subject_explicit = False
    subject_semantic = False
    keywords_matched = False
    degree_matched = False
    cgpa_matched = False
    exp_matched = False
    age_status = None
    age_matched = False
    if job.sector == "govt" and p["grade"]:
        grade = job.grade or (evidence.get("grade") if quote else None)
        if grade and grade != p["grade"] and not evidence.get("conflict"):
            return miss
        if not grade or evidence.get("conflict"):
            review.append("grade")
        else:
            hits.append(f"Grade {grade}")
            grade_matched = True
            used_document = not job.grade
    location = normalize(p["location"])
    if location:
        area = normalize(job.location)
        terms = next(
            (
                [k, *v.split("|")]
                for k, v in CITIES.items()
                if location in normalize(k + "|" + v).split("|")
            ),
            [location],
        )
        if not area:
            review.append("location")
        elif (
            not any(contains(area, x) for x in terms)
            and "anywhere in bangladesh" not in area
        ):
            return miss
        else:
            hits.append(job.location)
            location_matched = True
    text = normalize(f"{job.title} {job.info}")
    # Section headings on the public detail pages are not academic disciplines.
    if evidence.get("method") == "HTML":
        quote = re.sub(
            r"^(?:Education(?:al)?(?: Requirements?| Qualifications?)?|Required Qualifications?)\b\s*[:·]?\s*",
            "",
            quote,
            flags=re.IGNORECASE,
        )
    source = normalize(quote)
    education = subject_text(quote, evidence.get("method"))
    full = text + " " + normalize(re.sub(r"\b(?:it|It)\b", "", quote))
    subject = text + " " + education
    groups = [
        g
        for g in p["subjects"]
        if (
            _it_role(job.title, job.info, education)
            if g == "CSE / IT"
            else subject_match(subject, g)
        )
    ]
    if p["subjects"] and not groups:
        topics = analysis.topics if analysis else []
        if not topics or len(topics) < 2:
            return miss
        (g, topic_score), (_, next_score) = topics
        if (
            g not in p["subjects"]
            or topic_score < 0.90
            or topic_score - next_score < 0.03
            or (g == "CSE / IT" and ("মুদ্রাক্ষরিক" in text or "কম্পিউটার অপারেটর" in text))
        ):
            return miss
        hits.append("AI · " + g)
        review.append("semantic")
        subject_semantic = True
    elif groups:
        subject_explicit = True
    hits.extend(groups)
    if quote and any(not subject_match(text, g) for g in groups):
        used_document = True
    if p["keywords"]:
        words = [
            w for w in p["keywords"] if degree_match(full + " " + normalize(job.org), w)
        ]
        if not words:
            return miss
        hits.extend(words)
        keywords_matched = True
        if quote and any(
            not degree_match(text + " " + normalize(job.org), w) for w in words
        ):
            used_document = True
    if p.get("degree"):
        if degree_match(normalize(job.info) + " " + education, p["degree"]):
            hits.append(p["degree"])
            degree_matched = True
            if quote and not degree_match(normalize(job.info), p["degree"]):
                used_document = True
        else:
            review.append("degree")
    if p.get("cgpa") is not None:
        # Missing CGPA in a circular means no stated floor; only enforce when a floor is present.
        cgpa_re = r"(?:minimum |first class or a )cgpa (?:of )?([0-4](?:\.\d{1,2})?)\s*(?:\(on a |out of )4(?:\.00)?\b"
        needed = re.search(cgpa_re, source)
        from_source = bool(needed)
        if from_source:
            used_document = True
        else:
            needed = re.search(cgpa_re, normalize(job.info or ""))
        if needed:
            cgpa_ctx = source if from_source else normalize(job.info or "")
            if p["cgpa"] < float(needed[1]):
                (
                    review
                    if re.search(r"relax|first class|equivalent", cgpa_ctx)
                    or (from_source and evidence.get("method") == "OCR")
                    else blocked
                ).append("cgpa")
            else:
                hits.append("CGPA ≥ " + needed[1])
                cgpa_matched = True
    if p.get("experience") is not None:
        needed = re.search(r"\b(\d{1,2}) years? experience\b", normalize(job.info))
        from_doc = experience_years(source)
        if from_doc:
            used_document = True
            years = int(from_doc[1])
            specific = not re.fullmatch(
                r"(?:at least|minimum(?: of)?) \d{1,2} years? (?:of )?experience",
                from_doc[0],
            )
            alternatives = re.search(r"\bor\b|relax|অথবা|শিথিল", source)
            if specific or alternatives or evidence.get("method") == "OCR":
                review.append("experience")
            elif p["experience"] < years:
                blocked.append("experience")
            else:
                hits.append(f"{years}y+")
                exp_matched = True
        elif not needed:
            review.append("experience")
        elif p["experience"] < int(needed[1]):
            blocked.append("experience")
        else:
            hits.append(needed[1] + "y+")
            exp_matched = True
    if job.sector == "govt" and p.get("birth_date"):
        age_eval = _evaluate_govt_age(
            f"{job.info or ''} {quote}",
            p["birth_date"],
            p.get("age_quota") or "general",
        )
        if age_eval is not None:
            age_status = age_eval["status"]
            if age_status["eligible"] is False:
                blocked.append("age")
            elif age_status["eligible"] is None:
                review.append("age")
            else:
                hits.append(
                    f"Age {age_status['age_years']}y {age_status['age_months']}m ≤ {age_status['max_age']}y"
                )
                age_matched = True
                if age_eval["near_limit"]:
                    review.append("age")
    if evidence.get("conflict") and "grade" not in review:
        review.append("grade")
    if evidence.get("multiple_roles"):
        review.append("role")
    if evidence.get("status") in ("review", "error") and not job.info:
        review.append("document")
    if used_document:
        if evidence.get("method") == "OCR":
            review.append("ocr")
        method = evidence.get("method", "HTML")
        hits.append(
            method
            if method == "HTML" or not evidence.get("page")
            else f"{method} · p.{evidence['page']}"
        )

    matched_skills, missing_skills = _skill_overlap(
        f"{job.title or ''} {job.info or ''} {quote}", p.get("skills") or []
    )
    final_reasons = list(dict.fromkeys(hits)) or [job.sector]
    if blocked or not final_reasons:
        score = 0
    else:
        raw_score = 40
        if grade_matched:
            raw_score += 12
        if location_matched:
            raw_score += 10
        if subject_explicit:
            raw_score += 16
        elif subject_semantic:
            raw_score += 8
        if keywords_matched:
            raw_score += 12
        if degree_matched:
            raw_score += 10
        if cgpa_matched:
            raw_score += 8
        if exp_matched:
            raw_score += 8
        if age_matched:
            raw_score += 8
        if matched_skills:
            total_job_skills = matched_skills + len(missing_skills)
            raw_score += (
                min(14, round(14 * matched_skills / total_job_skills))
                if total_job_skills
                else min(14, matched_skills * 5)
            )
        raw_score -= 7 * len(review)
        score = max(15, min(100, int(raw_score)))

    return {
        "reasons": final_reasons,
        "review": review,
        "blocked": blocked,
        "score": score,
        "missing_skills": missing_skills,
        "age_status": age_status,
    }


def should_notify(result, p):
    return bool(
        result["reasons"]
        and not result["blocked"]
        and (not result["review"] or p.get("review_alerts"))
    )


def reasons(job, p):
    result = assess(job, p)
    return result["reasons"] if should_notify(result, p) else []
