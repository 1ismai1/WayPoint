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

    assert len(calls) == len(scout.jobspy_searches) >= len(DEFAULT_JOBSPY_SEARCHES) == 13
    assert {c["country_indeed"] for c in calls} == {"canada", "usa"}
    assert all(c["fetch_description"] for c in calls)
    assert any("FPGA" in c["search_term"] for c in calls)
    assert summary.discovered == 1  # same URL from 6 searches counted once
    assert summary.inserted == 1


def test_jobspy_defaults_on_for_new_installs() -> None:
    from app.services.daemon.worker import parse_daemon_meta

    assert parse_daemon_meta(None)[1] is True


def test_scan_now_runs_in_background_and_reports_via_status(tmp_path, monkeypatch) -> None:
    import asyncio as _asyncio
    import time

    from app.services.daemon import ScoutSummary

    deps = _build_test_deps(tmp_path, monkeypatch)
    app = create_app(
        settings=deps["settings"],
        db_session_factory=deps["session_factory"],
        gatekeeper=deps["gatekeeper"],
        orchestrator=deps["orchestrator"],
        career_ops_bridge=deps["career_ops_bridge"],
        profile_store=deps["profile_store"],
        memory_store=deps["memory_store"],
        credential_store=deps["credential_store"],
        start_scheduler=False,
    )

    async def slow_cycle(enable_jobspy: bool = False) -> ScoutSummary:
        await _asyncio.sleep(0.3)
        return ScoutSummary(inserted=3)

    monkeypatch.setattr(app.state.scout_service, "run_cycle", slow_cycle)
    monkeypatch.setattr(
        app.state.worker, "run_batch_and_dispatch", AsyncMock(return_value={"evaluated": 3})
    )

    with TestClient(app) as client:
        started = client.post("/api/daemon/scan-now").json()
        assert started == {"started": True, "scan_running": True}
        # A second click while running does not start another scan
        assert client.post("/api/daemon/scan-now").json()["started"] is False
        assert client.get("/api/daemon/status").json()["scan_running"] is True

        deadline = time.time() + 5
        status = {}
        while time.time() < deadline:
            status = client.get("/api/daemon/status").json()
            if not status["scan_running"] and status["last_scan_result"]:
                break
            time.sleep(0.05)
        assert status["scan_running"] is False
        assert status["last_scan_result"]["scout"]["inserted"] == 3
        assert status["last_scan_error"] is None


@pytest.mark.asyncio
async def test_scout_imports_career_ops_pending_pipeline_even_when_scan_fails(tmp_path, monkeypatch) -> None:
    from app.services.daemon import ScoutService

    deps = _build_test_deps(tmp_path, monkeypatch)
    bridge = deps["career_ops_bridge"]
    data_dir = deps["settings"].career_ops_dir / "data"
    data_dir.mkdir(parents=True, exist_ok=True)
    (data_dir / "pipeline.md").write_text(
        "# Pipeline\n\n## Pending\n\n"
        "- [ ] https://job-boards.greenhouse.io/tenstorrent/jobs/1 | Tenstorrent | Firmware Intern | Toronto | posted: 2026-11-13\n"
        "- [x] https://job-boards.greenhouse.io/tenstorrent/jobs/2 | Tenstorrent | Done already | Toronto\n",
        encoding="utf-8",
    )
    monkeypatch.setattr(bridge, "run_scan", AsyncMock(side_effect=TimeoutError("scan.mjs timed out")))
    scout = ScoutService(
        db_session_factory=deps["session_factory"],
        career_ops_bridge=bridge,
        greenhouse_boards=[],
        lever_companies=[],
        ashby_companies=[],
    )
    summary = await scout.run_cycle(enable_jobspy=False)
    assert summary.inserted == 1
    assert any("timed out" in e for e in summary.errors)
    # Second cycle: already imported -> duplicate, not re-inserted
    again = await scout.run_cycle(enable_jobspy=False)
    assert again.inserted == 0 and again.duplicates == 1
    with deps["session_factory"]() as session:
        job = session.query(Job).one()
        assert job.company == "Tenstorrent" and job.title == "Firmware Intern"


