"""Map form fields to profile answers (pure functions, no browser)."""

from __future__ import annotations

import logging
import re
from typing import Any

from app.services.profile_store import CandidateProfile, phone_digits

logger = logging.getLogger(__name__)

_NON_RESUME_FILE_TOKENS = (
    "cover letter",
    "cover_letter",
    "coverletter",
    "transcript",
    "portfolio",
    "writing sample",
    "reference",
    "photo",
    "headshot",
    "diploma",
    "certificate",
    "other document",
)


def _is_non_resume_file_slot(meta: str) -> bool:
    """Return True if a file upload input is for a non-resume document (e.g. cover letter)."""
    low = (meta or "").lower()
    if any(tok in low for tok in _NON_RESUME_FILE_TOKENS):
        return not ("resume" in low or "cv" in low)
    return False


def _norm(value: str) -> str:
    return re.sub(r"\s+", " ", (value or "").strip().lower())


def _resolve_last_name(profile: CandidateProfile) -> str:
    if profile.last_name.strip():
        return profile.last_name.strip()
    parts = profile.full_name.strip().split()
    return parts[-1] if len(parts) > 1 else ""


def _split_identifier(value: str) -> str:
    """Turn addressSection_city / first-name / legalName.lastName into spaced words."""
    spaced = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", value or "")
    return _norm(re.sub(r"[_\-.:\[\]]+", " ", spaced))


_US_MENTION_RE = re.compile(
    r"united states|\busa\b|\bu\.s\.?(?:a\.?)?(?=\W|$)|\bus\s+(?:citizen|work|employ|based|person)"
    r"|\b(?:in|within|the)\s+(?:the\s+)?us\b|\(us\)"
)


def _mentions_us(meta: str) -> bool:
    """True when a question is about the United States (not the pronoun "us")."""
    return bool(_US_MENTION_RE.search(meta))


_NOT_JOB = object()
_MONTH_NAMES = [
    "January", "February", "March", "April", "May", "June", "July",
    "August", "September", "October", "November", "December",
]


def _is_employment_field(field: dict[str, Any], meta: str) -> bool:
    section = _norm(field.get("section", ""))
    return bool(
        re.search(r"employ|experience|work history|current job|professional", section)
        or re.search(r"\b(employer|company name|job title|current (role|job|employer)|work ?experience)\b", meta)
    )


def _is_current_job_end(field: dict[str, Any], profile: CandidateProfile) -> bool:
    """An Employment "End date" while you still work there: leave it empty."""
    if not (profile.currently_employed and profile.current_employer):
        return False
    meta = _norm(" ".join(str(field.get(k, "")) for k in ("label", "name", "id")))
    return bool(re.search(r"\bend\b", meta)) and _is_employment_field(field, meta)


def _date_text(field: dict[str, Any], year: str, month: int) -> str | None:
    """A whole date for one date box (SuccessFactors "End Date" MM/DD/YYYY),
    in the format its placeholder or type shows. None when it shows none."""
    if field.get("field_type") == "date" or (field.get("type") or "") == "date":
        return f"{year}-{month:02d}-01"
    ph = re.sub(r"\s+", "", str(field.get("placeholder") or "")).lower()
    if re.fullmatch(r"mm/dd/yy(yy)?", ph):
        return f"{month:02d}/01/{year}"
    if re.fullmatch(r"dd/mm/yy(yy)?", ph):
        return f"01/{month:02d}/{year}"
    if re.fullmatch(r"dd\.mm\.yy(yy)?", ph):
        return f"01.{month:02d}.{year}"
    if re.fullmatch(r"yyyy-mm-dd", ph):
        return f"{year}-{month:02d}-01"
    if re.fullmatch(r"mm/yy(yy)?", ph):
        return f"{month:02d}/{year}"
    return None


def _employment_value(field: dict[str, Any], meta: str, profile: CandidateProfile) -> Any:
    """Answer from the current job, or _NOT_JOB when the field isn't about employment."""
    if not profile.current_employer or not _is_employment_field(field, meta):
        return _NOT_JOB
    if field.get("field_type") == "checkbox" and re.search(r"current|present|still work", meta):
        return "Yes" if profile.currently_employed else None
    if re.search(r"descri(b|p)|responsibilit|duties|summary|what did you do|accomplish", meta):
        return profile.current_job_description or None
    if re.search(r"company|employer|organi[sz]ation", meta):
        return profile.current_employer
    if re.search(r"\btitle\b|\brole\b|position", meta):
        return profile.current_job_title or None
    m = re.match(r"(\d{4})-(\d{1,2})", profile.current_job_start or "")
    if m and re.search(r"\b(start|from)\b", meta):
        year, month = m.group(1), int(m.group(2))
        if "month" in meta:
            # Workday's date parts are typed number boxes, not month menus.
            if field.get("field_type") in ("dropdown", "select") or field.get("tag") == "select":
                return _MONTH_NAMES[month - 1]
            return f"{month:02d}"
        if "year" in meta:
            return year
        return _date_text(field, year, month) or f"{month:02d}/{year}"
    if re.search(r"\b(end|to)\b", meta) and profile.currently_employed:
        return None
    return _NOT_JOB


