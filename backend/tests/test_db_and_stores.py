import json
from pathlib import Path

import keyring
import pytest
from sqlalchemy import text

from app.db.models import DaemonState, Job, JobStatus, LearnedAnswer
from app.db.session import init_db
from app.services.credential_store import CredentialStore
from app.services.memory_store import MemoryStore
from app.services.profile_store import CandidateProfile, ProfileStore


def test_sqlite_wal_and_job_state_machine(tmp_path: Path):
    db_path = tmp_path / "test_auto_applier.db"
    SessionLocal = init_db(db_path)

    with SessionLocal() as session:
        journal_mode = session.execute(text("PRAGMA journal_mode;")).scalar_one()
        assert str(journal_mode).lower() == "wal"

        busy_timeout = session.execute(text("PRAGMA busy_timeout;")).scalar_one()
        assert int(busy_timeout) >= 5000

        foreign_keys = session.execute(text("PRAGMA foreign_keys;")).scalar_one()
        assert int(foreign_keys) == 1

    # Concurrent read/write sessions do not lock under WAL
    with SessionLocal() as writer, SessionLocal() as reader:
        job = Job(
            url="https://boards.greenhouse.io/nvidia/jobs/12345",
            title="Firmware Engineering Intern",
            company="NVIDIA",
            location="Toronto, ON",
            source="greenhouse",
            ats_type="greenhouse",
        )
        writer.add(job)
        writer.commit()

        # Reader can query while writer holds a second uncommitted change
        job.fit_score = 88
        visible_jobs = reader.query(Job).all()
        assert len(visible_jobs) == 1
        assert visible_jobs[0].status == JobStatus.SCOUTED.value
        writer.commit()

    # Validate JobStatus state machine transitions
    job = Job(
        url="https://jobs.lever.co/amd/67890",
        title="Silicon Validation Co-op",
        company="AMD",
    )
    assert job.status == JobStatus.SCOUTED.value

    job.transition_to(JobStatus.READY_FOR_REVIEW)
    assert job.status == JobStatus.READY_FOR_REVIEW.value

    job.transition_to(JobStatus.FILLING)
    assert job.status == JobStatus.FILLING.value

    job.transition_to(JobStatus.NEEDS_HUMAN_AUTH)
    assert job.status == JobStatus.NEEDS_HUMAN_AUTH.value

    job.transition_to(JobStatus.FILLING)
    job.transition_to(JobStatus.AWAITING_SUBMIT)
    job.transition_to(JobStatus.SUBMITTED)
    job.transition_to(JobStatus.INTERVIEW)
    assert job.status == JobStatus.INTERVIEW.value

    # Invalid transitions must raise ValueError
    with pytest.raises(ValueError):
        job.transition_to(JobStatus.SCOUTED)

    scouted_job = Job(url="https://example.com/job/1", title="FW Intern", company="Acme")
    with pytest.raises(ValueError):
        scouted_job.transition_to(JobStatus.SUBMITTED)

    # Verify DaemonState ORM model can be persisted
    with SessionLocal() as session:
        daemon = DaemonState(id=1, enabled=True, mode="live")
        session.add(daemon)
        session.commit()
        loaded = session.get(DaemonState, 1)
        assert loaded is not None
        assert loaded.enabled is True
        assert loaded.mode == "live"


def test_profile_store_loads_compliance_and_resolves_single_resume(tmp_path: Path):
    profile_path = tmp_path / "profile.local.json"
    resumes_dir = tmp_path / "resumes"
    resumes_dir.mkdir(parents=True, exist_ok=True)
    main_pdf = resumes_dir / "Alex_Firmware_Resume.pdf"
    main_pdf.write_bytes(b"%PDF-1.4 mock single-column resume")

    store = ProfileStore(profile_path=profile_path, resumes_dir=resumes_dir)
    profile = CandidateProfile(
        full_name="Alex Test",
        first_name="Alex",
        last_name="Test",
        email="alex@example.com",
        university="McMaster University",
        degree="B.Eng. Computer Engineering",
        graduation_date="2028-05",
        gpa="3.9/4.0",
        citizenships=["Canada"],
        work_authorization_canada=True,
        work_authorization_us=False,
        j1_eligible=True,
        enrolled_in_coop=True,
        requires_sponsorship_canada=False,
        requires_sponsorship_us=True,
        gender="Male",
        ethnicity="Prefer not to say",
        eeo_disclosures={"veteran": "I am not a protected veteran"},
    )
    store.save(profile)
    assert profile_path.exists()

    reloaded = store.load()
    assert reloaded.citizenships == ["Canada"]
    assert reloaded.work_authorization_canada is True
    assert reloaded.j1_eligible is True
    assert reloaded.requires_sponsorship_us is True
    assert reloaded.gender == "Male"
    assert reloaded.eeo_disclosures["veteran"] == "I am not a protected veteran"

    # Resolves default single PDF in resumes/
    resolved = store.resolve_resume_path(None)
    assert resolved == main_pdf.resolve()

    resolved_named = store.resolve_resume_path("Alex_Firmware_Resume.pdf")
    assert resolved_named == main_pdf.resolve()

    # Rejects path traversal
    outside_pdf = tmp_path / "secret.pdf"
    outside_pdf.write_bytes(b"%PDF-1.4 secret")
    with pytest.raises(ValueError):
        store.resolve_resume_path("../secret.pdf")
    with pytest.raises(ValueError):
        store.resolve_resume_path(str(outside_pdf))