@pytest.mark.asyncio
async def test_full_time_roles_rejected_without_llm_call() -> None:
    llm = AsyncMock()
    gk = Gatekeeper(llm_client=llm, profile_store=AsyncMock(), threshold=70)
    result = await gk.evaluate(
        job_title="Senior Firmware Engineer",
        company="Acme",
        jd_text="We are hiring a full-time firmware engineer with 5+ years of experience.",
    )
    assert result.decision == "REJECTED"
    assert "intern" in (result.reject_reason or "").lower()
    llm.chat_json.assert_not_called()


@pytest.mark.asyncio
async def test_jd_fetcher_reads_greenhouse_lever_and_smartrecruiters() -> None:
    import httpx

    from app.services.jd_fetcher import fetch_job_description

    def handler(request: httpx.Request) -> httpx.Response:
        u = str(request.url)
        if u == "https://boards-api.greenhouse.io/v1/boards/tenstorrent/jobs/123":
            return httpx.Response(200, json={"content": "&lt;p&gt;4-month Firmware co-op&lt;/p&gt;&lt;li&gt;STM32&lt;/li&gt;"})
        if u == "https://api.lever.co/v0/postings/zoox/abc":
            return httpx.Response(200, json={"descriptionPlain": "Embedded intern", "lists": [{"text": "Reqs", "content": "<li>C++</li>"}]})
        if u == "https://api.smartrecruiters.com/v1/companies/westerndigital/postings/7441":
            return httpx.Response(200, json={"jobAd": {"sections": {"jobDescription": {"text": "<p>Firmware Intern</p>"}}}})
        return httpx.Response(404)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        gh = await fetch_job_description("https://job-boards.greenhouse.io/tenstorrent/jobs/123", client)
        lv = await fetch_job_description("https://jobs.lever.co/zoox/abc", client)
        sr = await fetch_job_description("https://jobs.smartrecruiters.com/westerndigital/7441-firmware-intern", client)
        missing = await fetch_job_description("https://job-boards.greenhouse.io/tenstorrent/jobs/999", client)
    assert gh == "4-month Firmware co-op\nSTM32"
    assert "Embedded intern" in lv and "C++" in lv
    assert sr == "Firmware Intern"
    assert missing is None


@pytest.mark.asyncio
async def test_worker_fills_missing_description_before_scoring(tmp_path, monkeypatch) -> None:
    from app.services.daemon import AutopilotWorker
    from app.services.daemon import worker as worker_mod

    deps = _build_test_deps(tmp_path, monkeypatch)
    sf = deps["session_factory"]
    with sf() as session:
        session.add(Job(url="https://job-boards.greenhouse.io/acme/jobs/1", title="Firmware Intern",
                        company="Acme", status=JobStatus.SCOUTED.value))
        session.commit()

    async def fake_fetch(url, _client):
        return "4-month firmware co-op working on STM32 bootloaders"

    monkeypatch.setattr(worker_mod, "fetch_job_description", fake_fetch)
    gatekeeper = AsyncMock()
    gatekeeper.evaluate.return_value = __import__("app.services.gatekeeper", fromlist=["GatekeeperResult"]).GatekeeperResult(
        decision="SCOUTED", term_months="4", term_unknown=False, fit_score=50, career_ops_tier=3)
    w = AutopilotWorker(db_session_factory=sf, gatekeeper=gatekeeper, orchestrator=deps["orchestrator"])
    await w.run_batch_and_dispatch(live_mode=False)

    assert "STM32 bootloaders" in gatekeeper.evaluate.call_args.kwargs["jd_text"]
    with sf() as session:
        assert "STM32" in session.query(Job).one().description