def _education_value(field: dict[str, Any], meta: str, profile: CandidateProfile) -> Any:
    """Education / Languages rows (Workday My Experience). _NOT_JOB when not one."""
    section = _norm(field.get("section", ""))
    if re.search(r"\blanguage", section) or re.search(r"\blanguages?\b", meta):
        if re.search(r"fluent", meta) and field.get("field_type") == "checkbox":
            return "Yes"
        if re.search(r"proficien|comprehension|reading|speaking|writing|overall|level", meta):
            return "Fluent"
        if re.search(r"\blanguage\b", meta):
            return (profile.languages or "English").split(",")[0].strip() or None
    is_edu = bool(re.search(r"educat", section) or re.search(r"\byears? attended\b|education", meta))
    if not is_edu:
        return _NOT_JOB
    grad = re.match(r"(\d{4})-(\d{1,2})", profile.graduation_date or "")
    if re.search(r"last year attended|\bto\b|\bend\b|expected|graduat", meta) and re.search(r"year|date", meta):
        if not grad:
            return None
        if "month" in meta:
            return f"{int(grad.group(2)):02d}"
        if "year" not in meta:
            whole = _date_text(field, grad.group(1), int(grad.group(2)))
            if whole:
                return whole
        return grad.group(1)
    if re.search(r"first year attended|\bfrom\b|\bstart\b", meta):
        # Start year: set education_start (YYYY or YYYY-MM) in the profile,
        # else a 4-year degree before graduation is assumed.
        start = re.match(r"(\d{4})(?:-(\d{1,2}))?", str(getattr(profile, "education_start", "") or ""))
        if start:
            year, month = start.group(1), int(start.group(2) or 9)
        elif grad:
            year, month = str(int(grad.group(1)) - 4), 9
        else:
            return None
        if "year" not in meta and "month" not in meta:
            whole = _date_text(field, year, month)
            if whole:
                return whole
        if "month" in meta:
            return f"{month:02d}"
        return year
    if re.search(r"field of study|major|discipline|area of study", meta):
        return profile.major or None
    if re.search(r"\bdegree\b", meta):
        return profile.degree or None
    if re.search(r"\bgpa\b|grade average", meta):
        return profile.gpa or None
    return _NOT_JOB


_BOT_TRAP_RE = re.compile(
    r"for robots|robots only|do not enter if|honeypot|beecatcher", re.I
)


def _is_bot_trap(field: dict[str, Any]) -> bool:
    """Workday's hidden "beecatcher" box ("Enter website. This input is for
    robots only..."): anything typed there marks the visitor as a bot, and
    Workday then quietly ignores Create Account / Sign In."""
    meta = " ".join(
        str(field.get(k) or "") for k in ("label", "name", "id", "automation_id", "question")
    )
    return bool(_BOT_TRAP_RE.search(meta))