def test_memory_store_records_and_recalls_learned_answer(tmp_path: Path):
    SessionLocal = init_db(tmp_path / "memory.db")
    memory = MemoryStore(SessionLocal)

    recorded = memory.record_answer(
        question_text="Are you legally authorized to work in Canada?",
        field_type="select",
        answer="Yes",
        ats_scope="*",
    )
    assert isinstance(recorded, LearnedAnswer)
    assert recorded.answer == "Yes"

    # Recalls on punctuation / case / whitespace variants
    assert (
        memory.lookup_best(
            "are you legally authorized to work in canada",
            ats_scope="nvidia.wd5.myworkdayjobs.com",
        )
        == "Yes"
    )
    assert (
        memory.lookup_best(
            "  ARE YOU   LEGALLY AUTHORIZED TO WORK IN CANADA?! ",
            ats_scope="boards.greenhouse.io",
        )
        == "Yes"
    )

    # Tenant-specific override wins over wildcard
    memory.record_answer(
        question_text="Are you legally authorized to work in Canada?",
        field_type="select",
        answer="Yes - Canadian Citizen",
        ats_scope="nvidia.wd5.myworkdayjobs.com",
    )
    assert (
        memory.lookup_best(
            "Are you legally authorized to work in Canada",
            ats_scope="nvidia.wd5.myworkdayjobs.com",
        )
        == "Yes - Canadian Citizen"
    )
    assert (
        memory.lookup_best(
            "Are you legally authorized to work in Canada",
            ats_scope="jobs.lever.co",
        )
        == "Yes"
    )

    all_answers = memory.list_all()
    assert len(all_answers) == 2
    assert memory.delete(recorded.id) is True
    assert memory.delete(999999) is False


def test_credential_store_isolates_secrets_from_llm_context(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    vault: dict[tuple[str, str], str] = {}

    def fake_set_password(service: str, username: str, password: str) -> None:
        vault[(service, username)] = password

    def fake_get_password(service: str, username: str) -> str | None:
        return vault.get((service, username))

    def fake_delete_password(service: str, username: str) -> None:
        vault.pop((service, username), None)

    monkeypatch.setattr(keyring, "set_password", fake_set_password)
    monkeypatch.setattr(keyring, "get_password", fake_get_password)
    monkeypatch.setattr(keyring, "delete_password", fake_delete_password)
    monkeypatch.delenv("ATS_DEFAULT_EMAIL", raising=False)
    monkeypatch.delenv("ATS_DEFAULT_PASSWORD", raising=False)

    cred_store = CredentialStore(env_file=tmp_path / "missing.env")
    assert cred_store.service == "careerops_auto_applier"
    assert cred_store.has_credentials("nvidia.wd5.myworkdayjobs.com") is False

    cred_store.set_credentials("default", "applicant@example.com", "secret-pass")
    assert cred_store.has_credentials("nvidia.wd5.myworkdayjobs.com") is True

    # Falls back to default scope when tenant override absent
    creds = cred_store.get_credentials("nvidia.wd5.myworkdayjobs.com")
    assert creds == ("applicant@example.com", "secret-pass")

    # list_configured_scopes returns scope + email + configured=True, NEVER password
    scopes = cred_store.list_configured_scopes()
    assert scopes == [
        {"scope": "default", "email": "applicant@example.com", "configured": True}
    ]
    assert "secret-pass" not in json.dumps(scopes)
    assert "password" not in json.dumps(scopes).lower()

    # ProfileStore.to_llm_context() must never contain password fields or "secret-pass"
    profile_store = ProfileStore(
        profile_path=tmp_path / "profile.local.json",
        resumes_dir=tmp_path / "resumes",
    )
    profile_store.save(CandidateProfile(email="applicant@example.com"))
    llm_ctx = profile_store.to_llm_context()
    serialized_ctx = json.dumps(llm_ctx)
    assert "secret-pass" not in serialized_ctx
    assert "password" not in serialized_ctx.lower()
