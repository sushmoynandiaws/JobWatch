import re
from functools import lru_cache

from .sources import normalize

# Personal interests, not proof of eligibility. Free-text terms work outside this list.
GROUPS = {
    "CSE / IT": "cse|cs|it|ict|software|developer|programmer|data engineer|database|system engineer|system analyst|network|cyber|devops|web design|computer science|information technology|computer engineering|cybersecurity|কম্পিউটার বিজ্ঞান|প্রোগ্রামার|আইটি|আইসিটি|কম্পিউটার সায়েন্স|সফটওয়্যার",
    "Finance / Accounting": "account|accounts|accountant|accounting|finance|financial|audit|auditor|banking|cashier|হিসাব|হিসাবরক্ষক|অর্থ|ব্যাংক|ক্যাশিয়ার",
    "Business / Marketing": "sales|marketing|brand|business|bba|mba|crm|commerce|management|বিপণন|বিক্রয়|ব্যবস্থাপনা",
    "Education": "lecturer|teacher|professor|instructor|teaching|education|শিক্ষক|শিক্ষিকা|প্রভাষক|অধ্যাপক|শিক্ষা|ইন্সট্রাকটর",
    "Health": "health|healthcare|nurse|nursing|midwife|dental|medical|medicine|doctor|pharma|pharmacist|pharmacy|clinical|biology|mbbs|biochemist|স্বাস্থ্য|চিকিৎসক|চিকিৎসা|ফার্মাসিস্ট|নার্স|ফার্মেসি",
    "Engineering": "engineering|engineer|civil|electrical|eee|mechanical|architect|প্রকৌশল|প্রকৌশলী|ইঞ্জিনিয়ার|স্থপতি",
    "Human resources": "hr|admin|administration|human resources|recruitment|মানবসম্পদ|প্রশাসন",
    "Agriculture": "agriculture|agricultural|agronomy|fisheries|veterinary|কৃষি|মৎস্য|প্রাণিসম্পদ",
    "Law": "law|legal|lawyer|advocate|llb|আইন|আইনজীবী",
    "Design / Media": "design|designer|graphic|graphics|media|editor|content|journalist|ডিজাইন|সাংবাদিক|সম্পাদক",
    "Social sciences": "sociology|economics|social|development|ngo|research|সমাজ|অর্থনীতি|গবেষণা",
    "Science": "science|chemistry|physics|mathematics|statistics|math|biology|botany|zoology|microbiology|biochemistry|biotechnology|geology|গণিত|রসায়ন|পদার্থ|পরিসংখ্যান|বিজ্ঞান|ভূতত্ত্ব",
    "Arts / Humanities": "literature|humanities|history|philosophy|archaeology|linguistics|fine arts|sculpture|painting|translator|translation|চারুকলা|সাহিত্য|ইতিহাস|দর্শন|ভাস্কর্য|ভাষাবিজ্ঞান|অনুবাদক",
    "Environment": "environment|environmental|geography|climate|forestry|ecology|disaster management|পরিবেশ|ভূগোল|জলবায়ু|বনবিদ্যা|দুর্যোগ",
    "Hospitality / Tourism": "hotel|hospitality|tourism|restaurant|travel|chef|cook|waiter|tour|পর্যটন|হোটেল|রাঁধুনি|বাবুর্চি|কুক",
    "Skilled trades": "mechanic|technician|electrician|welder|plumber|carpenter|fitter|টেকনিশিয়ান|ইলেকট্রিশিয়ান|মেকানিক|কারিগর",
    "Transport / Security": "driver|driving|rider|courier|delivery man|security guard|security officer|watchman|গাড়িচালক|গাড়ি চালক|ড্রাইভার|নিরাপত্তা|প্রহরী",
    "Office support": "office assistant|office support|receptionist|personal assistant|data entry|clerk|typist|peon|অফিস সহকারী|অফিস সহায়ক|মুদ্রাক্ষরিক|সাঁটলিপিকার|কম্পিউটার অপারেটর",
    "Operations": "supply chain|procurement|operations|logistics|garments|textile|support|customer service|স্টোর|অপারেটর",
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


def subject_match(text, subject):
    if subject in GROUPS:
        if subject == "Human resources":
            text = re.sub(r"\b(?:business|public) administration\b", "", text)
        elif subject == "Science":
            text = re.sub(r"\b(?:bachelor|master) of science\b", "", text)
        elif subject == "Social sciences":
            text = re.sub(
                r"\b(?:business|software|sales|product) development\b", "", text
            )
        return any(contains(text, w) for w in GROUPS[subject].split("|"))
    aliases = aliases_for(subject)
    return any(contains(text, v) for v in (*aliases, *OCCUPATIONS.get(aliases[0], ())))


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


def assess(job, p):
    miss = {"reasons": [], "review": [], "blocked": []}
    if not p or p["sector"] not in ("all", job.sector):
        return miss
    analysis = getattr(job, "analysis", None)
    evidence = analysis.pdf if analysis and analysis.pdf else {}
    quote = evidence.get("quote", "") if evidence.get("status") == "evidence" else ""
    hits, review, blocked = [], [], []
    used_document = False
    if job.sector == "govt" and p["grade"]:
        grade = job.grade or (evidence.get("grade") if quote else None)
        if grade and grade != p["grade"] and not evidence.get("conflict"):
            return miss
        if not grade or evidence.get("conflict"):
            review.append("grade")
        else:
            hits.append(f"Grade {grade}")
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
    groups = [g for g in p["subjects"] if subject_match(subject, g)]
    if p["subjects"] and not groups:
        topics = analysis.topics if analysis else []
        if not topics or len(topics) < 2:
            return miss
        (g, score), (_, next_score) = topics
        if (
            g not in p["subjects"]
            or score < 0.90
            or score - next_score < 0.03
            or (g == "CSE / IT" and ("মুদ্রাক্ষরিক" in text or "কম্পিউটার অপারেটর" in text))
        ):
            return miss
        hits.append("AI · " + g)
        review.append("semantic")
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
        if quote and any(
            not degree_match(text + " " + normalize(job.org), w) for w in words
        ):
            used_document = True
    if p.get("degree"):
        if degree_match(normalize(job.info) + " " + education, p["degree"]):
            hits.append(p["degree"])
            if quote and not degree_match(normalize(job.info), p["degree"]):
                used_document = True
        else:
            review.append("degree")
    if p.get("cgpa") is not None:
        needed = re.search(
            r"(?:minimum |first class or a )cgpa (?:of )?([0-4](?:\.\d{1,2})?)\s*(?:\(on a |out of )4(?:\.00)?\b",
            source,
        )
        if needed:
            used_document = True
        if not needed:
            review.append("cgpa")
        elif p["cgpa"] < float(needed[1]):
            (
                review
                if re.search(r"relax|first class|equivalent", source)
                or evidence.get("method") == "OCR"
                else blocked
            ).append("cgpa")
        else:
            hits.append("CGPA ≥ " + needed[1])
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
        elif not needed:
            review.append("experience")
        elif p["experience"] < int(needed[1]):
            blocked.append("experience")
        else:
            hits.append(needed[1] + "y+")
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
    return {
        "reasons": list(dict.fromkeys(hits)) or [job.sector],
        "review": review,
        "blocked": blocked,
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