@pytest.mark.asyncio
async def test_low_fit_student_role_is_rejected() -> None:
    llm = AsyncMock()
    llm.chat_json.return_value = {"term_months": "unknown", "term_unknown": True, "fit_score": 12, "career_ops_tier": 4}
    profile_store = AsyncMock()
    profile_store.to_llm_context = lambda: {}
    gk = Gatekeeper(llm_client=llm, profile_store=profile_store, threshold=70)
    result = await gk.evaluate(job_title="Firmware Intern", company="Acme", jd_text="Summer internship.")
    assert result.decision == "REJECTED"
    assert "Low fit" in (result.reject_reason or "")


def test_startup_rejects_jobs_scored_by_older_rules(tmp_path, monkeypatch) -> None:
    from app.main import _reject_stale_scored_jobs

    deps = _build_test_deps(tmp_path, monkeypatch)
    sf = deps["session_factory"]
    with sf() as session:
        session.add_all([
            Job(url="https://x.test/1", title="Sr. Engineer, PCB Power Design", company="T",
                status=JobStatus.SCOUTED.value, fit_score=2),
            Job(url="https://x.test/2", title="Field Hardware Engineer", company="G",
                status=JobStatus.READY_FOR_REVIEW.value, fit_score=3),
            Job(url="https://x.test/3", title="Firmware Intern", company="A",
                status=JobStatus.SCOUTED.value, fit_score=20),
            Job(url="https://x.test/4", title="Firmware Co-op", company="B",
                status=JobStatus.READY_FOR_REVIEW.value, fit_score=85),
            Job(url="https://x.test/5", title="Hardware Intern", company="C",
                status=JobStatus.SCOUTED.value),
        ])
        session.commit()
        _reject_stale_scored_jobs(session)
        status = {j.url[-1]: j.status for j in session.query(Job).all()}
    assert status == {
        "1": JobStatus.REJECTED.value,
        "2": JobStatus.REJECTED.value,
        "3": JobStatus.REJECTED.value,
        "4": JobStatus.READY_FOR_REVIEW.value,
        "5": JobStatus.SCOUTED.value,
    }


@pytest.mark.asyncio
async def test_scan_scores_hand_promoted_and_carried_over_jobs(tmp_path, monkeypatch) -> None:
    from app.services.daemon import worker as worker_mod
    from app.services.daemon.worker import AutopilotWorker, count_unscored_jobs
    from app.services.gatekeeper import GatekeeperResult

    deps = _build_test_deps(tmp_path, monkeypatch)
    sf = deps["session_factory"]
    with sf() as session:
        session.add_all([
            Job(url="https://x.test/a", title="Firmware Intern", company="A",
                status=JobStatus.SCOUTED.value, description="x"),
            Job(url="https://x.test/b", title="Hardware Intern", company="B",
                status=JobStatus.READY_FOR_REVIEW.value, description="y"),
        ])
        session.commit()

    async def fake_fetch(url, _client):
        return None

    monkeypatch.setattr(worker_mod, "fetch_job_description", fake_fetch)
    gatekeeper = AsyncMock()
    gatekeeper.evaluate.return_value = GatekeeperResult(
        decision="SCOUTED", term_months="4", term_unknown=False, fit_score=60, career_ops_tier=3)
    w = AutopilotWorker(db_session_factory=sf, gatekeeper=gatekeeper, orchestrator=deps["orchestrator"])

    assert count_unscored_jobs(sf) == 2
    counters = await w.run_batch_and_dispatch(live_mode=False)
    assert counters["evaluated"] == 2
    # Hand-promoted job is scored first and keeps its column.
    assert gatekeeper.evaluate.call_args_list[0].kwargs["job_title"] == "Hardware Intern"
    with sf() as session:
        b = session.query(Job).filter_by(company="B").one()
        assert b.fit_score == 60 and b.status == JobStatus.READY_FOR_REVIEW.value
    assert count_unscored_jobs(sf) == 0


