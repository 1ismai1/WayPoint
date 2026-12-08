from __future__ import annotations

import asyncio
from email.message import EmailMessage
from pathlib import Path
from unittest.mock import MagicMock

import pytest
from fastapi.testclient import TestClient

from app.db.models import Job, JobStatus
from app.db.session import init_db
from app.main import create_app
from app.services.auto_apply.choice_answers import job_country, match_option
from app.services.auto_apply.guardrails import is_submit_control
from app.services.auto_apply.orchestrator import AutoApplyOrchestrator
from app.services.auto_apply.tier1_playwright import _is_non_resume_file_slot
from app.services.credential_store import CredentialStore
from app.services.inbox_verifier import _FOLDERS, extract_verification
from app.services.memory_store import MemoryStore
from app.services.profile_store import CandidateProfile, ProfileStore
from app.services.telemetry import TelemetryBus
from app.services.url_utils import assert_safe_url


def test_profile_store_enforces_pdf_and_cloud_redaction(tmp_path: Path):
    resumes_dir = tmp_path / "resumes"
    resumes_dir.mkdir()
    (resumes_dir / "login.txt").write_text("user\npass", encoding="utf-8")
    (resumes_dir / "fake.pdf").write_bytes(b"NOT_A_PDF")
    good_pdf = resumes_dir / "Good_Resume.pdf"
    good_pdf.write_bytes(b"%PDF-1.4 valid content")

    store = ProfileStore(profile_path=tmp_path / "profile.json", resumes_dir=resumes_dir)

    with pytest.raises(ValueError, match="only .pdf"):
        store.resolve_resume_path("login.txt")
    with pytest.raises(ValueError, match="%PDF-"):
        store.resolve_resume_path("fake.pdf")

    assert store.resolve_resume_path("Good_Resume.pdf") == good_pdf.resolve()
    assert store.list_resumes() == ["Good_Resume.pdf"]

    profile = CandidateProfile(
        email="private@example.com",
        phone="555-123-4567",
        address="123 Secret St",
        postal_code="N2L 3G1",
        gender="Male",
        default_resume_filename="Missing_Resume.pdf",
    )
    store.save(profile)
    with pytest.raises(FileNotFoundError):
        store.resolve_resume_path(None)

    cloud_ctx = store.to_cloud_llm_context()
    for hidden in ("email", "phone", "address", "postal_code", "gender", "eeo_disclosures"):
        assert hidden not in cloud_ctx
    assert "major" in cloud_ctx
    assert "core_stack" in cloud_ctx


def test_inbox_verifier_blocks_spam_and_untrusted_sender_links():
    assert all("spam" not in f.lower() for f in _FOLDERS)

    phish = EmailMessage()
    phish["From"] = "noreply@evil-domain.example"
    phish["Subject"] = "NVIDIA — Verify your application"
    phish.set_content("Verify now: https://evil-domain.example/verify?token=1")
    phish.add_alternative(
        '<a href="https://evil-domain.example/verify?token=1">Verify</a>',
        subtype="html",
    )
    assert extract_verification(phish, "nvidia.wd5.myworkdayjobs.com", company="NVIDIA") is None


def test_url_utils_blocks_metadata_ip():
    with pytest.raises(ValueError, match="link-local/metadata"):
        assert_safe_url("http://169.254.169.254/latest/meta-data/")
    assert assert_safe_url("http://127.0.0.1:9222/json") == "http://127.0.0.1:9222/json"


def test_choice_answers_word_boundary_and_us_cities():
    assert match_option(["Yes", "No"], "Not sure") is None
    assert match_option(["Female", "Non-binary"], "Male") is None
    assert match_option(["United States (+1)", "Canada (+1)"], "Canada") == "Canada (+1)"
    assert match_option(["Yes", "No"], "No") == "No"

    assert job_country("San Francisco") == "US"
    assert job_country("Seattle") == "US"
    assert job_country("Remote") is None


def test_submit_guardrails_include_french_and_confirm_apply():
    assert is_submit_control("Soumettre")
    assert is_submit_control("Confirm & Apply")
    assert not is_submit_control("Next")


def test_non_resume_file_slots_skipped():
    assert _is_non_resume_file_slot("Cover Letter Upload") is True
    assert _is_non_resume_file_slot("Official Transcript") is True
    assert _is_non_resume_file_slot("Resume / CV") is False


