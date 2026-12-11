from __future__ import annotations

import json
import re
from collections.abc import Callable
from typing import Any, Literal

from pydantic import BaseModel, Field

from app.services.llm_client import OllamaClient
from app.services.profile_store import CandidateProfile, ProfileStore, strip_secret_keys
from app.services.term_detector import detect_term_months, is_wanted_term, term_label

_DEFENSE_CONTRACTOR_PATTERNS: tuple[tuple[str, re.Pattern[str]], ...] = (
    ("L3Harris", re.compile(r"\bl3\s*harris\b", re.IGNORECASE)),
    ("Lockheed Martin", re.compile(r"\blockheed\s+martin\b", re.IGNORECASE)),
    ("Raytheon", re.compile(r"\braytheon\b", re.IGNORECASE)),
    ("Northrop Grumman", re.compile(r"\bnorthrop\s+grumman\b", re.IGNORECASE)),
    ("General Dynamics", re.compile(r"\bgeneral\s+dynamics\b", re.IGNORECASE)),
    ("BAE Systems", re.compile(r"\bbae\s+systems\b", re.IGNORECASE)),
    ("Anduril", re.compile(r"\banduril\b", re.IGNORECASE)),
    ("Palantir", re.compile(r"\bpalantir\b", re.IGNORECASE)),
    ("General Atomics", re.compile(r"\bgeneral\s+atomics\b", re.IGNORECASE)),
    ("Thales Defense", re.compile(r"\bthales\s+defense\b", re.IGNORECASE)),
)
_RTX_COMPANY_RE = re.compile(r"\brtx\b", re.IGNORECASE)
_RTX_CORP_JD_RE = re.compile(r"\brtx\s+(?:corp(?:oration)?|technologies)\b", re.IGNORECASE)

_TERM_4_8_IN_RANGE_RE = re.compile(
    # "4 or 8 months", "4/8/12-month", "8, or 12 months" (a month unit is required so
    # "8/16-bit MCU" never counts as a term range)
    r"(?:\b(?:4|8)(?:\s*(?:,\s*(?:or\s+|and\s+)?|/|or|and|to|-|–|—)\s*(?:4|8|12|16)\b)+\s*[-–—]?\s*months?\b"
    r"|\b(?:4|8)\s*[-–—]?\s*months?\b"
    r"(?!\s*(?:of\s+)?(?:prior\s+|relevant\s+|work\s+)?experience\b))",
    re.IGNORECASE,
)

_STUDENT_ROLE_RE = re.compile(
    r"\bintern(?:s|ship|ships)?\b|\bco-?op\b|\bcoop\b|\bstudent\b|\bwork\s*term\b|\bplacement\b",
    re.IGNORECASE,
)
# Anything under this is rejected (user, 2026-12-08: "any company below 70 should
# automatically be rejected"). There is no 50-69 "maybe" band any more.
LOW_FIT_REJECT_BELOW = 70


# French (Quebec) and common typos: only trusted in the title, since "stage" is an
# ordinary English word in descriptions.
_STUDENT_TITLE_EXTRA_RE = re.compile(
    r"\bstagiaire?s?\b|\bstages?\b|\bintership\b|\binterships\b|\balternance\b",
    re.IGNORECASE,
)


def is_student_role(job_title: str, jd_text: str) -> bool:
    """True when the title or the top of the JD names an intern/co-op/student role."""
    return bool(
        _STUDENT_ROLE_RE.search(job_title)
        or _STUDENT_TITLE_EXTRA_RE.search(job_title)
        or _STUDENT_ROLE_RE.search(jd_text[:2000])
    )


_TITLE_TERM_12_16_RE = re.compile(
    r"\b(12|16)(?:\s*(?:or|/|to|-|–|—)\s*(?:12|16))?\s*[-–—]?\s*months?\b",
    re.IGNORECASE,
)
_JD_TERM_12_16_RE = re.compile(
    r"(?:\b(12|16)(?:\s*(?:or|/|to|-|–|—)\s*(?:12|16))?\s*[-–—]?\s*months?\b"
    r"[^.\n]{0,25}\b(?:co-?op|intern(?:ship)?|work\s*term|term|placement|duration|program|contract|rotation)\b"
    r"|\b(?:term(?:\s+length)?|duration|length|co-?op|intern(?:ship)?|placement|work\s*term)\b"
    r"[^.\n]{0,25}\b(12|16)(?:\s*(?:or|/|to|-|–|—)\s*(?:12|16))?\s*[-–—]?\s*months?\b)",
    re.IGNORECASE,
)
_BOILERPLATE_12_16_RE = re.compile(
    r"(?:\b(?:within|at\s+least)\s+(?:12|16)\s*months?\b"
    r"|\b(?:12|16)\s*[-–—]?\s*months?\s*(?:of\s+graduation|remaining|until\s+graduation|(?:of\s+)?(?:prior\s+|relevant\s+|work\s+)?experience)\b)",
    re.IGNORECASE,
)