@pytest.mark.asyncio
async def test_gatekeeper_grades_with_scoring_model() -> None:
    from types import SimpleNamespace

    llm = AsyncMock()
    llm.settings = SimpleNamespace(ollama_scoring_model="qwen3:8b", ollama_reasoning_model="qwen4:35b-a3b")
    llm.chat_json.return_value = {"term_months": 4, "fit_score": 80, "career_ops_tier": 1}
    profile_store = AsyncMock()
    profile_store.to_llm_context = lambda: {}
    gk = Gatekeeper(llm_client=llm, profile_store=profile_store, threshold=70)
    await gk.evaluate(job_title="Firmware Co-op", company="Acme", jd_text="4-month co-op.")
    assert llm.chat_json.call_args.kwargs["model"] == "qwen3:8b"


@pytest.mark.asyncio
async def test_linkedin_listing_resolves_to_company_apply_url() -> None:
    import httpx

    from app.services.jd_fetcher import is_job_board_url, resolve_job_board_apply_url

    offsite = (
        '<code id="applyUrl" style="display: none"><!--"https://www.linkedin.com/jobs/view/externalApply/'
        '4495451549?url=https%3A%2F%2Fjobs%2Ekeysight%2Ecom%2Fjobs%2F123&amp;urlHash=abc"--></code>'
    )
    pages = {"4495451549": offsite, "999999999": "<html>Easy Apply</html>"}

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(200, text=pages[request.url.path.rsplit("/", 1)[-1]])

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        assert is_job_board_url("https://ca.linkedin.com/jobs/view/4495451549")
        assert not is_job_board_url("https://boards.greenhouse.io/acme/jobs/1")
        assert await resolve_job_board_apply_url(
            "https://www.linkedin.com/jobs/view/4495451549", client
        ) == "https://jobs.keysight.com/jobs/123"
        assert await resolve_job_board_apply_url(
            "https://www.linkedin.com/jobs/view/999999999", client
        ) is None
        assert await resolve_job_board_apply_url("https://ca.indeed.com/viewjob?jk=1", client) is None


def _orchestrator_env(tmp_path, monkeypatch, url: str, tier1_result):
    from app.config import Settings
    from app.services.auto_apply import (
        AutoApplyOrchestrator,
        Tier1PlaywrightFiller,
        Tier2BrowserUseRunner,
        Tier2Result,
    )
    from tests.test_tier2_and_orchestrator import _FakeBrowserManager, _setup_env

    sf, profile_store, memory_store, cred_store, job_id = _setup_env(tmp_path, monkeypatch)
    with sf() as session:
        session.get(Job, job_id).url = url
        session.get(Job, job_id).ats_type = None
        session.commit()

    calls = {"tier1": 0, "tier2": 0}

    class _Tier1(Tier1PlaywrightFiller):
        async def fill(self, **kwargs):
            calls["tier1"] += 1
            calls["tier1_url"] = kwargs["job_url"]
            return tier1_result

    class _Tier2(Tier2BrowserUseRunner):
        async def run(self, **kwargs):
            calls["tier2"] += 1
            return Tier2Result(completed=True)

    orch = AutoApplyOrchestrator(
        browser_manager=_FakeBrowserManager(),
        tier1_filler=_Tier1(memory_store, cred_store),
        tier2_runner=_Tier2(Settings()),
        profile_store=profile_store,
        memory_store=memory_store,
        credential_store=cred_store,
        notifier=lambda *_: None,
    )
    return orch, sf, job_id, calls


@pytest.mark.asyncio
async def test_easy_apply_listing_is_skipped_without_opening_browser(tmp_path, monkeypatch) -> None:
    from app.services.auto_apply import Tier1Result

    orch, sf, job_id, calls = _orchestrator_env(
        tmp_path, monkeypatch, "https://www.linkedin.com/jobs/view/4495451549", Tier1Result()
    )
    orch._resolve_apply_url = AsyncMock(return_value=None)

    assert await orch.run_job(job_id, sf) == JobStatus.SKIPPED
    assert calls["tier1"] == 0
    with sf() as session:
        job = session.get(Job, job_id)
        assert job.status == JobStatus.SKIPPED.value
        assert "Easy Apply" in job.dealbreaker_reason


