"""Answer multiple-choice questions (radios, selects) from the profile, no LLM.

Given the question text and the option labels, pick the option that fits the
candidate: enrolled in a degree, which program / level, major, graduation
term, year of study, willing to relocate. Returns None when unsure, so Tier 2
or the human answers it.
"""

from __future__ import annotations

import re
from datetime import date
from typing import Any

_MONTHS = [
    "january", "february", "march", "april", "may", "june", "july",
    "august", "september", "october", "november", "december",
]
_MONTH_RE = re.compile(r"\b(" + "|".join(m[:3] for m in _MONTHS) + r")[a-z]*\.?", re.I)
_SEASONS = {"winter": (1, 3), "spring": (4, 6), "summer": (7, 9), "fall": (10, 12), "autumn": (10, 12)}


def _norm(text: str) -> str:
    return re.sub(r"\s+", " ", (text or "").replace("’", "'")).strip().lower()


def _yes_no(options: list[str], yes: bool) -> str | None:
    want = "yes" if yes else "no"
    for opt in options:
        if _norm(opt).rstrip(".") == want or _norm(opt).startswith(want + ","):
            return opt
    return None


def _grad(profile: Any) -> tuple[int, int] | None:
    m = re.match(r"(\d{4})-(\d{1,2})", str(getattr(profile, "graduation_date", "") or ""))
    return (int(m.group(1)), int(m.group(2))) if m else None


def _degree_level(profile: Any) -> str:
    deg = _norm(getattr(profile, "degree", ""))
    if re.search(r"\b(phd|ph\.d|doctor)", deg):
        return "doctor"
    if re.search(r"\b(master|m\.eng|m\.sc|msc|meng|m\.a\.sc|masc|mba)\b", deg):
        return "master"
    if re.search(r"\b(associate|diploma)\b", deg):
        return "associate"
    return "bachelor"


def _pick_containing(options: list[str], word: str, avoid: str = "") -> str | None:
    hits = [o for o in options if word in _norm(o) and not (avoid and avoid in _norm(o))]
    return hits[0] if hits else None


def _month_ranges(option: str) -> tuple[int, int] | None:
    found = [_MONTHS.index(next(m for m in _MONTHS if m.startswith(x.lower()[:3]))) + 1
             for x in _MONTH_RE.findall(option)]
    if len(found) >= 2:
        return found[0], found[-1]
    if len(found) == 1:
        return found[0], found[0]
    for season, rng in _SEASONS.items():
        if re.search(rf"\b{season}\b", _norm(option)):
            return rng
    return None


def _term_option(options: list[str], month: int, year: int) -> str | None:
    with_year = [o for o in options if str(year) in o]
    pool = with_year or options
    for opt in pool:
        rng = _month_ranges(opt)
        if rng is None:
            continue
        lo, hi = rng
        if (lo <= month <= hi) if lo <= hi else (month >= lo or month <= hi):
            return opt
    return with_year[0] if len(with_year) == 1 else None


def _best_major(options: list[str], profile: Any) -> str | None:
    phrases = [_norm(getattr(profile, "major", ""))]
    phrases += [_norm(k) for k in getattr(profile, "field_keywords", []) or []]
    phrases = [p for p in phrases if p]
    if not phrases:
        return None
    scored = []
    for opt in options:
        text = _norm(opt)
        score = sum(2 if i == 0 else 1 for i, p in enumerate(phrases) if p in text)
        scored.append((score, opt))
    scored.sort(key=lambda s: -s[0])
    if not scored or scored[0][0] == 0 or (len(scored) > 1 and scored[0][0] == scored[1][0]):
        return None
    return scored[0][1]


# "How did you hear about us?": LinkedIn first (user's choice, 2026-12-08),
# then the employer's own site, then generic job boards.
SOURCE_PREFERENCE = (
    "LinkedIn", "Company Website", "Career Site", "Job Board", "Internet", "Other",
)
SOURCE_PREFERENCE_LOWER = (
    "linkedin", "company website", "career site", "careers site", "careers website",
    "corporate website", "company career", "website", "job board", "internet", "online", "other",
)

_CA_PROVINCE_NAMES = {
    "AB": "Alberta", "BC": "British Columbia", "MB": "Manitoba", "NB": "New Brunswick",
    "NL": "Newfoundland and Labrador", "NS": "Nova Scotia", "NT": "Northwest Territories",
    "NU": "Nunavut", "ON": "Ontario", "PE": "Prince Edward Island", "QC": "Quebec",
    "SK": "Saskatchewan", "YT": "Yukon",
}


def expand_region(value: Any) -> Any:
    """"ON" -> "Ontario" for dropdowns that list full province names."""
    text = str(value or "").strip()
    return _CA_PROVINCE_NAMES.get(text.upper(), value) if len(text) == 2 else value


