"""Regression tests for the post-build bug-fix pass (deferred review items)."""
from __future__ import annotations

from unittest.mock import AsyncMock

import pytest
from fastapi.testclient import TestClient

from app.db.models import Job, JobStatus
from app.main import create_app
from app.services.ats_detector import detect_ats
from app.services.auto_apply.guardrails import is_submit_control
from app.services.auto_apply.tier1_playwright import _resolve_profile_value
from app.services.career_ops_bridge import _sanitize_slug, _status_value
from app.services.gatekeeper import Gatekeeper
from app.services.profile_store import CandidateProfile
from app.services.url_utils import _is_js_or_meta_redirect_stub
from tests.test_daemon_and_api import _build_test_deps


@pytest.mark.parametrize(
    "url",
    [
        "https://www.tesla.com/en_CA/careers/search/job/firmware-intern-123",
        "https://www.tesla.com/fr/careers/search/job/1",
        "https://www.tesla.com/careers/search/job/1",
    ],
)
def test_tesla_localized_careers_paths_detected(url: str) -> None:
    assert detect_ats(url) == "tesla_custom"


def test_tesla_non_careers_path_is_generic() -> None:
    assert detect_ats("https://www.tesla.com/en_CA/model3") == "generic"


@pytest.mark.asyncio
async def test_12_month_coop_not_rescued_by_8_16_bit_mcu_mention() -> None:
    llm = AsyncMock()
    gk = Gatekeeper(llm_client=llm, profile_store=AsyncMock(), threshold=70)
    result = await gk.evaluate(
        job_title="Embedded Firmware Co-op",
        company="Acme Robotics",
        jd_text="This is a 12-month co-op. Experience with 8/16-bit microcontrollers is an asset.",
    )
    assert result.decision == "REJECTED"
    assert result.term_months == "12"
    llm.chat_json.assert_not_called()


@pytest.mark.asyncio
async def test_4_8_or_12_month_range_still_passes_stage1() -> None:
    llm = AsyncMock()
    llm.chat_json.return_value = {"term_months": 8, "fit_score": 90, "career_ops_tier": 0}
    profile_store = AsyncMock()
    profile_store.to_llm_context = lambda: {}
    gk = Gatekeeper(llm_client=llm, profile_store=profile_store, threshold=70)
    result = await gk.evaluate(
        job_title="Firmware Intern",
        company="Acme",
        jd_text="Co-op term: 4, 8, or 12 months starting May 2027.",
    )
    assert result.decision == "READY_FOR_REVIEW"
    # LLM tier 0 is out of range -> computed from score
    assert result.career_ops_tier == 1


def test_js_redirect_needs_script_context() -> None:
    assert not _is_js_or_meta_redirect_stub("<p>Our office location (Toronto) is great</p>")
    assert _is_js_or_meta_redirect_stub("<script>window.location.href = '/jobs/1';</script>")


def test_workday_next_button_with_unknown_submit_label_blocked() -> None:
    assert is_submit_control("Next", "bottom-navigation-next-button", "My Information", "submit") is False
    assert is_submit_control("Send it", "bottom-navigation-next-button", "Questions", "submit") is True
    assert is_submit_control("Next", "bottom-navigation-next-button", "Review", "button") is True


def _profile() -> CandidateProfile:
    return CandidateProfile(
        full_name="Ada Test",
        first_name="Ada",
        last_name="Test",
        email="a@example.com",
        city="Waterloo",
        work_authorization_canada=True,
        work_authorization_us=False,
        requires_sponsorship=False,
        requires_sponsorship_us=True,
    )


def test_pronoun_us_is_not_treated_as_united_states() -> None:
    field = {"label": "Please let us know if you will require sponsorship", "name": "", "id": ""}
    assert _resolve_profile_value(field, _profile()) == "No"
    field_us = {"label": "Will you require sponsorship to work in the US?", "name": "", "id": ""}
    assert _resolve_profile_value(field_us, _profile()) == "Yes"