_GATEKEEPER_SYSTEM_PROMPT = """You are the Career-Ops Gatekeeper for an Embedded Systems & Firmware Engineering Co-op candidate.
Evaluate the job posting strictly against the candidate profile using the Career-Ops A-H rubric:
A: Core Firmware & Embedded Systems Fit (bare-metal C/C++, STM32, RTOS, drivers)
B: Hardware / PCB / Bring-Up & Silicon Validation Alignment (Altium, KiCad, FPGA/Verilog, lab equipment).
   B is about designing, bringing up or testing electronics. Reading schematics, electrical
   basics or using a multimeter on their own are B 2 at most. If A is 0-2, B is at most 3.
C: Co-op / Intern Level & Term Eligibility (4-, 6- or 8-month co-ops and 3-month / 10-12-week
   summer internships are all fine (C 4-5, never deduct for a 3- or 6-month term); 12/16-month
   is disqualified; other lengths such as 5 or 10 months are a term mismatch: C = 1-2)
D: Work Authorization & J-1 / Canadian Eligibility (flag security clearance or US-citizenship-only locks)
E: Domain & Non-Defense Compliance (reject defense contractors)
F: Flagship Proof-Point Overlap (OTA bootloader, DMA/FatFS telemetry logger, custom PCB)
G: Growth Signal (how much this role grows the candidate's embedded/hardware career)
H: Tailored Application Readiness (keywords matched/missing)

How to read the posting:
- Judge fit MAINLY against the requirements / qualifications section ("Your Background",
  "What you'll bring", "Requirements", "Qualifications", "Must have"). That is what the
  employer actually asks of the candidate.
- Items marked "asset", "nice to have", "preferred", "bonus" are small bonuses when matched
  and only a tiny deduction when missing.
- NEVER penalize products, tools, standards or platforms that appear only in the
  responsibilities, team/product description or company blurb (e.g. "you will work on
  <product>", certification standards the team follows). Interns learn those on the job.
  Do not list them in missing_keywords.
- matched_keywords = posting requirements the candidate HAS. missing_keywords = skills the
  POSTING asks for that the candidate LACKS. Never put the candidate's own skills in
  missing_keywords just because the posting does not use them; that is not a gap.
- An electrical / computer engineering intern role that the candidate's program qualifies them
  for is a good fit (70+) even when it uses different tools (PLC, SCADA, HMI, power systems):
  interns are trained on the job. Score low only for real blockers (wrong field, term, level,
  location/authorization, defense).
- That 70+ rule is for engineering design, test, controls or firmware work. Electrical-adjacent
  roles in another function are 40-50: technical sales / quoting, construction or project
  coordination, building / civil electrical (lighting, AutoCAD/Revit, ITS), and mechanical CAD
  prototyping (SolidWorks, Fusion 360).
- A software / firmware role should not lose points on B (hardware/PCB) just because it is
  not a hardware role: score B 3 when hardware is irrelevant to the posting.
- Light flags (small deduction, never a rejection on their own): a preferred year of study the
  candidate is not in (see current_year_of_study), vague "must meet eligibility requirements
  for security-sensitive projects" wording. Only set clearance_or_citizenship_required for an
  explicit clearance or citizenship lock the candidate cannot meet.
- Canada's Controlled Goods Program (CGP) registration / "must be eligible for controlled
  goods" is NOT a security clearance. The candidate is a Canadian citizen and meets it: never
  set clearance_or_citizenship_required for CGP, and never deduct for it.
- A company that serves many markets (one of them aerospace & defense) is not a defense
  contractor.
- If the candidate meets every hard requirement, fit_score should be 85+.
- Score every section on its own. A work-authorization problem lowers D only: never zero
  A, B, C, E-H (or fit_score) because of it. fit_score is the skills/role fit; the code
  handles authorization blockers from D.
- D is 0 only when the posting itself says so: no visa sponsorship / must be authorized to
  work in the US without sponsorship / citizens or permanent residents only. A US location
  alone is D 3, not 0. Put the posting's exact wording in D's notes.

Rules learned from the candidate's own grades (apply them strictly):
- Posting REQUIRES a Master's or PhD (not "or Bachelor's"): fit_score 0-10, the candidate is
  an undergrad.
- Not an intern / co-op / student role, or it requires 2+ years of professional experience:
  fit_score 0-40, however good the skills match.
- Full-time entry-level / new-grad jobs ("Engineer I", "EIT", "Early Career", "0-2 years",
  "co-op experience counts toward") are NOT student roles even when they mention co-ops or
  internships: fit_score at most 35 and score C 0-1.
- A strong embedded/firmware match located in the USA: still 80-90. US location is a small
  deduction, not a blocker.
- Full-time or experienced roles centred on ASIC / FPGA / RTL / silicon power validation:
  about 40. An FPGA / digital-design INTERN role the candidate qualifies for (Verilog basics):
  about 60-70.
- Missing CAN, embedded Linux, networking protocols, MATLAB circuit simulation or preferred
  CAD tools on an otherwise matching co-op: small deduction only (70-85).

Score EVERY section from 0 to 5, where 5 = excellent match and 0 = disqualifying.
fit_score is the overall match from 0 to 100 (NOT 0-5): 100 = ideal, 70+ = worth applying, under 40 = poor.
career_ops_tier is 1 (best) to 5 (worst).

Always return strict JSON with no extra commentary."""