def answer_choice(question: str, options: list[str], profile: Any, today: date | None = None) -> str | None:
    """The option (exact label from `options`) the profile answers, or None."""
    q = _norm(question)
    opts = [o for o in options if o and o.strip()]
    if not q or len(opts) < 2:
        return None
    today = today or date.today()
    grad = _grad(profile)
    still_studying = grad is None or (grad[0], grad[1]) >= (today.year, today.month)

    if "relocat" in q:
        return _yes_no(opts, bool(getattr(profile, "willing_to_relocate", True)))

    # "Are you a former employee?" / "Have you previously worked for X?"
    if re.search(r"former employee|previously (been )?(employed|worked)|ever (been )?(employed|worked) (by|for|at)"
                 r"|worked (for|at) (us|our company|this company) before|current or former employee", q):
        return _yes_no(opts, False)

    if re.search(r"how did you (first )?(hear|learn|find out)|where did you (hear|find|learn)|source of (application|referral)"
                 r"|how did you find (this|the|our)", q):
        for want in SOURCE_PREFERENCE_LOWER:
            hit = _pick_containing(opts, want)
            if hit:
                return hit
        return None

    # Degree menus ("Bachelor's Degree", "Bachelor of Engineering") never list
    # "B.Eng. Computer Engineering" word for word.
    if re.search(r"\bdegree\b", q) and not re.search(r"\b(do|are|have|will)\b", q):
        deg = _norm(str(getattr(profile, "degree", "") or ""))
        wants = []
        if re.search(r"\bb\.?\s?eng|engineering", deg):
            wants += ["bachelor of engineering", "b.eng", "beng", "bachelor of applied science", "basc"]
        if re.search(r"\bb\.?\s?sc|science", deg):
            wants += ["bachelor of science", "b.sc", "bsc"]
        if re.search(r"\bb\.?|bachelor", deg):
            wants += ["bachelor's degree", "bachelors degree", "bachelor's", "bachelor", "undergraduate"]
        for want in wants:
            hit = _pick_containing(opts, want)
            if hit:
                return hit

    # Language proficiency menus: pick the highest level short of "native" unless offered.
    if re.search(r"proficien|comprehension|\breading\b|\bspeaking\b|\bwriting\b|fluency", q):
        for want in ("native", "fluent", "bilingual", "expert", "advanced", "proficient", "excellent"):
            hit = _pick_containing(opts, want)
            if hit:
                return hit

    # Voluntary self-ID questions answered "prefer not to say" in the profile:
    # sites word the decline option differently ("Decline to state", "I don't wish to answer").
    if re.search(r"gender|\bsex\b|race|ethnic|veteran|disabilit|sexual orientation|pronoun", q):
        field = next(
            (getattr(profile, a, "") for a, k in (
                ("gender", r"gender|\bsex\b|pronoun|orientation"), ("ethnicity", r"race|ethnic"),
                ("veteran_status", r"veteran"), ("disability_status", r"disabilit"),
            ) if re.search(k, q)),
            "",
        )
        if field and re.search(r"prefer not|decline|not (to )?(say|answer|disclose)|don'?t wish|do not wish", _norm(str(field))):
            for opt in opts:
                if re.search(r"prefer not|decline|not (to )?(say|answer|disclose|identify|specified)|don'?t wish|do not wish|choose not|rather not|undisclosed|not declared",
                             _norm(opt)):
                    return opt
        return None

    if re.search(r"which program|indicate which|level of (education|degree)|highest (level|degree)|degree (are you )?(pursuing|type)|type of degree|^(education )?degree$", q):
        level = _degree_level(profile)
        word = {"bachelor": "bachelor", "master": "master", "doctor": "doctor", "associate": "associate"}[level]
        return _pick_containing(opts, word, avoid="business administration" if word == "master" else "")

    if re.search(r"(currently|presently) (enrolled|a student|attending)|are you (enrolled|a student)", q):
        return _yes_no(opts, still_studying)

    if re.search(r"\bmajor\b|field of study|area of study|discipline", q):
        return _best_major(opts, profile)

    # Education section "End date month / year" (Greenhouse) = expected graduation.
    if grad and "education" in q and re.search(r"\bend (date )?(month|year)\b", q):
        want = _MONTHS[grad[1] - 1] if "month" in q else str(grad[0])
        return match_option(opts, want) or _pick_containing(opts, want[:3] if "month" in q else want)

    if grad and re.search(r"graduat", q) and re.search(r"term|when|date|month|season|year|semester", q):
        return _term_option(opts, grad[1], grad[0])

    if grad and re.search(r"best describes your (status|year)|year of (school|study)|which year", q):
        months_left = (grad[0] - today.year) * 12 + (grad[1] - today.month)
        if months_left < 0:
            key = "past 12 months" if months_left > -12 else "more than 12 months"
        elif months_left <= 12:
            key = "final year"
        elif months_left <= 24:
            key = "second to last"
        else:
            key = "earlier year"
        return _pick_containing(opts, key)

    return None


