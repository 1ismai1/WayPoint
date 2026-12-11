"""2026-12-11 grade review: a D (work authorization) 0 must not zero the whole grade,
and a job with no description is never graded (it came back all zeros = auto-reject)."""

from pathlib import Path

import pytest

from app.services.gatekeeper import Gatekeeper, has_gradable_description
from app.services.profile_store import CandidateProfile, ProfileStore

_JD = (
    "Firmware/Software Engineer Intern, summer 2027 (12 weeks). Requirements: C/C++, "
    "microcontrollers, embedded systems, lab equipment. Pursuing a Bachelor's in Electrical "
    "or Computer Engineering. "
) * 3


def _store(tmp_path: Path) -> ProfileStore:
    (tmp_path / "resumes").mkdir()
    store = ProfileStore(
        profile_path=tmp_path / "profile.local.json",
        example_path=tmp_path / "profile.example.json",
        resumes_dir=tmp_path / "resumes",
    )
    store.save(CandidateProfile())
    return store


class _FixedLLM:
    def __init__(self, raw: dict):
        self.raw = raw

    async def chat_json(self, *args, **kwargs):
        return dict(self.raw)


def _rubric(d: int, rest: int = 4) -> list[dict]:
    return [
        {"section": s, "score": d if s == "D" else rest, "notes": "No sponsorship now or in the future." if s == "D" else ""}
        for s in "ABCDEFGH"
    ]


@pytest.mark.asyncio
async def test_auth_zero_keeps_skills_fit_and_says_why(tmp_path: Path):
    llm = _FixedLLM({"fit_score": 18, "term_months": 3, "rubric": _rubric(0)})
    gk = Gatekeeper(llm_client=llm, profile_store=_store(tmp_path), threshold=70)
    result = await gk.evaluate("Firmware/Software Engineer Intern", "Acme", _JD)
    assert result.decision == "REJECTED"
    assert result.fit_score == 80
    assert result.reject_reason.startswith("Work authorization blocker")
    assert "No sponsorship" in result.reject_reason


@pytest.mark.asyncio
async def test_auth_one_restores_zeroed_fit(tmp_path: Path):
    llm = _FixedLLM({"fit_score": 20, "term_months": 3, "rubric": _rubric(1)})
    gk = Gatekeeper(llm_client=llm, profile_store=_store(tmp_path), threshold=70)
    result = await gk.evaluate("Firmware/Software Engineer Intern", "Acme", _JD)
    assert result.fit_score == 80
    assert result.decision == "READY_FOR_REVIEW"


@pytest.mark.asyncio
async def test_honest_low_grade_is_untouched(tmp_path: Path):
    llm = _FixedLLM({"fit_score": 30, "term_months": 3, "rubric": _rubric(3, rest=1)})
    gk = Gatekeeper(llm_client=llm, profile_store=_store(tmp_path), threshold=70)
    result = await gk.evaluate("Firmware/Software Engineer Intern", "Acme", _JD)
    assert result.fit_score == 30
    assert result.reject_reason == "Low fit score (30/100)."


def test_empty_description_is_not_gradable():
    assert not has_gradable_description("")
    assert not has_gradable_description(None)
    assert not has_gradable_description("Honeywell", "Intern Bachelors Elect Eng", "Honeywell")
    assert not has_gradable_description(
        "Intern - Hardware PM - RAVE Aerospace LLC", "Intern - Hardware PM", "RAVE Aerospace LLC"
    )
    assert has_gradable_description(_JD)
    assert has_gradable_description("4-month RTOS C++ co-op.", "Firmware Intern", "Acme")