_GATEKEEPER_SCHEMA_HINT = """{
  "term_months": "term length in months exactly as the posting states it (e.g. 3, 4, 6, 8, 12, 16) or unknown; never round a 3-month internship up to 4",
  "clearance_or_citizenship_required": false,
  "defense_contractor": false,
  "reject_reason": null,
  "fit_score": "integer 0-100",
  "career_ops_tier": "integer 1-5",
  "rubric": [{"section": "A", "name": "Core Firmware Fit", "score": "integer 0-5", "notes": ""}],
  "matched_keywords": ["C", "STM32"],
  "missing_keywords": []
}"""

_ANSWER_BANK_TOPICS = (
    "firmware_debugging",
    "hardware_bring_up",
    "ota_rtos",
    "coop_availability",
)


class GatekeeperResult(BaseModel):
    """Structured Stage 1 + Stage 2 Gatekeeper decision and Career-Ops A-H evaluation."""

    decision: Literal["REJECTED", "READY_FOR_REVIEW", "SCOUTED"]
    # Months as the posting states them ("3", "4", "8", "12", "3-6") or "unknown".
    term_months: str = "unknown"
    term_unknown: bool = False
    fit_score: int = 0
    career_ops_tier: int = 0
    reject_reason: str | None = None
    rubric: list[dict[str, Any]] = Field(default_factory=list)
    matched_keywords: list[str] = Field(default_factory=list)
    missing_keywords: list[str] = Field(default_factory=list)
    drafted_answers: list[dict[str, Any]] = Field(default_factory=list)
    # The model's own JSON, kept (not saved on the job) for the training log.
    raw_model_output: dict[str, Any] | None = Field(default=None, exclude=True)


def build_grade_prompt(
    job_title: str, company: str, jd_text: str, candidate_context: dict[str, Any]
) -> str:
    """The grading prompt (before calibration examples). Training data uses it too."""
    return (
        "Evaluate this job posting against the candidate profile.\n\n"
        f"Job Title: {job_title}\n"
        f"Company: {company}\n\n"
        f"Job Description:\n{jd_text}\n\n"
        f"Candidate Profile (JSON):\n{json.dumps(candidate_context, indent=2)}"
    )


def grade_system_prompt() -> str:
    """Same system message OllamaClient.chat_json sends."""
    return (
        f"{_GATEKEEPER_SYSTEM_PROMPT}\n\nReturn a single valid JSON object matching this schema:\n"
        f"{_GATEKEEPER_SCHEMA_HINT}"
    )


def _kw_norm(text: str) -> str:
    return re.sub(r"[^a-z0-9+#]+", " ", (text or "").lower()).strip()