def _word_boundary_match(needle: str, haystack: str) -> bool:
    if not needle or not haystack:
        return False
    return bool(re.search(rf"(?<!\w){re.escape(needle)}(?!\w)", haystack))


def match_option(options: list[str], answer: str) -> str | None:
    """Fuzzy: exact, then starts-with at word boundary, then whole-word match."""
    want = _norm(answer)
    if not want:
        return None
    for test in (
        lambda o: _norm(o) == want,
        lambda o: bool(
            re.match(rf"^{re.escape(want)}(?:$|\b|[^a-z0-9])", _norm(o))
            or (len(_norm(o)) >= 3 and re.match(rf"^{re.escape(_norm(o))}(?:$|\b|[^a-z0-9])", want))
        ),
        lambda o: _word_boundary_match(want, _norm(o))
        or (len(_norm(o)) >= 3 and _word_boundary_match(_norm(o), want)),
    ):
        hits = [o for o in options if _norm(o) and test(o)]
        if len(hits) == 1:
            return hits[0]
    return None


_CA_PROVINCES = r"AB|BC|MB|NB|NL|NS|NT|NU|ON|PE|QC|SK|YT"
_CA_CITIES = (
    "toronto", "ottawa", "waterloo", "kitchener", "markham", "mississauga", "vancouver",
    "burnaby", "montreal", "montréal", "calgary", "edmonton", "winnipeg", "halifax",
    "quebec", "québec", "victoria", "hamilton", "london, on", "kanata",
)
_US_CITIES = (
    "san francisco", "new york", "seattle", "austin", "boston", "san jose",
    "santa clara", "palo alto", "mountain view", "menlo park", "redmond",
    "chicago", "los angeles", "san diego", "denver", "atlanta", "cupertino",
    "sunnyvale", "costa mesa", "fremont", "irvine", "bellevue", "cambridge, ma",
)
_US_STATES = (
    "AL|AK|AZ|AR|CA|CO|CT|DE|FL|GA|HI|ID|IL|IN|IA|KS|KY|LA|ME|MD|MA|MI|MN|MS|MO|MT|NE|NV"
    "|NH|NJ|NM|NY|NC|ND|OH|OK|OR|PA|RI|SC|SD|TN|TX|UT|VT|VA|WA|WV|WI|WY|DC"
)


def job_country(location: str | None, url: str | None = None) -> str | None:
    """Best guess at the job's country: "US", "Canada" or None when unclear."""
    loc = location or ""
    low = _norm(loc)
    if "canada" in low or re.search(rf"(?:^|,\s*)({_CA_PROVINCES})\b", loc):
        return "Canada"
    if (
        re.search(r"united states|\busa\b|\bu\.s\.?\b", low)
        or re.search(r"(?:,\s*|\s)US\b", loc)
        or re.search(rf",\s*({_US_STATES})\b", loc)
        or any(re.search(rf"\b{re.escape(c)}\b", low) for c in _US_CITIES)
    ):
        return "US"
    if any(c in low for c in _CA_CITIES):
        return "Canada"
    host = re.sub(r"^https?://", "", (url or "").lower()).split("/")[0]
    if host.endswith(".ca"):
        return "Canada"
    return None


def profile_for_job(profile: Any, location: str | None, url: str | None = None) -> Any:
    """Copy of the profile with work-auth / sponsorship set for the job's country."""
    country = job_country(location, url)
    if country is None:
        return profile
    sponsor = (
        profile.requires_sponsorship_us if country == "US" else profile.requires_sponsorship_canada
    )
    return profile.model_copy(update={"job_country": country, "requires_sponsorship": sponsor})


_PROVINCE_NAMES = {
    "AB": "alberta", "BC": "british columbia", "MB": "manitoba", "NB": "new brunswick",
    "NL": "newfoundland", "NS": "nova scotia", "ON": "ontario", "PE": "prince edward island",
    "QC": "quebec", "SK": "saskatchewan",
}


def home_area() -> tuple[str, str]:
    """(city, province) from the local profile; ("", "") if unknown. Never hard-coded."""
    try:
        from app.services.profile_store import ProfileStore

        p = ProfileStore().load()
        return (p.city or "").strip(), (p.province_state or "").strip().upper()
    except Exception:  # noqa: BLE001
        return "", ""


def location_rank(
    location: str | None, url: str | None = None, home: tuple[str, str] | None = None
) -> int:
    """Priority: 0 your city / province, 1 rest of Canada, 2 unknown, 3 US."""
    country = job_country(location, url)
    if country == "US":
        return 3
    city, prov = home or ("", "")
    low = _norm(location or "")
    if location and (
        (city and _norm(city) in low)
        or (prov and re.search(rf"(?:^|,\s*){re.escape(prov)}\b", location))
        or (prov in _PROVINCE_NAMES and _PROVINCE_NAMES[prov] in low)
    ):
        return 0
    if country == "Canada":
        return 1
    return 2
