"""Read the co-op / internship term length straight from the posting text.

The AI grader used to pick from 4 | 8 | 12 | 16 only, so a "3 Month Internship" came
back as "4". This finds explicit lengths ("3 Month Internship", "12-week internship",
"Duration: 4 or 8 months", "8-month co-op") so the job shows what the posting says,
and the grader can tell when a term is not one the candidate takes (3, 4 or 8 months).
"""
from __future__ import annotations

import re

WANTED_TERMS = (3, 4, 6, 8)

_NUM_WORDS = {
    "one": 1, "two": 2, "three": 3, "four": 4, "five": 5, "six": 6, "seven": 7,
    "eight": 8, "nine": 9, "ten": 10, "eleven": 11, "twelve": 12, "thirteen": 13,
    "fourteen": 14, "fifteen": 15, "sixteen": 16, "eighteen": 18, "twenty": 20,
}
_NUM = r"(?:\d{1,2}|" + "|".join(sorted(_NUM_WORDS, key=len, reverse=True)) + r")"
_SEP = r"\s*(?:,\s*(?:or\s+|and\s+)?|/|\bor\b|\band\b|\bto\b|-|–|—)\s*"
_UNIT = r"(months?|mos?\b\.?|weeks?|wks?\b\.?)"
# "3 Month", "4, 8 or 12 months", "12-week", "three (3) months"
_LENGTH_RE = re.compile(
    r"\b(" + _NUM + r"(?:\s*\(\d{1,2}\))?(?:" + _SEP + _NUM + r")*)\s*[-–—]?\s*" + _UNIT,
    re.IGNORECASE,
)
_TERM_WORDS = (
    r"co-?ops?|coop|intern(?:ship)?s?|work\s*terms?|terms?|placements?|duration|"
    r"programs?|contracts?|rotations?|assignments?|appointments?|positions?|roles?|stage"
)
_AFTER_RE = re.compile(r"^[^.\n;]{0,30}?\b(?:" + _TERM_WORDS + r")\b", re.IGNORECASE)
_BEFORE_RE = re.compile(
    r"\b(?:co-?op|coop|intern(?:ship)?|work\s*term|term(?:\s+length)?|duration|length|placement)"
    r"\b[^.\n;]{0,30}$",
    re.IGNORECASE,
)
# Lengths that are not the term: experience, time to graduation, leave, ages.
_NOT_TERM_AFTER_RE = re.compile(
    r"^\s*(?:\)\s*)?(?:of\s+)?(?:(?:prior|relevant|related|work|professional|industry|paid|"
    r"full[-\s]time)\s+)*(?:experience|graduation|remaining|ago|vacation|leave|pto|holidays?|"
    r"notice|probation|old|until|before|after|prior|from)\b",
    re.IGNORECASE,
)
_NOT_TERM_BEFORE_RE = re.compile(
    r"\b(?:within|in\s+the\s+(?:next|last|past)|every|past|last|after|graduat\w*\s+in)\s*$",
    re.IGNORECASE,
)


def _num(token: str) -> int | None:
    token = token.strip().lower()
    if token.isdigit():
        return int(token)
    return _NUM_WORDS.get(token)


def _weeks_to_months(weeks: int) -> int:
    if 15 <= weeks <= 18:
        return 4  # Canadian 16-week co-op term
    if 32 <= weeks <= 36:
        return 8
    return max(1, round(weeks / 4.33))


def detect_term_months(job_title: str, jd_text: str) -> list[int]:
    """Explicit term lengths (in months) the posting states, sorted; [] when none."""
    found: set[int] = set()
    for index, text in enumerate((job_title or "", (jd_text or "")[:20000])):
        for m in _LENGTH_RE.finditer(text):
            before = text[max(0, m.start() - 40) : m.start()]
            after = text[m.end() : m.end() + 40]
            if _NOT_TERM_AFTER_RE.match(after) or _NOT_TERM_BEFORE_RE.search(before):
                continue
            unit_is_term = index == 0  # "Firmware Intern (4 months)"
            if not (unit_is_term or _AFTER_RE.match(after) or _BEFORE_RE.search(before)):
                continue
            weeks = m.group(2).lower().startswith("w")
            for token in re.findall(_NUM, re.sub(r"\(\d{1,2}\)", " ", m.group(1)), re.IGNORECASE):
                n = _num(token)
                if n is None or n <= 0:
                    continue
                months = _weeks_to_months(n) if weeks else n
                if 1 <= months <= 24 and (weeks or n <= 24):
                    found.add(months)
    return sorted(found)


def term_label(months: list[int]) -> str | None:
    """The term to show: 4 or 8 when offered, else what the posting says ("3", "3-6")."""
    if not months:
        return None
    for preferred in (4, 8):
        if preferred in months:
            return str(preferred)
    if len(months) == 1:
        return str(months[0])
    return f"{months[0]}-{months[-1]}"


def is_wanted_term(months: list[int]) -> bool:
    """The candidate takes 4-, 6- or 8-month co-op terms and 3-month (12-week) internships."""
    return any(m in WANTED_TERMS for m in months)