def real_gaps(missing: list[str], jd_text: str, profile: dict[str, Any]) -> list[str]:
    """Keep only gaps the posting actually asks for and the candidate doesn't list.

    The model sometimes lists the candidate's own skills (STM32, RTOS...) as
    "gaps" because the posting doesn't use them. A gap must appear in the
    posting and must not be one of the candidate's skills.
    """
    jd = f" {_kw_norm(jd_text)} "
    own_text = _kw_norm(json.dumps(profile.get("core_stack") or []) + " " + json.dumps(
        profile.get("flagship_artifacts") or []
    ))
    own = f" {own_text} "
    kept: list[str] = []
    for kw in missing:
        k = _kw_norm(kw)
        if not k:
            continue
        words = [w for w in k.split() if len(w) > 2 or w in ("c", "c++", "c#", "ai", "ml")]
        in_jd = f" {k} " in jd or (words and all(f" {w} " in jd for w in words))
        is_own = f" {k} " in own
        if in_jd and not is_own:
            kept.append(kw)
    return kept


def rubric_fit_score(rubric: Any) -> int | None:
    """0-100 fit from the A-H section scores (0-5 each), or None if too few scores.

    Small models often put the rubric's 0-5 scale into fit_score (a perfect
    match came back as "5/100"), so the section scores are the reliable signal.
    """
    scores: list[float] = []
    for item in _coerce_dict_list(rubric):
        try:
            scores.append(float(item.get("score")))
        except (TypeError, ValueError):
            continue
    if len(scores) < 4:
        return None
    scale = 10.0 if max(scores) > 5 else 5.0
    total = sum(min(max(v, 0.0), scale) for v in scores)
    return int(round(100 * total / (scale * len(scores))))


_CGP_RE = re.compile(r"controlled\s+goods|\bCGP\b", re.IGNORECASE)
# Locks the candidate (a Canadian citizen) can't meet; CGP alone isn't one of them.
_HARD_LOCK_RE = re.compile(
    r"security\s+clearance|\bsecret\b|\bITAR\b|u\.?s\.?\s+(?:citizen|person)"
    r"|clearance\s+(?:is\s+)?required|reliability\s+status|enhanced\s+reliability",
    re.IGNORECASE,
)


def _only_controlled_goods_lock(jd_text: str) -> bool:
    """True when the posting's only lock is Canada's Controlled Goods Program."""
    return bool(_CGP_RE.search(jd_text or "")) and not _HARD_LOCK_RE.search(jd_text or "")


def reject_reason_matches_clearance(reason: Any) -> bool:
    text = str(reason or "").lower()
    return any(w in text for w in ("clearance", "citizenship", "controlled goods", "cgp"))


# Model fit this far under the non-D sections means it zeroed the grade for D alone.
AUTH_ZEROED_GAP = 25
# Words a failed fetch leaves behind besides the job title and company name.
_PAGE_SHELL_WORDS = frozenset(
    "inc llc ltd corp co the careers career site campus jobs job search apply now".split()
)


def has_gradable_description(
    jd_text: str | None, job_title: str = "", company: str = ""
) -> bool:
    """False for an empty posting text or one that is only the title / company name.

    A failed fetch left "Honeywell" or "Intern - ... - RAVE Aerospace LLC" as the
    description; the model then scored every section 0 and the job was auto-rejected.
    """
    words = set(re.findall(r"[a-z0-9]+", (jd_text or "").lower()))
    if not words:
        return False
    if len(" ".join((jd_text or "").split())) >= 100:
        return True
    known = set(re.findall(r"[a-z0-9]+", f"{job_title} {company}".lower())) | _PAGE_SHELL_WORDS
    return not words <= known


def _rubric_item(rubric: list[dict[str, Any]], section: str) -> dict[str, Any] | None:
    for item in rubric:
        if str(item.get("section", "")).strip().upper() == section:
            return item
    return None


def _section_score(item: dict[str, Any]) -> float | None:
    try:
        return float(item.get("score"))
    except (TypeError, ValueError):
        return None


