"""Fixes from the 2026-12-08 grade review: CGP isn't a clearance, B capped when A is weak,
same posting from two sources is one job."""

from pathlib import Path

import pytest

from app.services.daemon.scout import posting_key
from app.services.gatekeeper import Gatekeeper, cap_hardware_score
from app.services.profile_store import CandidateProfile, ProfileStore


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


_RUBRIC_GOOD = [{"section": s, "score": 5} for s in "ABCDEFGH"]
_CGP_JD = (
    "Avionics Intern (co-op, 4 months). Canada Rocket Company is registered under Canada's "
    "Controlled Goods Program (CGP). This role may require access to controlled goods; you must "
    "be eligible for, obtain and maintain registration."
)


@pytest.mark.asyncio
async def test_controlled_goods_only_is_not_a_clearance_reject(tmp_path: Path):
    llm = _FixedLLM({
        "clearance_or_citizenship_required": True,
        "reject_reason": "Security clearance or restricted citizenship required.",
        "fit_score": 88, "term_months": 4, "rubric": _RUBRIC_GOOD,
    })
    gk = Gatekeeper(llm_client=llm, profile_store=_store(tmp_path), threshold=70)
    result = await gk.evaluate("Engineering Student Internship, Avionics", "Canada Rocket", _CGP_JD)
    assert result.decision == "READY_FOR_REVIEW"
    assert result.reject_reason is None


@pytest.mark.asyncio
async def test_real_clearance_with_cgp_still_rejects(tmp_path: Path):
    llm = _FixedLLM({"clearance_or_citizenship_required": True, "fit_score": 88, "term_months": 4})
    gk = Gatekeeper(llm_client=llm, profile_store=_store(tmp_path), threshold=70)
    jd = _CGP_JD + " A valid Secret security clearance is required."
    result = await gk.evaluate("Avionics Intern", "Acme", jd)
    assert result.decision == "REJECTED"


def test_hardware_score_capped_when_firmware_fit_is_weak():
    rubric = [{"section": "A", "score": "2"}, {"section": "B", "score": "5", "notes": "schematics"}]
    capped, lost = cap_hardware_score(rubric)
    assert capped[1]["score"] == 3 and lost == 2
    ok = [{"section": "A", "score": 4}, {"section": "B", "score": 5}]
    assert cap_hardware_score(ok)[1] == 0


@pytest.mark.asyncio
async def test_capped_b_lowers_fit_score(tmp_path: Path):
    rubric = [{"section": "A", "score": 2}, {"section": "B", "score": 5}] + [
        {"section": s, "score": 4} for s in "CDEFGH"
    ]
    llm = _FixedLLM({"fit_score": 70, "term_months": 4, "rubric": rubric})
    gk = Gatekeeper(llm_client=llm, profile_store=_store(tmp_path), threshold=70)
    result = await gk.evaluate("Medical Device Intern", "Hospital", "Intern. SolidWorks prototyping.")
    assert result.fit_score == 65
    assert result.decision == "REJECTED"  # under 70 is rejected


def test_posting_key_ignores_legal_suffix_and_country():
    a = posting_key("FPGA Digital Design Engineering Intern (May 2027) (4 months)",
                    "Kepler Communications", "Toronto, Ontario")
    b = posting_key("FPGA Digital Design Engineering Intern (May 2027) (4 months)",
                    "Kepler Communications Inc.", "Toronto, Ontario, Canada")
    assert a == b
    c = posting_key("FPGA Digital Design Engineering Intern (May 2027) (4 months)",
                    "Kepler Communications", "Ottawa, Ontario")
    assert a != c