@pytest.mark.asyncio
async def test_linkedin_job_fills_the_company_form(tmp_path, monkeypatch) -> None:
    from app.services.auto_apply import Tier1Result

    orch, sf, job_id, calls = _orchestrator_env(
        tmp_path, monkeypatch, "https://www.linkedin.com/jobs/view/4495451549",
        Tier1Result(filled_count=5, reached_review_step=True),
    )
    orch._resolve_apply_url = AsyncMock(return_value="https://boards.greenhouse.io/keysight/jobs/42")

    assert await orch.run_job(job_id, sf) == JobStatus.AWAITING_SUBMIT
    assert calls["tier1_url"] == "https://boards.greenhouse.io/keysight/jobs/42"
    with sf() as session:
        job = session.get(Job, job_id)
        assert job.url == "https://boards.greenhouse.io/keysight/jobs/42"
        assert job.ats_type == "greenhouse"


@pytest.mark.asyncio
async def test_page_without_a_form_pauses_for_human_instead_of_tier2(tmp_path, monkeypatch) -> None:
    from app.services.auto_apply import Tier1Result

    orch, sf, job_id, calls = _orchestrator_env(
        tmp_path, monkeypatch, "https://careers.example.com/jobs/7", Tier1Result()
    )

    assert await orch.run_job(job_id, sf) == JobStatus.NEEDS_HUMAN_AUTH
    assert calls["tier2"] == 0
    with sf() as session:
        assert session.get(Job, job_id).status == JobStatus.NEEDS_HUMAN_AUTH.value


def test_catch_all_login_used_when_site_has_none(tmp_path, monkeypatch) -> None:
    import keyring

    from app.services.credential_store import CredentialStore

    vault: dict[tuple[str, str], str] = {}
    monkeypatch.setattr(keyring, "set_password", lambda s, u, p: vault.__setitem__((s, u), p))
    monkeypatch.setattr(keyring, "get_password", lambda s, u: vault.get((s, u)))
    store = CredentialStore(env_file=tmp_path / "missing.env")

    assert store.get_credentials("keysight.wd5.myworkdayjobs.com") is None
    store.set_credentials("Everything", "me@example.com", "catch-all-pw")
    assert store.get_credentials("keysight.wd5.myworkdayjobs.com") == ("me@example.com", "catch-all-pw")

    store.set_credentials("keysight.wd5.myworkdayjobs.com", "me@example.com", "site-pw")
    assert store.get_credentials("keysight.wd5.myworkdayjobs.com")[1] == "site-pw"


@pytest.mark.asyncio
async def test_fit_score_comes_from_rubric_when_model_uses_0_to_5_scale() -> None:
    llm = AsyncMock()
    llm.chat_json.return_value = {
        "term_months": 4,
        "fit_score": 4,  # small model wrote the rubric scale here
        "rubric": [{"section": s, "score": 4} for s in "ABCDEFGH"],
    }
    profile_store = AsyncMock()
    profile_store.to_llm_context = lambda: {}
    gk = Gatekeeper(llm_client=llm, profile_store=profile_store, threshold=70)
    result = await gk.evaluate(job_title="Firmware Intern", company="Acme", jd_text="4-month co-op.")
    assert result.fit_score == 80
    assert result.decision == "READY_FOR_REVIEW"