def cap_hardware_score(rubric: list[dict[str, Any]]) -> tuple[list[dict[str, Any]], float]:
    """B (hardware) is at most 3 when A (firmware/embedded) is 0-2.

    The model gave sales, lighting-design and mechanical-CAD roles B 4-5 for
    "schematics" or "bench testing". Returns the rubric and how many points B lost.
    """
    by_section = {str(item.get("section", "")).strip().upper(): item for item in rubric}
    a, b = by_section.get("A"), by_section.get("B")
    if a is None or b is None:
        return rubric, 0.0
    a_score, b_score = _section_score(a), _section_score(b)
    if a_score is None or b_score is None or a_score > 2 or b_score <= 3:
        return rubric, 0.0
    b["score"] = 3
    b["notes"] = (str(b.get("notes") or "") + " (capped at 3: weak firmware fit)").strip()
    return rubric, b_score - 3


def _compute_tier(fit_score: int) -> int:
    if fit_score >= 85:
        return 1
    if fit_score >= 70:
        return 2
    if fit_score >= 55:
        return 3
    if fit_score >= 40:
        return 4
    return 5


_TERM_VALUE_RE = re.compile(
    r"^\s*(\d{1,2})(?:\.0+)?(?:\s*[-–—]?\s*(?:months?|mos?))?\s*$",
    re.IGNORECASE,
)
# A known term the candidate doesn't take (e.g. 10 months; 3, 4, 6 and 8 are fine) is
# never auto-queued: capped under the bar, so it's rejected as low fit.
TERM_MISMATCH_MAX_SCORE = 69


def _normalize_term(raw_term: Any) -> tuple[str, bool]:
    if raw_term is None or isinstance(raw_term, bool):
        return "unknown", True
    if isinstance(raw_term, (int, float)):
        if float(raw_term).is_integer() and 1 <= int(raw_term) <= 24:
            return str(int(raw_term)), False
        return "unknown", True
    match = _TERM_VALUE_RE.match(str(raw_term))
    if match and 1 <= int(match.group(1)) <= 24:
        return str(int(match.group(1))), False
    return "unknown", True


def _term_numbers(term: str) -> list[int]:
    return [int(n) for n in re.findall(r"\d+", term or "")]


def _coerce_bool(value: Any, default: bool = False) -> bool:
    if isinstance(value, bool):
        return value
    if isinstance(value, (int, float)):
        return bool(value)
    if isinstance(value, str):
        normalized = value.strip().lower()
        if normalized in {"true", "1", "yes", "y"}:
            return True
        if normalized in {"false", "0", "no", "n", "", "null", "none"}:
            return False
    return default


def _coerce_str_list(value: Any) -> list[str]:
    if not isinstance(value, list):
        return []
    return [str(item) for item in value if item is not None]


def _coerce_dict_list(value: Any) -> list[dict[str, Any]]:
    if not isinstance(value, list):
        return []
    return [item for item in value if isinstance(item, dict)]


# Fixed anchors so the scale means something before you've graded any jobs.
_BUILT_IN_ANCHORS: tuple[dict[str, Any], ...] = (
    {
        "title": "Firmware Engineering Co-op (4 or 8 months)",
        "summary": "Bare-metal C on STM32, FreeRTOS drivers, bootloader work, Canada, open to Canadian students",
        "grade": 92,
        "why": "Core stack and term both match",
    },
    {
        "title": "Hardware Test Intern (summer)",
        "summary": "Mostly cable assembly, running scripted tests and logging results; little design or coding",
        "grade": 48,
        "why": "Relevant domain but low-skill work",
    },
    {
        "title": "Software Engineering Intern",
        "summary": "Web front-end in React/TypeScript, no embedded or hardware work",
        "grade": 20,
        "why": "Wrong field",
    },
)
MAX_USER_EXAMPLES = 20
_EX_WORD_RE = re.compile(r"[a-z0-9+#]{3,}")


def _relevance(example: dict[str, Any], job_words: set[str]) -> int:
    """How many title/JD words an example shares with the job being graded."""
    text = f"{example.get('title', '')} {example.get('note', '')}".lower()
    return len(set(_EX_WORD_RE.findall(text)) & job_words)


