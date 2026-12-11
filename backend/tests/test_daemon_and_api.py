from __future__ import annotations

import asyncio
import json
from contextlib import asynccontextmanager
from datetime import timedelta
from pathlib import Path
from typing import Any
from unittest.mock import AsyncMock

import httpx
import keyring
import pandas as pd
import pytest
from fastapi.testclient import TestClient

from app.config import Settings
from app.db.models import DaemonState, Job, JobStatus
from app.db.session import init_db
from app.main import create_app
from app.services.auto_apply import AutoApplyOrchestrator, BrowserManager
from app.services.career_ops_bridge import CareerOpsBridge, ScannedPosting, TailoredPdfResult
from app.services.credential_store import CredentialStore
from app.services.daemon import AutopilotWorker, ScoutService, ScoutSummary
from app.services.gatekeeper import Gatekeeper, GatekeeperResult
from app.services.llm_client import OllamaClient
from app.services.memory_store import MemoryStore
from app.services.profile_store import CandidateProfile, ProfileStore


class _FakeBrowserManager(BrowserManager):
    def __init__(self, cdp_url: str = "http://127.0.0.1:9222") -> None:
        super().__init__(cdp_port=9222, headless=True)
        self._fake_cdp_url = cdp_url
        self.closed = False

    @asynccontextmanager
    async def acquire_session(self):
        yield self._fake_cdp_url

    async def close(self) -> None:
        self.closed = True