def test_startup_restores_jobs_rejected_by_0_to_5_scores(tmp_path, monkeypatch) -> None:
    import json as _json

    from app.main import _repair_rubric_scale_rejections

    deps = _build_test_deps(tmp_path, monkeypatch)
    sf = deps["session_factory"]
    good = {"term_unknown": False, "rubric": [{"section": s, "score": 4} for s in "ABCDEFGH"]}
    bad = {"term_unknown": False, "rubric": [{"section": s, "score": 1} for s in "ABCDEFGH"]}
    with sf() as session:
        session.add_all([
            Job(url="https://x.test/g", title="Firmware Intern", company="G", status=JobStatus.REJECTED.value,
                fit_score=4, dealbreaker_reason="Low fit score (4/100).", fit_analysis_json=_json.dumps(good)),
            Job(url="https://x.test/b", title="Firmware Intern", company="B", status=JobStatus.REJECTED.value,
                fit_score=1, dealbreaker_reason="Low fit score (1/100).", fit_analysis_json=_json.dumps(bad)),
        ])
        session.commit()
        _repair_rubric_scale_rejections(session, threshold=70)
        g = session.query(Job).filter_by(company="G").one()
        b = session.query(Job).filter_by(company="B").one()
        assert (g.status, g.fit_score, g.dealbreaker_reason) == (JobStatus.READY_FOR_REVIEW.value, 80, None)
        assert (b.status, b.fit_score) == (JobStatus.REJECTED.value, 20)


def test_old_database_gets_user_grade_columns(tmp_path) -> None:
    import sqlite3

    from app.db.session import init_db

    db = tmp_path / "old.db"
    con = sqlite3.connect(db)
    con.execute(
        "CREATE TABLE jobs (id INTEGER PRIMARY KEY, url VARCHAR(2048) NOT NULL UNIQUE, "
        "title VARCHAR(512) NOT NULL, company VARCHAR(256) NOT NULL, location VARCHAR(256), "
        "source VARCHAR(64) NOT NULL, ats_type VARCHAR(64), description TEXT, status VARCHAR(32) NOT NULL, "
        "fit_score INTEGER, career_ops_tier INTEGER, dealbreaker_reason VARCHAR(512), fit_analysis_json TEXT, "
        "drafted_answers_json TEXT, resume_path VARCHAR(1024), notes TEXT, created_at DATETIME NOT NULL, "
        "updated_at DATETIME NOT NULL)"
    )
    con.commit()
    con.close()

    sf = init_db(db)
    with sf() as session:
        session.add(Job(url="https://x.test/1", title="Firmware Intern", company="A", user_fit_score=85))
        session.commit()
        assert session.query(Job).one().user_fit_score == 85


def test_user_grade_saved_exported_and_cleared(tmp_path, monkeypatch) -> None:
    deps = _build_test_deps(tmp_path, monkeypatch)
    with deps["session_factory"]() as session:
        session.add(Job(url="https://x.test/9", title="Firmware Intern", company="Acme",
                        fit_score=40, description="STM32"))
        session.commit()
        job_id = session.query(Job).one().id

    app = create_app(
        settings=deps["settings"],
        db_session_factory=deps["session_factory"],
        gatekeeper=deps["gatekeeper"],
        orchestrator=deps["orchestrator"],
        career_ops_bridge=deps["career_ops_bridge"],
        profile_store=deps["profile_store"],
        memory_store=deps["memory_store"],
        credential_store=deps["credential_store"],
        start_scheduler=False,
    )
    with TestClient(app) as client:
        resp = client.patch(f"/api/jobs/{job_id}", json={"user_fit_score": 85, "user_grade_note": "great STM32 fit"})
        assert resp.status_code == 200
        assert resp.json()["user_fit_score"] == 85
        assert client.patch(f"/api/jobs/{job_id}", json={"user_fit_score": 101}).status_code == 422
        exported = client.get("/api/jobs/grades/export").json()
        assert exported[0]["user_fit_score"] == 85 and exported[0]["ai_fit_score"] == 40
        resp = client.patch(f"/api/jobs/{job_id}", json={"clear_user_grade": True})
        assert resp.json()["user_fit_score"] is None
        assert client.get("/api/jobs/grades/export").json() == []