def format_calibration_examples(
    user_examples: list[dict[str, Any]],
    exclude: tuple[str, str] | None = None,
    job_text: str = "",
) -> str:
    """Prompt block of graded examples: the candidate's own grades first, then anchors.

    Every grade the candidate gave is used (up to MAX_USER_EXAMPLES), most similar
    to the job being graded first, so small models see the closest precedent.
    """
    lines = [
        "Calibration examples. Grade on the same 0-100 scale. The candidate's own grades "
        "and notes are the ground truth: follow the reasoning in their notes, and they "
        "override the built-in anchors where they disagree. If this job resembles one "
        "the candidate graded, your fit_score should land near that grade."
    ]
    job_words = set(_EX_WORD_RE.findall(job_text.lower()))
    ordered = sorted(
        enumerate(user_examples),
        key=lambda pair: (-_relevance(pair[1], job_words), pair[0]),
    )
    shown = 0
    for _, ex in ordered:
        key = (str(ex.get("title", "")).lower(), str(ex.get("company", "")).lower())
        if exclude is not None and key == exclude:
            continue
        summary = " ".join(str(ex.get("description") or "").split())[:200]
        note = f" | candidate's note: {ex['note']}" if ex.get("note") else ""
        lines.append(
            f"- [candidate's grade] {ex.get('title')} @ {ex.get('company')}: {ex.get('grade')}/100{note}"
            + (f" | JD excerpt: {summary}" if summary else "")
        )
        shown += 1
        if shown >= MAX_USER_EXAMPLES:
            break
    for ex in _BUILT_IN_ANCHORS:
        lines.append(f"- [anchor] {ex['title']}: {ex['summary']} -> {ex['grade']}/100 ({ex['why']})")
    return "\n".join(lines)