def _resolve_profile_value(field: dict[str, Any], profile: CandidateProfile) -> str | None:
    label = _norm(field.get("label", ""))
    raw_attrs = [field.get("name", ""), field.get("id", ""), field.get("automation_id", "")]
    meta = " ".join(
        [label]
        + [_norm(v) for v in raw_attrs]
        + [_split_identifier(v) for v in raw_attrs]
        + [_norm(field.get("placeholder", ""))]
    )

    # Anti-bot trap ("This input is for robots only, do not enter if you're
    # human", Workday): filling it flags the application.
    if re.search(r"for robots|robots only|do not enter if|leave (this )?(field )?(blank|empty)|honeypot", meta):
        return None
    # A phone EXTENSION is not the phone number (Workday rejected Cisco's
    # My Information step with the 10-digit number in Phone Extension).
    if re.search(r"\bextension\b|\bext\b|phoneextension|phone ext", meta):
        return None

    edu = _education_value(field, meta, profile)
    if edu is not _NOT_JOB:
        return edu
    # School/company "name" questions are not your name (ids like ...SchoolName
    # used to match "lname").
    if any(tok in meta for tok in ("school", "university", "college", "institution")):
        return profile.university or None
    job = _employment_value(field, meta, profile)
    if job is not _NOT_JOB:
        return job
    # Optional second values never repeat the main one (EnerSys / SuccessFactors
    # copied the full name into Middle Name, the address into Line 2, the phone
    # into Alternate Phone).
    if re.search(r"\bmiddle\b", meta):
        return getattr(profile, "middle_name", "") or None
    if re.search(r"address (line )?2|address2|addressline2|\b(apt|apartment|suite|unit)\b|line 2", meta):
        return getattr(profile, "address_line2", "") or None
    if re.search(r"\b(phone|telephone|mobile|cell)\b", meta) and re.search(
        r"\b(alternat\w*|secondary|second|other|additional|backup|work|business|office|fax)\b|phone ?2\b", meta
    ):
        return None
    # "Have you been employed by <company>?": a question about past jobs there,
    # not your city or employer (open text: leave it for the human / AI tiers).
    if re.search(r"(been|previously|ever|formerly) (been )?(employed|worked)|employed by|worked (for|at)\b|former employee", meta):
        return None
    # Someone else's name: a referrer, reference, emergency contact or manager.
    if re.search(r"\breferr|\breference|emergency|recruiter|\bmanager|supervisor|relative|spouse|employee'?s? name", meta):
        return None
    # "First & Last Name" (an e-signature) is the whole name, not the last name.
    if re.search(r"first (&|and|\+) last|first(name)? ?/ ?last|full[ _-]?name|signature|\bsign\b", meta) and "school" not in meta:
        return profile.full_name or None
    if re.search(r"\b(preferred|nick)[ _-]?name\b", meta):
        return profile.first_name or None
    if re.search(r"\b(first[ _]?name|fname|given[ _-]?name)\b", meta):
        return profile.first_name or None
    if re.search(r"\b(last[ _]?name|lname|surname|family[ _-]?name)\b", meta):
        return _resolve_last_name(profile) or None
    if "full name" in meta or (
        re.search(r"\bname\b", meta)
        and not any(
            ex in meta
            for ex in ("first", "last", "company", "school", "university", "user", "file")
        )
    ):
        return profile.full_name or None
    if "email" in meta or "e-mail" in meta:
        return profile.email or None
    if re.search(r"(phone )?device type|phone type|type of phone", meta):
        return "Mobile"
    if any(tok in meta for tok in ("phone", "telephone", "mobile")):
        return phone_digits(profile.phone) or None
    if "linkedin" in meta:
        return profile.linkedin_url or None
    if "github" in meta:
        return profile.github_url or profile.portfolio_url or None
    if any(tok in meta for tok in ("portfolio", "website", "personal site")):
        return profile.portfolio_url or None
    if any(tok in meta for tok in ("authorized", "work auth", "eligible to work", "legally")):
        if "canada" in meta:
            return "Yes" if profile.work_authorization_canada else "No"
        if _mentions_us(meta):
            return "Yes" if profile.work_authorization_us else "No"
        country = getattr(profile, "job_country", None)
        if country == "US":
            return "Yes" if profile.work_authorization_us else "No"
        if country == "Canada":
            return "Yes" if profile.work_authorization_canada else "No"
        if profile.work_authorization_canada == profile.work_authorization_us:
            return "Yes" if profile.work_authorization_canada else "No"
        return None

    if "sponsorship" in meta or "sponsor" in meta:
        if "canada" in meta:
            return "Yes" if profile.requires_sponsorship_canada else "No"
        if _mentions_us(meta):
            return "Yes" if profile.requires_sponsorship_us else "No"
        country = getattr(profile, "job_country", None)
        if country == "US":
            return "Yes" if profile.requires_sponsorship_us else "No"
        if country == "Canada":
            return "Yes" if profile.requires_sponsorship_canada else "No"
        return "Yes" if profile.requires_sponsorship else "No"

    if any(tok in meta for tok in ("co-op", "coop", "internship program")):
        return "Yes" if profile.enrolled_in_coop else "No"

    if re.search(r"\b(nationality|citizenship)\b", meta) and "authori" not in meta:
        cits = [c for c in (getattr(profile, "citizenships", None) or []) if c]
        return cits[0] if cits else (profile.country or None)
    if "gender" in meta:
        return profile.gender or None
    if "ethnicity" in meta or re.search(r"\brace\b", meta):
        return profile.ethnicity or None
    if "veteran" in meta:
        return profile.veteran_status or None
    if "disability" in meta:
        return profile.disability_status or None

    # Specific address parts first: Workday ids look like addressSection_city.
    if re.search(r"\bcity\b", meta):
        return profile.city or None
    # "Country/Region" is the country; Workday's id "countryRegion" with label
    # "Province or Territory" is the province, so go by the label here.
    if re.search(r"\bcountry\b", label) and not re.search(r"province|state|territor", label):
        return profile.country or None
    if re.search(r"\b(province|state|region)\b", meta) and "united states" not in meta:
        return profile.province_state or None
    if re.search(r"\b(postal|zip)\b", meta):
        return profile.postal_code or None
    if re.search(r"\bcountry\b", meta):
        return profile.country or None
    if re.search(r"\b(street|address)\b", meta):
        return profile.address or None
    if re.search(r"\blocation\b", meta):
        return profile.location or None
    if any(tok in meta for tok in ("university", "school", "college")):
        return profile.university or None
    if re.search(r"\bdegree\b", meta):
        return profile.degree or None
    if any(tok in meta for tok in ("major", "field of study", "discipline")):
        return profile.major or None
    if "graduation" in meta or "grad date" in meta:
        return profile.graduation_date or None
    if re.search(r"\bgpa\b", meta):
        return profile.gpa or None

    return None


def _match_select_option(options: list[dict[str, str]], target: str) -> str | None:
    target_norm = _norm(target)
    if not target_norm:
        return None
    for opt in options:
        if _norm(opt.get("value", "")) == target_norm or _norm(opt.get("text", "")) == target_norm:
            return opt["value"]
    for opt in options:
        opt_text = _norm(opt.get("text", ""))
        opt_val = _norm(opt.get("value", ""))
        if target_norm in opt_text or (opt_val and target_norm in opt_val):
            return opt["value"]
    return None