@pytest.mark.asyncio
async def test_user_grades_are_shown_to_the_model_as_examples() -> None:
    llm = AsyncMock()
    llm.chat_json.return_value = {"term_months": 4, "fit_score": 75}
    profile_store = AsyncMock()
    profile_store.to_llm_context = lambda: {}
    examples = [
        {"title": "Firmware Intern", "company": "Acme", "description": "x", "grade": 30, "note": "this one"},
        {"title": "PCB Co-op", "company": "Boards Inc", "description": "Altium layout", "grade": 88, "note": "love PCB"},
    ]
    gk = Gatekeeper(llm_client=llm, profile_store=profile_store, threshold=70, examples_provider=lambda: examples)
    result = await gk.evaluate(job_title="Firmware Intern", company="Acme", jd_text="4-month co-op.")
    prompt = llm.chat_json.call_args.kwargs["prompt"]
    assert "PCB Co-op @ Boards Inc: 88/100" in prompt and "love PCB" in prompt
    assert "this one" not in prompt  # the job being graded is never its own example
    assert "[anchor]" in prompt
    assert result.fit_score == 75  # a proper 0-100 score is kept as-is


def test_i_applied_manually_marks_skipped_job_submitted(tmp_path, monkeypatch) -> None:
    deps = _build_test_deps(tmp_path, monkeypatch)
    with deps["session_factory"]() as session:
        session.add_all([
            Job(url="https://www.linkedin.com/jobs/view/1", title="SW Intern", company="Rivian",
                status=JobStatus.SKIPPED.value),
            Job(url="https://x.test/done", title="Done", company="Z", status=JobStatus.SUBMITTED.value),
        ])
        session.commit()
        skipped_id = session.query(Job).filter_by(company="Rivian").one().id
        done_id = session.query(Job).filter_by(company="Z").one().id

    app = create_app(
        settings=deps["settings"],
        db_session_factory=deps["session_factory"],
        gatekeeper=deps["gatekeeper"],
        orchestrator=deps["orchestrator"],
        career_ops_bridge=deps["career_ops_bridge"],
        profile_store=deps["profile_store"],
        memory_store=deps["memory_store"],
        credential_store=deps["credential_store"],
        start_scheduler=False,
    )
    with TestClient(app) as client:
        resp = client.post(f"/api/auto-apply/{skipped_id}/mark-submitted")
        assert resp.status_code == 200, resp.text
        assert resp.json()["job"]["status"] == JobStatus.SUBMITTED.value
        assert resp.json()["captured_answers_count"] == 0
        assert client.post(f"/api/auto-apply/{done_id}/mark-submitted").status_code == 409


@pytest.mark.asyncio
async def test_screening_questions_read_back_and_updated_in_live_form(tmp_path) -> None:
    import functools
    import http.server
    import threading

    from playwright.async_api import async_playwright

    from app.services.auto_apply import BrowserManager
    from app.services.auto_apply.screening import apply_screening_answers, read_screening_answers
    from tests.test_tier1_and_guardrails import FIXTURES_DIR, _QuietHandler, _free_port, _ThreadingHTTPServer

    server = _ThreadingHTTPServer(("127.0.0.1", 0), functools.partial(_QuietHandler, directory=str(FIXTURES_DIR)))
    threading.Thread(target=server.serve_forever, daemon=True).start()
    url = f"http://127.0.0.1:{server.server_address[1]}/greenhouse_mock.html"
    manager = BrowserManager(cdp_port=_free_port(), user_data_dir=tmp_path / "bp", headless=True)
    try:
        async with manager.acquire_session() as cdp_url:
            async with async_playwright() as p:
                browser = await p.chromium.connect_over_cdp(cdp_url)
                page = await browser.contexts[0].new_page()
                await page.goto(url)
                await page.fill("#first_name", "Alex")
                await page.fill("#custom_motivation", "Because firmware is fun.")
                await browser.close()

            answers = await read_screening_answers(cdp_url, url)
            questions = [a["question"] for a in answers]
            assert "Why do you want to work on embedded firmware here?" in questions
            assert not any("First Name" in q for q in questions)  # profile fields aren't questions
            motivation = next(a for a in answers if a["question"].startswith("Why do you want"))
            assert motivation["answer"] == "Because firmware is fun." and motivation["source"] == "form"

            motivation["answer"] = "I love bring-up and bootloaders."
            applied = await apply_screening_answers(cdp_url, url, [motivation])
            assert applied == [motivation["question"]]
            again = await read_screening_answers(cdp_url, url)
            assert next(a for a in again if a["question"] == motivation["question"])["answer"] == (
                "I love bring-up and bootloaders."
            )
    finally:
        await manager.close()
        server.shutdown()