def test_snake_and_camel_case_attributes_resolve() -> None:
    field = {"label": "", "name": "", "id": "", "automation_id": "addressSection_city"}
    assert _resolve_profile_value(field, _profile()) == "Waterloo"


def test_slug_and_status_helpers() -> None:
    assert "." not in _sanitize_slug("../../etc.passwd", "x")
    assert _status_value(JobStatus.SUBMITTED) == "SUBMITTED"
    assert _status_value(None) == ""


def test_startup_requeues_jobs_left_in_filling(tmp_path, monkeypatch) -> None:
    deps = _build_test_deps(tmp_path, monkeypatch)
    sf = deps["session_factory"]
    with sf() as session:
        job = Job(
            url="https://boards.greenhouse.io/acme/jobs/1",
            title="Firmware Intern",
            company="Acme",
            status=JobStatus.FILLING.value,
        )
        session.add(job)
        session.commit()
        job_id = job.id

    app = create_app(
        settings=deps["settings"],
        db_session_factory=sf,
        gatekeeper=deps["gatekeeper"],
        orchestrator=deps["orchestrator"],
        career_ops_bridge=deps["career_ops_bridge"],
        profile_store=deps["profile_store"],
        memory_store=deps["memory_store"],
        credential_store=deps["credential_store"],
        start_scheduler=False,
    )
    with TestClient(app):
        pass
    with sf() as session:
        assert session.get(Job, job_id).status == JobStatus.READY_FOR_REVIEW.value


@pytest.mark.asyncio
async def test_start_auto_apply_refuses_needs_human_auth_job(tmp_path, monkeypatch) -> None:
    deps = _build_test_deps(tmp_path, monkeypatch)
    sf = deps["session_factory"]
    with sf() as session:
        job = Job(
            url="https://boards.greenhouse.io/acme/jobs/2",
            title="Firmware Intern",
            company="Acme",
            status=JobStatus.NEEDS_HUMAN_AUTH.value,
        )
        session.add(job)
        session.commit()
        job_id = job.id
    with pytest.raises(ValueError, match="READY_FOR_REVIEW"):
        await deps["orchestrator"].run_job(job_id, sf)


@pytest.mark.asyncio
async def test_jobspy_runs_every_role_group_in_canada_and_us_and_dedupes(tmp_path, monkeypatch) -> None:
    import pandas as pd

    from app.services.daemon import ScoutService
    from app.services.daemon.scout import DEFAULT_JOBSPY_SEARCHES

    deps = _build_test_deps(tmp_path, monkeypatch)
    bridge = deps["career_ops_bridge"]
    monkeypatch.setattr(bridge, "run_scan", AsyncMock(return_value=[]))
    calls: list[dict] = []

    def fake_jobspy(**kwargs):
        calls.append(kwargs)
        return pd.DataFrame(
            [{"job_url": "https://jobs.lever.co/acme/1", "title": "Firmware Intern",
              "company": "Acme", "location": "Toronto", "description": "4-month", "site": "indeed"}]
        )

    scout = ScoutService(
        db_session_factory=deps["session_factory"],
        career_ops_bridge=bridge,
        greenhouse_boards=[],
        lever_companies=[],
        ashby_companies=[],
        jobspy_runner=fake_jobspy,
        jobspy_pause_s=0,
    )
    monkeypatch.setattr(scout, "_canonicalize_posting_url", AsyncMock(side_effect=lambda u: u))
    summary = await scout.run_cycle(enable_jobspy=True)

    assert len(calls) == len(DEFAULT_JOBSPY_SEARCHES) == 6
    assert {c["country_indeed"] for c in calls} == {"canada", "usa"}
    assert all(c["fetch_description"] for c in calls)
    assert any("FPGA" in c["search_term"] for c in calls)
    assert summary.discovered == 1  # same URL from 6 searches counted once
    assert summary.inserted == 1


def test_jobspy_defaults_on_for_new_installs() -> None:
    from app.services.daemon.worker import parse_daemon_meta

    assert parse_daemon_meta(None)[1] is True