def _build_test_deps(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    db_path = tmp_path / "daemon_api_test.db"
    session_factory = init_db(db_path)

    resumes_dir = tmp_path / "resumes"
    resumes_dir.mkdir(parents=True, exist_ok=True)
    resume_pdf = resumes_dir / "Alex_Resume.pdf"
    resume_pdf.write_bytes(b"%PDF-1.4\n%%EOF\n")

    career_ops_dir = tmp_path / "career-ops"
    career_ops_dir.mkdir(parents=True, exist_ok=True)

    settings = Settings(
        sqlite_path=db_path,
        resumes_dir=resumes_dir,
        career_ops_dir=career_ops_dir,
    )

    profile_store = ProfileStore(
        profile_path=tmp_path / "profile.local.json",
        example_path=tmp_path / "profile.example.json",
        resumes_dir=resumes_dir,
    )
    profile_store.save(
        CandidateProfile(
            full_name="Alex Test",
            first_name="Alex",
            last_name="Test",
            email="candidate@example.com",
            default_resume_filename="Alex_Resume.pdf",
        )
    )

    memory_store = MemoryStore(session_factory)

    vault: dict[tuple[str, str], str] = {}
    monkeypatch.setattr(keyring, "set_password", lambda s, u, p: vault.__setitem__((s, u), p))
    monkeypatch.setattr(keyring, "get_password", lambda s, u: vault.get((s, u)))
    monkeypatch.setattr(keyring, "delete_password", lambda s, u: vault.pop((s, u), None))
    monkeypatch.delenv("ATS_DEFAULT_EMAIL", raising=False)
    monkeypatch.delenv("ATS_DEFAULT_PASSWORD", raising=False)
    credential_store = CredentialStore(env_file=tmp_path / "missing.env")

    llm_client = OllamaClient(settings=settings)
    gatekeeper = Gatekeeper(llm_client=llm_client, profile_store=profile_store, threshold=70)
    career_ops_bridge = CareerOpsBridge(
        settings=settings,
        llm_client=llm_client,
        profile_store=profile_store,
    )
    browser_manager = _FakeBrowserManager()
    orchestrator = AutoApplyOrchestrator(
        browser_manager=browser_manager,
        tier1_filler=AsyncMock(),
        tier2_runner=AsyncMock(),
        profile_store=profile_store,
        memory_store=memory_store,
        credential_store=credential_store,
        notifier=lambda _t, _m: None,
    )

    return {
        "settings": settings,
        "session_factory": session_factory,
        "profile_store": profile_store,
        "memory_store": memory_store,
        "credential_store": credential_store,
        "gatekeeper": gatekeeper,
        "career_ops_bridge": career_ops_bridge,
        "orchestrator": orchestrator,
        "browser_manager": browser_manager,
    }


def test_stage_url_canonicalizes_deduplicates_and_runs_gatekeeper(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    deps = _build_test_deps(tmp_path, monkeypatch)

    async def fake_unwrap(url: str, playwright_fallback=None) -> str:
        from app.services.url_utils import _canonicalize_url

        return _canonicalize_url(url)

    monkeypatch.setattr("app.api.jobs.unwrap_and_canonicalize", fake_unwrap)

    eval_calls: list[tuple[str, str]] = []

    async def fake_evaluate(job_title: str, company: str, jd_text: str) -> GatekeeperResult:
        eval_calls.append((job_title, company))
        return GatekeeperResult(
            decision="READY_FOR_REVIEW",
            term_months="4",
            term_unknown=False,
            fit_score=88,
            career_ops_tier=1,
            rubric=[{"section": "A", "name": "Core Firmware Fit", "score": 90, "notes": "Strong STM32"}],
            matched_keywords=["C", "STM32", "FreeRTOS"],
            missing_keywords=["Zephyr"],
            drafted_answers=[{"question": "Why embedded?", "answer": "Built bare-metal STM32 OTA."}],
        )

    monkeypatch.setattr(deps["gatekeeper"], "evaluate", fake_evaluate)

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
        first_resp = client.post(
            "/api/jobs/stage-url",
            json={
                "url": "https://boards.greenhouse.io/acme/jobs/4242?gh_src=linkedin",
                "title": "Firmware Engineering Intern",
                "company": "Acme Silicon",
                "jd_text": "4-month co-op working on STM32 FreeRTOS bare-metal C firmware.",
            },
        )
        assert first_resp.status_code == 200
        first_data = first_resp.json()
        assert first_data["url"] == "https://boards.greenhouse.io/acme/jobs/4242"
        assert first_data["ats_type"] == "greenhouse"
        assert first_data["status"] == JobStatus.READY_FOR_REVIEW.value
        # The grade went to the local training log; status/export endpoints answer.
        from app.services import training_data

        logged = training_data.read_jsonl("grades.jsonl")
        assert [r["job_id"] for r in logged] == [first_data["id"]]
        assert client.get("/api/training/status").json()["grades"]["goal"] == 400
        assert "folder" in client.post("/api/training/export").json()
        assert first_data["fit_score"] == 88
        assert first_data["deduplicated"] is False
        assert len(eval_calls) == 1

        dup_resp = client.post(
            "/api/jobs/stage-url",
            json={
                "url": "https://boards.greenhouse.io/acme/jobs/4242?utm_source=x&ref=abc",
                "title": "Firmware Engineering Intern",
                "company": "Acme Silicon",
                "jd_text": "Duplicate URL",
            },
        )
        assert dup_resp.status_code == 200
        dup_data = dup_resp.json()
        assert dup_data["id"] == first_data["id"]
        assert dup_data["deduplicated"] is True
        assert len(eval_calls) == 1

        list_resp = client.get("/api/jobs", params={"status": "READY_FOR_REVIEW"})
        assert list_resp.status_code == 200
        assert len(list_resp.json()) == 1

        # Verify manual PATCH update & invalid transition rejection
        patch_ok = client.patch(
            f"/api/jobs/{first_data['id']}",
            json={
                "notes": "Priority target",
                "drafted_answers": [{"question": "Q1", "answer": "A1"}],
            },
        )
        assert patch_ok.status_code == 200
        assert patch_ok.json()["notes"] == "Priority target"
        assert patch_ok.json()["drafted_answers"] == [{"question": "Q1", "answer": "A1"}]

        patch_bad = client.patch(
            f"/api/jobs/{first_data['id']}",
            json={"status": JobStatus.SUBMITTED.value},
        )
        assert patch_bad.status_code == 409

        # TERM_UNKNOWN stays in SCOUTED, and manual PATCH can promote it to READY_FOR_REVIEW
        async def fake_eval_unknown(job_title: str, company: str, jd_text: str) -> GatekeeperResult:
            return GatekeeperResult(
                decision="SCOUTED",
                term_months="unknown",
                term_unknown=True,
                fit_score=82,
                career_ops_tier=2,
            )

        monkeypatch.setattr(deps["gatekeeper"], "evaluate", fake_eval_unknown)
        unknown_resp = client.post(
            "/api/jobs/stage-url",
            json={
                "url": "https://jobs.lever.co/acme/9999",
                "title": "Embedded Intern",
                "company": "Acme Silicon",
                "jd_text": "STM32 firmware role, duration flexible.",
            },
        )
        assert unknown_resp.status_code == 200
        unknown_job = unknown_resp.json()
        assert unknown_job["status"] == JobStatus.SCOUTED.value
        assert unknown_job["term_unknown"] is True

        promote_resp = client.patch(
            f"/api/jobs/{unknown_job['id']}",
            json={"status": JobStatus.READY_FOR_REVIEW.value},
        )
        assert promote_resp.status_code == 200
        assert promote_resp.json()["status"] == JobStatus.READY_FOR_REVIEW.value


@pytest.mark.asyncio
async def test_vram_batch_order_finishes_all_qwen4_scoring_before_browser_fill(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    deps = _build_test_deps(tmp_path, monkeypatch)
    session_factory = deps["session_factory"]

    with session_factory() as session:
        jobs = [
            Job(
                url="https://boards.greenhouse.io/acme/jobs/1",
                title="Firmware Intern 1",
                company="Acme",
                ats_type="greenhouse",
                description="4-month STM32 C firmware co-op.",
                status=JobStatus.SCOUTED.value,
            ),
            Job(
                url="https://boards.greenhouse.io/acme/jobs/2",
                title="Firmware Intern 2",
                company="Acme",
                ats_type="greenhouse",
                description="4-month RTOS C++ co-op.",
                status=JobStatus.SCOUTED.value,
            ),
            Job(
                url="https://boards.greenhouse.io/acme/jobs/3",
                title="Defense Systems Intern",
                company="Lockheed Martin",
                ats_type="generic",
                description="Missile defense systems program.",
                status=JobStatus.SCOUTED.value,
            ),
        ]
        session.add_all(jobs)
        session.commit()
        for j in jobs:
            session.refresh(j)
        job_ids = [j.id for j in jobs]

    call_log: list[str] = []

    async def fake_evaluate(job_title: str, company: str, jd_text: str) -> GatekeeperResult:
        call_log.append(f"qwen4_start:{job_title}")
        await asyncio.sleep(0)
        call_log.append(f"qwen4_end:{job_title}")
        if "Lockheed" in company:
            return GatekeeperResult(
                decision="REJECTED",
                term_months="unknown",
                fit_score=0,
                career_ops_tier=5,
                reject_reason="Defense contractor",
            )
        score = 92 if "2" in job_title else 76
        return GatekeeperResult(
            decision="READY_FOR_REVIEW",
            term_months="4",
            term_unknown=False,
            fit_score=score,
            career_ops_tier=1 if score >= 85 else 2,
            matched_keywords=["C", "STM32"],
        )

    async def fake_run_job(job_id: int, db_factory) -> JobStatus:
        call_log.append(f"browser_fill:{job_id}")
        with db_factory() as session:
            job = session.get(Job, job_id)
            assert job is not None
            job.transition_to(JobStatus.FILLING)
            job.transition_to(JobStatus.AWAITING_SUBMIT)
            session.commit()
        return JobStatus.AWAITING_SUBMIT

    monkeypatch.setattr(deps["gatekeeper"], "evaluate", fake_evaluate)
    monkeypatch.setattr(deps["orchestrator"], "run_job", fake_run_job)

    worker = AutopilotWorker(
        db_session_factory=session_factory,
        gatekeeper=deps["gatekeeper"],
        orchestrator=deps["orchestrator"],
    )

    # 1. AFK mode: evaluates all 3 via Qwen4 and dispatches 0 browser fills
    afk_summary = await worker.run_batch_and_dispatch(live_mode=False)
    assert afk_summary["evaluated"] == 3
    assert afk_summary["dispatched_job_id"] is None
    assert not any(entry.startswith("browser_fill:") for entry in call_log)

    # Reset jobs 1 & 2 back to SCOUTED (unevaluated) to test Live mode VRAM batch ordering
    call_log.clear()
    with session_factory() as session:
        for idx, jid in enumerate(job_ids):
            job = session.get(Job, jid)
            assert job is not None
            job.status = JobStatus.SCOUTED.value
            job.fit_score = None
            job.dealbreaker_reason = None
        session.commit()

    # 2. Live mode: ALL 3 Qwen4 scoring calls MUST finish BEFORE the first browser_fill starts
    live_summary = await worker.run_batch_and_dispatch(live_mode=True)
    assert live_summary["evaluated"] == 3
    # Highest-fit job (#2, score 92) should be dispatched
    assert live_summary["dispatched_job_id"] == job_ids[1]

    qwen_end_indices = [i for i, item in enumerate(call_log) if item.startswith("qwen4_end:")]
    browser_indices = [i for i, item in enumerate(call_log) if item.startswith("browser_fill:")]
    assert len(qwen_end_indices) == 3
    assert len(browser_indices) == 1
    assert max(qwen_end_indices) < min(browser_indices)

    # 3. Calling run_batch_and_dispatch again while job #2 is AWAITING_SUBMIT must NOT dispatch another fill
    with session_factory() as session:
        extra = Job(
            url="https://boards.greenhouse.io/acme/jobs/4",
            title="Firmware Intern 4",
            company="Acme",
            ats_type="greenhouse",
            description="4-month firmware co-op.",
            status=JobStatus.SCOUTED.value,
        )
        session.add(extra)
        session.commit()

    call_log.clear()
    blocked_summary = await worker.run_batch_and_dispatch(live_mode=True)
    assert blocked_summary["evaluated"] == 1
    assert blocked_summary["dispatched_job_id"] is None
    assert not any(entry.startswith("browser_fill:") for entry in call_log)


def test_mark_submitted_triggers_dom_readback_and_one_way_ledger_export(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    deps = _build_test_deps(tmp_path, monkeypatch)
    session_factory = deps["session_factory"]
    memory_store: MemoryStore = deps["memory_store"]

    with session_factory() as session:
        job = Job(
            url="https://boards.greenhouse.io/nvidia/jobs/9001",
            title="Firmware Engineering Intern",
            company="NVIDIA",
            location="Toronto, ON",
            ats_type="greenhouse",
            fit_score=91,
            status=JobStatus.AWAITING_SUBMIT.value,
        )
        session.add(job)
        session.commit()
        session.refresh(job)
        job_id = job.id

    async def fake_capture_interventions(
        cdp_url: str,
        job_url_prefix: str,
        memory_store: MemoryStore,
        ats_scope: str,
        on_field=None,
        **_kw,
    ):
        entry = memory_store.record_answer(
            question_text="Are you enrolled in an accredited university co-op program?",
            field_type="select",
            answer="Yes, 4-month and 8-month terms available",
            ats_scope=ats_scope,
        )
        return [entry]

    monkeypatch.setattr("app.api.auto_apply.capture_user_interventions", fake_capture_interventions)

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
        resp = client.post(f"/api/auto-apply/{job_id}/mark-submitted")
        assert resp.status_code == 200
        payload = resp.json()
        assert payload["job"]["status"] == JobStatus.SUBMITTED.value
        assert payload["captured_answers_count"] == 1

    # Verify learned answer persisted in SQLite
    recalled = memory_store.lookup_best(
        "Are you enrolled in an accredited university co-op program?",
        ats_scope="greenhouse",
    )
    assert recalled == "Yes, 4-month and 8-month terms available"

    # Verify one-way export wrote career-ops/applications.md
    ledger_path = deps["settings"].career_ops_dir / "applications.md"
    assert ledger_path.is_file()
    ledger_text = ledger_path.read_text(encoding="utf-8")
    assert "NVIDIA" in ledger_text
    assert "Firmware Engineering Intern" in ledger_text
    assert JobStatus.SUBMITTED.value in ledger_text


def test_credentials_endpoint_never_returns_stored_passwords(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    deps = _build_test_deps(tmp_path, monkeypatch)
    secret_pw = "SuperSecret-Workday-Pass!9981"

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
        put_resp = client.put(
            "/api/credentials",
            json={
                "scope": "nvidia.wd5.myworkdayjobs.com",
                "email": "alex@example.com",
                "password": secret_pw,
            },
        )
        assert put_resp.status_code == 200
        assert secret_pw not in put_resp.text
        assert "password" not in put_resp.json()
        assert put_resp.json() == {
            "scope": "nvidia.wd5.myworkdayjobs.com",
            "configured": True,
            "email": "alex@example.com",
        }

        get_resp = client.get("/api/credentials")
        assert get_resp.status_code == 200
        assert secret_pw not in get_resp.text
        rows = get_resp.json()
        assert rows == [
            {
                "scope": "nvidia.wd5.myworkdayjobs.com",
                "configured": True,
                "email": "alex@example.com",
            }
        ]
        for row in rows:
            assert set(row.keys()) == {"scope", "configured", "email"}

    assert deps["credential_store"].get_credentials("nvidia.wd5.myworkdayjobs.com") == (
        "alex@example.com",
        secret_pw,
    )


def test_profile_and_learned_answers_crud(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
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

    with TestClient(app) as client:
        get_prof = client.get("/api/profile")
        assert get_prof.status_code == 200
        prof_data = get_prof.json()
        prof_data["university"] = "McMaster University"
        put_prof = client.put("/api/profile", json=prof_data)
        assert put_prof.status_code == 200
        assert put_prof.json()["university"] == "McMaster University"

        post_ans = client.post(
            "/api/learned-answers",
            json={
                "question_text": "Do you require J-1 sponsorship in the US?",
                "field_type": "radio",
                "answer": "Yes",
                "ats_scope": "workday",
            },
        )
        assert post_ans.status_code == 200
        ans_id = post_ans.json()["id"]

        list_ans = client.get("/api/learned-answers")
        assert list_ans.status_code == 200
        assert len(list_ans.json()) == 1

        del_ans = client.delete(f"/api/learned-answers/{ans_id}")
        assert del_ans.status_code == 200
        assert client.get("/api/learned-answers").json() == []


def test_daemon_status_toggle_scan_now_and_scheduler_config(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    deps = _build_test_deps(tmp_path, monkeypatch)

    mock_scout = ScoutService(
        db_session_factory=deps["session_factory"],
        career_ops_bridge=deps["career_ops_bridge"],
    )
    scout_calls: list[bool] = []

    async def fake_run_cycle(enable_jobspy: bool = False) -> ScoutSummary:
        scout_calls.append(enable_jobspy)
        return ScoutSummary(discovered=2, inserted=1, duplicates=1, errors=[])

    monkeypatch.setattr(mock_scout, "run_cycle", fake_run_cycle)

    mock_worker = AutopilotWorker(
        db_session_factory=deps["session_factory"],
        gatekeeper=deps["gatekeeper"],
        orchestrator=deps["orchestrator"],
    )
    worker_calls: list[bool | None] = []

    async def fake_batch(live_mode: bool | None = None) -> dict[str, Any]:
        worker_calls.append(live_mode)
        return {"evaluated": 1, "promoted": 1, "rejected": 0, "kept_scouted": 0, "dispatched_job_id": None}

    monkeypatch.setattr(mock_worker, "run_batch_and_dispatch", fake_batch)

    app = create_app(
        settings=deps["settings"],
        db_session_factory=deps["session_factory"],
        gatekeeper=deps["gatekeeper"],
        orchestrator=deps["orchestrator"],
        career_ops_bridge=deps["career_ops_bridge"],
        profile_store=deps["profile_store"],
        memory_store=deps["memory_store"],
        credential_store=deps["credential_store"],
        scout_service=mock_scout,
        worker=mock_worker,
        start_scheduler=True,
    )

    with TestClient(app) as client:
        # Verify APScheduler 45m + jitter=600 + misfire_grace_time=300
        jobs = app.state.scheduler.get_jobs()
        assert len(jobs) == 1
        scout_job = jobs[0]
        assert scout_job.trigger.interval == timedelta(minutes=45)
        assert scout_job.trigger.jitter == 600
        assert scout_job.misfire_grace_time == 300

        status_resp = client.get("/api/daemon/status")
        assert status_resp.status_code == 200
        assert status_resp.json()["autopilot_enabled"] is False
        assert status_resp.json()["live_mode"] is False
        assert status_resp.json()["jobspy_enabled"] is True  # JobSpy defaults ON
        assert status_resp.json()["scheduler_running"] is True

        toggle_resp = client.post(
            "/api/daemon/toggle",
            json={"autopilot_enabled": True, "live_mode": True, "jobspy_enabled": True},
        )
        assert toggle_resp.status_code == 200
        toggled = toggle_resp.json()
        assert toggled["autopilot_enabled"] is True
        assert toggled["live_mode"] is True
        assert toggled["mode"] == "live"
        assert toggled["jobspy_enabled"] is True

        # Verify persisted in SQLite DaemonState
        with deps["session_factory"]() as session:
            db_state = session.get(DaemonState, 1)
            assert db_state is not None
            assert db_state.enabled is True
            assert db_state.mode == "live"

        scan_resp = client.post("/api/daemon/scan-now?wait=true")
        assert scan_resp.status_code == 200
        scan_data = scan_resp.json()
        assert scan_data["scout"]["inserted"] == 1
        assert scout_calls == [True]
        assert worker_calls == [True]


@pytest.mark.asyncio
async def test_scout_service_deduplicates_and_isolates_jobspy(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    deps = _build_test_deps(tmp_path, monkeypatch)

    async def fake_run_scan(timeout_seconds: float = 120.0):
        return [
            ScannedPosting(
                title="Firmware Intern",
                company="NVIDIA",
                url="https://nvidia.wd5.myworkdayjobs.com/NVIDIAExternalCareerSite/job/123?utm_source=scan",
                location="Toronto, ON",
                source="career-ops",
            ),
            ScannedPosting(
                title="Firmware Intern Duplicate",
                company="NVIDIA",
                url="https://nvidia.wd5.myworkdayjobs.com/NVIDIAExternalCareerSite/job/123?ref=dup",
                location="Toronto, ON",
                source="career-ops",
            ),
        ]

    monkeypatch.setattr(deps["career_ops_bridge"], "run_scan", fake_run_scan)

    async def fake_unwrap(url: str, playwright_fallback=None) -> str:
        from app.services.url_utils import _canonicalize_url

        return _canonicalize_url(url)

    monkeypatch.setattr("app.services.daemon.scout.unwrap_and_canonicalize", fake_unwrap)

    def handler(request: httpx.Request) -> httpx.Response:
        if "boards-api.greenhouse.io" in str(request.url):
            return httpx.Response(
                200,
                json={
                    "jobs": [
                        {
                            "title": "Embedded Co-op",
                            "absolute_url": "https://boards.greenhouse.io/acme/jobs/77?gh_src=api",
                            "location": {"name": "Waterloo, ON"},
                            "content": "STM32 firmware role",
                        }
                    ]
                },
            )
        return httpx.Response(404)

    transport = httpx.MockTransport(handler)
    jobspy_calls: list[dict[str, Any]] = []

    def fake_jobspy(**kwargs):
        jobspy_calls.append(kwargs)
        return pd.DataFrame(
            [
                {
                    "job_url": "https://jobs.lever.co/rivian/999?utm_medium=indeed",
                    "job_url_direct": float("nan"),
                    "title": "Battery Firmware Intern",
                    "company": "Rivian",
                    "location": "Remote",
                    "description": "4-month BMS firmware internship",
                    "site": "indeed",
                },
                {
                    "job_url": float("nan"),
                    "job_url_direct": "https://boards.greenhouse.io/tenstorrent/jobs/888?utm_source=linkedin",
                    "title": "Silicon Validation Co-op",
                    "company": "Tenstorrent",
                    "location": "Toronto, ON",
                    "description": "4-month post-silicon bring-up",
                    "site": "linkedin",
                },
            ]
        )

    scout = ScoutService(
        db_session_factory=deps["session_factory"],
        career_ops_bridge=deps["career_ops_bridge"],
        greenhouse_boards=["acme"],
        http_client_factory=lambda: httpx.AsyncClient(transport=transport, timeout=5.0),
        jobspy_runner=fake_jobspy,
        jobspy_searches=[{"term": "firmware intern", "location": "Canada"}],
        jobspy_pause_s=0,
    )

    # Without JobSpy enabled
    summary_off = await scout.run_cycle(enable_jobspy=False)
    assert summary_off.discovered == 3
    assert summary_off.inserted == 2
    assert summary_off.duplicates == 1
    assert jobspy_calls == []

    # With JobSpy enabled (verifies NaN job_url still preserves valid job_url_direct)
    summary_on = await scout.run_cycle(enable_jobspy=True)
    assert len(jobspy_calls) == 1
    assert summary_on.discovered == 5
    assert summary_on.inserted == 2
    assert summary_on.duplicates == 3


def test_auto_apply_endpoints_generate_pdf_and_sse_events(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    deps = _build_test_deps(tmp_path, monkeypatch)
    session_factory = deps["session_factory"]

    with session_factory() as session:
        job = Job(
            url="https://boards.greenhouse.io/acme/jobs/555",
            title="Firmware Intern",
            company="Acme",
            ats_type="greenhouse",
            description="4-month bare-metal STM32 co-op.",
            status=JobStatus.READY_FOR_REVIEW.value,
        )
        session.add(job)
        session.commit()
        session.refresh(job)
        job_id = job.id

    tailored_pdf = deps["settings"].career_ops_dir / "output" / f"cv-{job_id}-Acme.pdf"
    tailored_pdf.parent.mkdir(parents=True, exist_ok=True)
    tailored_pdf.write_bytes(b"%PDF-1.4\n%%EOF\n")

    async def fake_gen_pdf(job_id: int | str, company: str, jd_text: str, timeout_seconds: float = 120.0):
        return TailoredPdfResult(
            pdf_path=tailored_pdf,
            used_fallback=False,
            fact_check_passed=True,
            diff_report=None,
        )

    monkeypatch.setattr(deps["career_ops_bridge"], "generate_tailored_pdf", fake_gen_pdf)

    async def fake_run_job(jid: int, db_factory) -> JobStatus:
        with db_factory() as session:
            j = session.get(Job, jid)
            assert j is not None
            j.transition_to(JobStatus.FILLING)
            j.transition_to(JobStatus.NEEDS_HUMAN_AUTH)
            session.commit()
        return JobStatus.NEEDS_HUMAN_AUTH

    async def fake_resume_job(jid: int, db_factory) -> JobStatus:
        with db_factory() as session:
            j = session.get(Job, jid)
            assert j is not None
            j.transition_to(JobStatus.FILLING)
            j.transition_to(JobStatus.AWAITING_SUBMIT)
            session.commit()
        return JobStatus.AWAITING_SUBMIT

    monkeypatch.setattr(deps["orchestrator"], "run_job", fake_run_job)
    monkeypatch.setattr(deps["orchestrator"], "resume_job", fake_resume_job)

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
        # 1. Selecting a resume via PATCH stores relative path resolvable by ProfileStore
        patch_resume = client.patch(
            f"/api/jobs/{job_id}",
            json={"resume_path": "Alex_Resume.pdf"},
        )
        assert patch_resume.status_code == 200
        assert patch_resume.json()["resume_path"] == "Alex_Resume.pdf"
        assert deps["profile_store"].resolve_resume_path(
            patch_resume.json()["resume_path"]
        ) == (deps["settings"].resumes_dir / "Alex_Resume.pdf").resolve()

        # 2. Generating a tailored PDF copies it into resumes_dir/tailored and stores relative path
        pdf_resp = client.post(f"/api/jobs/{job_id}/generate-pdf")
        assert pdf_resp.status_code == 200
        assert pdf_resp.json()["fact_check_passed"] is True
        expected_rel = f"tailored/cv-{job_id}-Acme.pdf"
        assert pdf_resp.json()["resume_path"] == expected_rel
        stored_resume_path = client.get(f"/api/jobs/{job_id}").json()["resume_path"]
        assert stored_resume_path == expected_rel
        resolved_tailored = deps["profile_store"].resolve_resume_path(stored_resume_path)
        assert resolved_tailored == (
            deps["settings"].resumes_dir / "tailored" / f"cv-{job_id}-Acme.pdf"
        ).resolve()
        assert resolved_tailored.is_file()

        # 3. Selecting an absolute tailored PDF inside career-ops/output via PATCH also normalizes to relative
        patch_abs = client.patch(
            f"/api/jobs/{job_id}",
            json={"resume_path": str(tailored_pdf)},
        )
        assert patch_abs.status_code == 200
        assert patch_abs.json()["resume_path"] == expected_rel
        assert deps["profile_store"].resolve_resume_path(
            patch_abs.json()["resume_path"]
        ).is_file()

        run_resp = client.post(f"/api/auto-apply/{job_id}")
        assert run_resp.status_code == 200
        assert run_resp.json()["status"] == JobStatus.NEEDS_HUMAN_AUTH.value

        resume_resp = client.post(f"/api/auto-apply/{job_id}/resume")
        assert resume_resp.status_code == 200
        assert resume_resp.json()["status"] == JobStatus.AWAITING_SUBMIT.value

        # Verify CORS header for http://localhost:3000
        cors_resp = client.get("/api/health", headers={"Origin": "http://localhost:3000"})
        assert cors_resp.status_code == 200
        assert cors_resp.headers.get("access-control-allow-origin") == "http://localhost:3000"


@pytest.mark.asyncio
async def test_auto_apply_sse_events_streams_redacted_events(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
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

    disconnect_event = asyncio.Event()
    received_headers: dict[str, str] = {}
    received_status: list[int] = []
    received_chunks: list[str] = []

    async def receive():
        await disconnect_event.wait()
        return {"type": "http.disconnect"}

    async def send(message: dict[str, Any]):
        if message["type"] == "http.response.start":
            received_status.append(message["status"])
            for k, v in message.get("headers", []):
                received_headers[k.decode("latin1").lower()] = v.decode("latin1")
        elif message["type"] == "http.response.body":
            body = message.get("body", b"").decode("utf-8")
            if body:
                received_chunks.append(body)
                if "data: " in body:
                    disconnect_event.set()

    async def _emit_soon():
        while not deps["orchestrator"]._subscribers:
            await asyncio.sleep(0.01)
        await deps["orchestrator"]._emit_event(
            job_id=77,
            stage="tier1_start",
            status=JobStatus.FILLING.value,
            message="Filling form with secret-pw-123",
            secrets=["secret-pw-123"],
        )

    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "http_version": "1.1",
        "method": "GET",
        "scheme": "http",
        "path": "/api/auto-apply/events",
        "raw_path": b"/api/auto-apply/events",
        "query_string": b"",
        "headers": [],
        "client": ("127.0.0.1", 12345),
        "server": ("testserver", 80),
    }

    emitter_task = asyncio.create_task(_emit_soon())
    try:
        await asyncio.wait_for(app(scope, receive, send), timeout=3.0)
    finally:
        await emitter_task

    assert received_status == [200]
    assert received_headers["content-type"].startswith("text/event-stream")
    data_line = next(line for chunk in received_chunks for line in chunk.splitlines() if line.startswith("data: "))
    payload = json.loads(data_line[len("data: "):])
    assert payload["job_id"] == 77
    assert payload["stage"] == "tier1_start"
    assert "secret-pw-123" not in payload["message"]
    assert "[REDACTED]" in payload["message"]
    assert len(deps["orchestrator"]._subscribers) == 0


def test_worker_and_scan_now_handle_orchestrator_exception_gracefully(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    deps = _build_test_deps(tmp_path, monkeypatch)
    session_factory = deps["session_factory"]

    with session_factory() as session:
        job = Job(
            url="https://boards.greenhouse.io/acme/jobs/7001",
            title="Firmware Intern",
            company="Acme",
            ats_type="greenhouse",
            fit_score=90,
            status=JobStatus.READY_FOR_REVIEW.value,
        )
        session.add(job)
        session.commit()
        session.refresh(job)
        job_id = job.id

    async def fake_run_scan(timeout_seconds: float = 120.0):
        return []

    monkeypatch.setattr(deps["career_ops_bridge"], "run_scan", fake_run_scan)

    async def failing_run_job(jid: int, db_factory) -> JobStatus:
        raise RuntimeError("CDP connection failed")

    monkeypatch.setattr(deps["orchestrator"], "run_job", failing_run_job)

    app = create_app(
        settings=deps["settings"],
        db_session_factory=session_factory,
        gatekeeper=deps["gatekeeper"],
        orchestrator=deps["orchestrator"],
        career_ops_bridge=deps["career_ops_bridge"],
        profile_store=deps["profile_store"],
        memory_store=deps["memory_store"],
        credential_store=deps["credential_store"],
        start_scheduler=False,
    )

    with TestClient(app) as client:
        toggle_resp = client.post(
            "/api/daemon/toggle",
            json={"autopilot_enabled": True, "live_mode": True},
        )
        assert toggle_resp.status_code == 200

        scan_resp = client.post("/api/daemon/scan-now?wait=true")
        assert scan_resp.status_code == 200
        body = scan_resp.json()
        assert body["worker"]["dispatched_job_id"] == job_id
        assert body["worker"]["dispatch_status"] == "error"
        assert body["worker"]["dispatch_error"] == "CDP connection failed"

        status_resp = client.get("/api/daemon/status")
        assert status_resp.status_code == 200
        status_data = status_resp.json()
        assert status_data["current_job_id"] is None
        assert status_data["last_scout_at"] is not None


@pytest.mark.asyncio
async def test_regrade_job_rescores_and_unrejects(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    deps = _build_test_deps(tmp_path, monkeypatch)
    session_factory = deps["session_factory"]
    with session_factory() as session:
        job = Job(
            url="https://example.test/jobs/aptiv",
            title="Engineering Intern",
            company="Aptiv",
            description="RTOS, embedded, C/C++.",
            status=JobStatus.REJECTED.value,
            fit_score=40,
        )
        session.add(job)
        session.commit()
        job_id = job.id

    async def fake_evaluate(job_title: str, company: str, jd_text: str) -> GatekeeperResult:
        return GatekeeperResult(
            decision="READY_FOR_REVIEW", term_months="4", fit_score=91, career_ops_tier=1
        )

    monkeypatch.setattr(deps["gatekeeper"], "evaluate", fake_evaluate)
    worker = AutopilotWorker(
        db_session_factory=session_factory,
        gatekeeper=deps["gatekeeper"],
        orchestrator=deps["orchestrator"],
    )
    out = await worker.regrade_job(job_id)
    assert out["fit_score"] == 91
    with session_factory() as session:
        assert session.get(Job, job_id).status == JobStatus.READY_FOR_REVIEW.value