@pytest.mark.asyncio
async def test_fill_saves_the_forms_real_questions(tmp_path, monkeypatch) -> None:
    import json as _json

    from app.services.auto_apply import Tier1Result

    orch, sf, job_id, _calls = _orchestrator_env(
        tmp_path, monkeypatch, "https://boards.greenhouse.io/acme/jobs/1",
        Tier1Result(filled_count=5, reached_review_step=True, page_url="https://boards.greenhouse.io/acme/jobs/1"),
    )
    real = [{"question": "Why us?", "answer": "Bootloaders.", "source": "form", "field": {"id": "q1"}}]
    orch._read_screening_answers = AsyncMock(return_value=real)
    assert await orch.run_job(job_id, sf) == JobStatus.AWAITING_SUBMIT
    with sf() as session:
        assert _json.loads(session.get(Job, job_id).drafted_answers_json) == real

    orch._apply_screening_answers = AsyncMock(return_value=["Why us?"])
    edited = [{**real[0], "answer": "Bring-up work."}]
    assert await orch.update_screening_answers(job_id, sf, edited) == ["Why us?"]
    assert orch._apply_screening_answers.call_args.args[1] == "https://boards.greenhouse.io/acme/jobs/1"
    with sf() as session:
        assert _json.loads(session.get(Job, job_id).drafted_answers_json)[0]["answer"] == "Bring-up work."


def test_reject_button_and_low_user_grade_reject(tmp_path, monkeypatch) -> None:
    from app.main import _reject_low_user_grades

    deps = _build_test_deps(tmp_path, monkeypatch)
    sf = deps["session_factory"]
    with sf() as session:
        session.add_all([
            Job(url="https://x.test/a", title="A", company="A", status=JobStatus.READY_FOR_REVIEW.value),
            Job(url="https://x.test/b", title="B", company="B", status=JobStatus.AWAITING_SUBMIT.value),
            Job(url="https://x.test/c", title="C", company="C", status=JobStatus.SUBMITTED.value),
            Job(url="https://x.test/d", title="D", company="D", status=JobStatus.READY_FOR_REVIEW.value,
                user_fit_score=10, user_grade_note="needs a PhD"),
        ])
        session.commit()
        ids = {j.company: j.id for j in session.query(Job).all()}
        _reject_low_user_grades(session)
        d = session.get(Job, ids["D"])
        assert d.status == JobStatus.REJECTED.value and d.dealbreaker_reason == "You graded it 10/100: needs a PhD"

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
    with TestClient(app) as client:
        resp = client.post(f"/api/jobs/{ids['B']}/reject")
        assert resp.status_code == 200 and resp.json()["status"] == JobStatus.REJECTED.value
        assert resp.json()["dealbreaker_reason"] == "Rejected by you"
        assert client.post(f"/api/jobs/{ids['C']}/reject").status_code == 409  # already submitted
        resp = client.patch(f"/api/jobs/{ids['A']}", json={"user_fit_score": 30, "user_grade_note": "US only"})
        assert resp.json()["status"] == JobStatus.REJECTED.value
        assert resp.json()["dealbreaker_reason"] == "You graded it 30/100: US only"