def test_memory_store_no_cross_company_leak(tmp_path: Path):
    SessionLocal = init_db(tmp_path / "mem.db")
    memory = MemoryStore(SessionLocal)
    memory.record_answer(
        question_text="Why do you want to work here?",
        field_type="textarea",
        answer="Because Company A builds GPUs",
        ats_scope="companya.wd5.myworkdayjobs.com",
    )
    assert (
        memory.lookup_best("Why do you want to work here?", ats_scope="companyb.wd5.myworkdayjobs.com")
        is None
    )


def test_credential_store_exact_and_delete(monkeypatch: pytest.MonkeyPatch):
    vault: dict[tuple[str, str], str] = {}
    monkeypatch.setattr("keyring.set_password", lambda s, u, p: vault.__setitem__((s, u), p))
    monkeypatch.setattr("keyring.get_password", lambda s, u: vault.get((s, u)))
    monkeypatch.setattr("keyring.delete_password", lambda s, u: vault.pop((s, u), None))

    store = CredentialStore(service="test_svc", env_file=None)
    store.set_credentials("everything", "me@example.com", "pw1")
    assert store.get_exact_credentials("gemini") is None
    store.set_credentials("gemini", "api", "secret-key")
    assert store.get_exact_credentials("gemini") == ("api", "secret-key")
    assert store.delete_credentials("gemini") is True
    assert store.get_exact_credentials("gemini") is None


@pytest.mark.asyncio
async def test_orchestrator_cancellation_reverts_filling_and_guards_active_id(tmp_path: Path):
    SessionLocal = init_db(tmp_path / "orch.db")
    with SessionLocal() as session:
        job = Job(
            url="https://boards.greenhouse.io/acme/jobs/1",
            title="Firmware Intern",
            company="Acme",
            status=JobStatus.FILLING.value,
        )
        session.add(job)
        session.commit()
        job_id = job.id

    orch = AutoApplyOrchestrator(
        browser_manager=MagicMock(),
        tier1_filler=MagicMock(),
        tier2_runner=MagicMock(),
        profile_store=ProfileStore(profile_path=tmp_path / "p.json", resumes_dir=tmp_path),
        memory_store=MemoryStore(SessionLocal),
    )

    async def _hang():
        await asyncio.sleep(10)

    outer = asyncio.create_task(orch._run_stoppable(job_id, SessionLocal, _hang()))
    await asyncio.sleep(0.05)
    outer.cancel()
    with pytest.raises(asyncio.CancelledError):
        await outer

    with SessionLocal() as session:
        reloaded = session.get(Job, job_id)
        assert reloaded is not None
        assert reloaded.status == JobStatus.READY_FOR_REVIEW.value

    orch._active_job_ids.add(job_id)
    with pytest.raises(ValueError, match="already running"):
        await orch.run_job(job_id, SessionLocal)
    assert job_id in orch._active_job_ids


def test_telemetry_bus_eta_stall_and_api_endpoints(tmp_path: Path):
    bus = TelemetryBus()
    bus.start_grading(15, model="qwen4:35b-a3b")
    for i in range(1, 11):
        bus.record_grade_tick(i, 15, 15.0, job_id=i, company="Acme", score=88, decision="READY_FOR_REVIEW")
    snap = bus.snapshot()
    assert snap["grading"]["done"] == 10
    assert snap["grading"]["total"] == 15
    assert snap["grading"]["avg_s_per_job"] == 15.0
    assert snap["grading"]["eta_seconds"] == 75

    bus.update_fill(running=True, job_id=1, stage="tier1_start", current_selector="#degree")
    bus._fill_progress_mono -= 25.0
    assert bus.check_stall(threshold_s=20.0) is True
    assert bus.snapshot()["fill"]["stalled"] is True

    app = create_app(db_session_factory=init_db(tmp_path / "api.db"), start_scheduler=False)
    with TestClient(app) as client:
        resp = client.get("/api/telemetry/snapshot")
        assert resp.status_code == 200
        body = resp.json()
        assert "phase" in body and "grading" in body and "gemini" in body
        resumes_resp = client.get("/api/profile/resumes")
        assert resumes_resp.status_code == 200
        assert "resumes" in resumes_resp.json()