class Gatekeeper:
    """Two-stage job filter: deterministic zero-LLM Stage 1 + local Qwen4 Stage 2 rubric."""

    def __init__(
        self,
        llm_client: OllamaClient,
        profile_store: ProfileStore,
        threshold: int = 70,
        examples_provider: Callable[[], list[dict[str, Any]]] | None = None,
    ) -> None:
        # examples_provider returns the candidate's graded jobs (title, company,
        # description, grade, note), newest first.
        self.examples_provider = examples_provider
        self.llm_client = llm_client
        self.profile_store = profile_store
        self.threshold = threshold

    def _stage1_prefilter(
        self, job_title: str, company: str, jd_text: str
    ) -> GatekeeperResult | None:
        """Reject defense contractors and explicit 12/16-month terms without calling the LLM."""
        title_and_jd = f"{job_title}\n{jd_text}"
        combined = f"{company}\n{job_title}\n{jd_text}"

        for contractor, pattern in _DEFENSE_CONTRACTOR_PATTERNS:
            if pattern.search(combined):
                return GatekeeperResult(
                    decision="REJECTED",
                    term_months="unknown",
                    term_unknown=False,
                    fit_score=0,
                    career_ops_tier=5,
                    reject_reason=f"Defense contractor excluded by policy: {contractor}.",
                )

        if _RTX_COMPANY_RE.search(company) or _RTX_CORP_JD_RE.search(title_and_jd):
            return GatekeeperResult(
                decision="REJECTED",
                term_months="unknown",
                term_unknown=False,
                fit_score=0,
                career_ops_tier=5,
                reject_reason="Defense contractor excluded by policy: RTX.",
            )

        # Only student roles are wanted. Wide LinkedIn/Indeed searches return many
        # full-time posts; reject them here instead of spending ~30s of 35B-model
        # time on each one.
        if not is_student_role(job_title, jd_text):
            return GatekeeperResult(
                decision="REJECTED",
                term_months="unknown",
                term_unknown=True,
                fit_score=0,
                career_ops_tier=5,
                reject_reason="Not an intern/co-op/student role.",
            )

        title_match = _TITLE_TERM_12_16_RE.search(job_title)
        if title_match and not _TERM_4_8_IN_RANGE_RE.search(job_title):
            months: Literal["12", "16"] = "16" if title_match.group(1) == "16" else "12"
            return GatekeeperResult(
                decision="REJECTED",
                term_months=months,
                term_unknown=False,
                fit_score=0,
                career_ops_tier=5,
                reject_reason=f"Excluded {months}-month co-op term (3, 4, 6 or 8 months only).",
            )

        jd_cleaned = _BOILERPLATE_12_16_RE.sub(" ", jd_text)
        jd_match = _JD_TERM_12_16_RE.search(jd_cleaned)
        if jd_match and not _TERM_4_8_IN_RANGE_RE.search(jd_cleaned):
            matched_num = jd_match.group(1) or jd_match.group(2)
            months = "16" if matched_num == "16" else "12"
            return GatekeeperResult(
                decision="REJECTED",
                term_months=months,
                term_unknown=False,
                fit_score=0,
                career_ops_tier=5,
                reject_reason=f"Excluded {months}-month co-op term (3, 4, 6 or 8 months only).",
            )

        return None

    async def evaluate(
        self, job_title: str, company: str, jd_text: str
    ) -> GatekeeperResult:
        """Run Stage 1 hard exclusions, then Stage 2 Qwen4 A-H rubric scoring."""
        stage1_rejection = self._stage1_prefilter(job_title, company, jd_text)
        if stage1_rejection is not None:
            return stage1_rejection

        candidate_context = self.profile_store.to_llm_context()
        prompt = build_grade_prompt(job_title, company, jd_text, candidate_context)
        user_examples: list[dict[str, Any]] = []
        if self.examples_provider is not None:
            try:
                user_examples = list(self.examples_provider())
            except Exception:  # noqa: BLE001 - examples are a nice-to-have
                user_examples = []
        prompt += "\n\n" + format_calibration_examples(
            user_examples,
            exclude=(job_title.lower(), company.lower()),
            job_text=f"{job_title} {jd_text[:1500]}",
        )

        settings_obj = getattr(self.llm_client, "settings", None)
        scoring_model = getattr(settings_obj, "ollama_scoring_model", None) or getattr(
            settings_obj, "ollama_reasoning_model", None
        )
        raw = await self.llm_client.chat_json(
            prompt=prompt,
            system=_GATEKEEPER_SYSTEM_PROMPT,
            model=scoring_model,
            schema_hint=_GATEKEEPER_SCHEMA_HINT,
        )

        term_months, term_unknown = _normalize_term(raw.get("term_months"))
        # What the posting itself says beats the model's reading (it used to round a
        # "3 Month Internship" to 4).
        stated = detect_term_months(job_title, jd_text)
        if stated:
            term_months, term_unknown = term_label(stated) or term_months, False
        term_set = stated or _term_numbers(term_months)
        term_mismatch = (
            not term_unknown
            and bool(term_set)
            and not is_wanted_term(term_set)
            and not any(m in (12, 16) for m in term_set)
        )

        try:
            raw_score = raw.get("fit_score", 0)
            fit_score = max(0, min(100, int(round(float(0 if raw_score is None else raw_score)))))
        except (TypeError, ValueError, OverflowError):
            fit_score = 0
        # A 0-5 "fit_score" means the model used the rubric scale by mistake;
        # rebuild it from the section scores. Otherwise trust the model's overall
        # grade, which is what the calibration examples tune.
        if fit_score <= 5:
            from_rubric = rubric_fit_score(raw.get("rubric"))
            if from_rubric is not None:
                fit_score = from_rubric
        if term_mismatch:
            fit_score = min(fit_score, TERM_MISMATCH_MAX_SCORE)

        rubric, clamped_points = cap_hardware_score(_coerce_dict_list(raw.get("rubric")))
        if clamped_points:
            # Keep the total in step with the lowered section score.
            fit_score = max(0, fit_score - round(clamped_points * 100 / (5 * max(len(rubric), 8))))

        # The model often zeroes the whole grade when only D (work authorization) is
        # the problem (Schneider firmware intern: sections 4-5, D 0, fit 18). Keep the
        # skills fit as the score and reject for authorization with the real reason.
        auth_block: str | None = None
        d_item = _rubric_item(rubric, "D")
        d_score = _section_score(d_item) if d_item else None
        skills_fit = rubric_fit_score([i for i in rubric if i is not d_item])
        if d_score is not None and d_score <= 1 and skills_fit is not None:
            if fit_score < skills_fit - AUTH_ZEROED_GAP:
                fit_score = skills_fit
            if d_score == 0:
                note = " ".join(str(d_item.get("notes") or "").split())[:160]
                auth_block = "Work authorization blocker" + (f": {note}" if note else ".")

        try:
            raw_tier = raw.get("career_ops_tier")
            career_ops_tier = (
                int(round(float(raw_tier))) if raw_tier is not None else _compute_tier(fit_score)
            )
            if not 1 <= career_ops_tier <= 5:
                career_ops_tier = _compute_tier(fit_score)
        except (TypeError, ValueError, OverflowError):
            career_ops_tier = _compute_tier(fit_score)
        if term_mismatch:
            career_ops_tier = max(career_ops_tier, _compute_tier(fit_score))

        clearance_locked = _coerce_bool(raw.get("clearance_or_citizenship_required"), default=False)
        if clearance_locked and _only_controlled_goods_lock(jd_text):
            # Canada's Controlled Goods Program is registration, not a clearance: a
            # Canadian citizen meets it (the model rejected an 88/100 avionics intern).
            clearance_locked = False
            if reject_reason_matches_clearance(raw.get("reject_reason")):
                raw["reject_reason"] = None
        defense_flag = _coerce_bool(raw.get("defense_contractor"), default=False)
        raw_reject_reason = raw.get("reject_reason")
        reject_reason_str = (
            str(raw_reject_reason).strip() if raw_reject_reason else None
        )
        if reject_reason_str and len(reject_reason_str) < 8:
            reject_reason_str = None  # e.g. just "D": fall back to the readable default

        if defense_flag:
            decision: Literal["REJECTED", "READY_FOR_REVIEW", "SCOUTED"] = "REJECTED"
            reject_reason = reject_reason_str or "Defense contractor excluded by policy."
        elif clearance_locked:
            decision = "REJECTED"
            reject_reason = (
                reject_reason_str
                or "Security clearance or restricted citizenship required."
            )
        elif term_months in {"12", "16"} or (
            term_set and all(m in (12, 16) for m in term_set)
        ):
            decision = "REJECTED"
            reject_reason = (
                reject_reason_str
                or f"Excluded {term_months}-month co-op term (3, 4, 6 or 8 months only)."
            )
        elif auth_block:
            decision = "REJECTED"
            reject_reason = auth_block
        elif fit_score < LOW_FIT_REJECT_BELOW:
            decision = "REJECTED"
            reject_reason = f"Low fit score ({fit_score}/100)."
        elif term_unknown:
            decision = "SCOUTED"
            reject_reason = None
        elif fit_score >= self.threshold:
            decision = "READY_FOR_REVIEW"
            reject_reason = None
        else:
            decision = "SCOUTED"
            reject_reason = None

        return GatekeeperResult(
            decision=decision,
            term_months=term_months,
            term_unknown=term_unknown,
            fit_score=fit_score,
            career_ops_tier=career_ops_tier,
            reject_reason=reject_reason,
            rubric=rubric,
            matched_keywords=_coerce_str_list(raw.get("matched_keywords")),
            missing_keywords=real_gaps(
                _coerce_str_list(raw.get("missing_keywords")),
                jd_text,
                candidate_context,
            ),
            drafted_answers=_coerce_dict_list(raw.get("drafted_answers")),
            raw_model_output=raw if isinstance(raw, dict) else None,
        )

    async def refresh_answer_bank(self, profile: CandidateProfile) -> dict[str, str]:
        """Generate reusable engineering & availability answers from a sanitized profile."""
        sanitized_profile = strip_secret_keys(profile.model_dump(mode="json"))
        prompt = (
            "Generate concise, authentic first-person co-op application answers for each topic "
            "using only concrete facts from the candidate profile below.\n"
            "Topics required: firmware_debugging, hardware_bring_up, ota_rtos, coop_availability.\n\n"
            f"Candidate Profile (JSON):\n{json.dumps(sanitized_profile, indent=2)}"
        )
        system = (
            "You draft concise, technical, first-person co-op application answers grounded in "
            "the candidate's actual projects and work authorization. Return JSON only."
        )
        schema_hint = (
            '{"firmware_debugging": "...", "hardware_bring_up": "...", '
            '"ota_rtos": "...", "coop_availability": "..."}'
        )

        settings_obj = getattr(self.llm_client, "settings", None)
        reasoning_model = getattr(settings_obj, "ollama_reasoning_model", None)
        raw = await self.llm_client.chat_json(
            prompt=prompt,
            system=system,
            model=reasoning_model,
            schema_hint=schema_hint,
        )

        source_dict = raw.get("answers") if isinstance(raw.get("answers"), dict) else raw
        bank: dict[str, str] = {}
        for key, value in source_dict.items():
            if value is not None and str(value).strip():
                bank[str(key)] = str(value).strip()

        for topic in _ANSWER_BANK_TOPICS:
            bank.setdefault(topic, "")

        return bank
