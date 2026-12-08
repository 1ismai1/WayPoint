"""Multiple-choice answers picked from the profile (Applied Materials / Eightfold)."""

from datetime import date

from app.services.auto_apply.choice_answers import answer_choice, match_option
from app.services.auto_apply.screening import empty_required
from app.services.profile_store import CandidateProfile

TODAY = date(2026, 12, 7)
P = CandidateProfile(degree="B.Eng. Computer Engineering", major="Computer Engineering", graduation_date="2029-04")
YN = ["Yes", "No"]
PROGRAMS = [
    "Technical or Vocation Diploma", "N/A", "Master's in Business Administration (MBA)",
    "Master's Degree (non-MBA)", "Doctorate (PhD, EdD, etc.)", "Bachelor's Degree", "Associate Degree",
]
MAJORS = [
    "System Engineering", "Supply Chain Management",
    "Software Engineer - Computer Science, Computer Engineering",
    "Physics - Quantum, Optics and Photonics, Plasma, Nano, Microelectronics",
    "Electrical Engineering - Electrical, Electronics, Computer Engineering",
    "Business - Sales",
]
TERMS = ["Winter (January - March)", "Summer (July - September)", "Spring (April - June)", "Fall (October - December)"]
STATUS = [
    "I’m in my second to last year of school", "I’m in my final year of school",
    "I’m in an earlier year of school", "I earned my degree in the past 12 months",
]


def ask(q, opts):
    return answer_choice(q, opts, P, today=TODAY)


def test_applied_materials_questions():
    assert ask("Are you currently enrolled in a degree program?", YN) == "Yes"
    assert ask("If you are currently enrolled in a degree program, please indicate which program here?", PROGRAMS) == "Bachelor's Degree"
    assert ask("What is the highest level of education you are pursuing or have completed?", PROGRAMS) == "Bachelor's Degree"
    assert ask("What is/was your major or field of study?", MAJORS).startswith("Electrical Engineering")
    assert ask("What term did you (or will you) graduate in?", TERMS) == "Spring (April - June)"
    assert ask("Are you willing to relocate?", YN) == "Yes"
    assert ask("Which best describes your status?", STATUS) == "I’m in an earlier year of school"


def test_unknown_questions_left_for_tier2():
    assert ask("What is your favourite colour?", ["Red", "Blue"]) is None
    # "How did you hear" now prefers the company site, then LinkedIn.
    assert ask("How did you hear about us?", ["LinkedIn", "Referral", "Other"]) == "LinkedIn"
    assert ask("Are you willing to relocate?", ["Maybe"]) is None


def test_match_option_fuzzy():
    assert match_option(YN, "No") == "No"
    assert match_option(["United States (+1)", "Canada (+1)"], "Canada") == "Canada (+1)"
    assert match_option(YN, "perhaps") is None


def test_empty_required_lists_each_question_once():
    items = [
        {"field_type": "radio", "required": True, "question": "Relocate?", "label": "Yes", "group_checked": False},
        {"field_type": "radio", "required": True, "question": "Relocate?", "label": "No", "group_checked": False},
        {"field_type": "radio", "required": True, "question": "Enrolled?", "label": "Yes", "group_checked": True},
        {"field_type": "text", "tag": "input", "required": True, "label": "City", "value": ""},
        {"field_type": "text", "tag": "input", "required": True, "label": "Email", "value": "a@b.c"},
        {"field_type": "file", "required": True, "label": "Resume", "has_file": True},
    ]
    assert empty_required(items) == ["Relocate?", "City"]


def test_job_country_detection():
    from app.services.auto_apply.choice_answers import job_country

    assert job_country("Santa Clara, CA, US") == "US"
    assert job_country("Austin, TX") == "US"
    assert job_country("Remote - United States") == "US"
    assert job_country("Toronto, ON, Canada") == "Canada"
    assert job_country("Ottawa, ON") == "Canada"
    assert job_country("Waterloo") == "Canada"
    assert job_country(None, "https://jobs.example.ca/x") == "Canada"
    assert job_country("Remote") is None


def test_sponsorship_answer_follows_job_country():
    from app.services.auto_apply.choice_answers import profile_for_job
    from app.services.auto_apply.tier1_playwright import _resolve_profile_value
    from app.services.profile_store import CandidateProfile

    base = CandidateProfile()
    q = {"label": "Will you now or in the future require sponsorship?", "field_type": "radio"}
    auth = {"label": "Are you legally authorized to work in this country?", "field_type": "radio"}
    us = profile_for_job(base, "Santa Clara, CA, US")
    ca = profile_for_job(base, "Toronto, ON, Canada")
    assert _resolve_profile_value(q, us) == "Yes"
    assert _resolve_profile_value(auth, us) == "No"
    assert _resolve_profile_value(q, ca) == "No"
    assert _resolve_profile_value(auth, ca) == "Yes"
    assert "job_country" not in us.model_dump()
