import asyncio
import json
from contextlib import asynccontextmanager
from pathlib import Path
from types import SimpleNamespace

import keyring
import pytest
from playwright.async_api import async_playwright

from app.config import Settings
from app.db.models import Job, JobStatus
from app.db.session import init_db
from app.services.auto_apply import (
    AutoApplyOrchestrator,
    BrowserManager,
    GuardedController,
    SubmitGuardrailTriggered,
    Tier1PlaywrightFiller,
    Tier1Result,
    Tier2BrowserUseRunner,
    Tier2Result,
    assert_click_allowed,
    check_dom_guard_triggered,
    guarded_dom_click,
    install_dom_submit_guard,
)
from app.services.credential_store import CredentialStore
from app.services.memory_store import MemoryStore
from app.services.profile_store import CandidateProfile, ProfileStore


def _setup_env(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    db_path = tmp_path / "orchestrator_test.db"
    session_factory = init_db(db_path)

    resumes_dir = tmp_path / "resumes"
    resumes_dir.mkdir(parents=True, exist_ok=True)
    resume_pdf = resumes_dir / "Alex_Resume.pdf"
    resume_pdf.write_bytes(b"%PDF-1.4\n1 0 obj\n<<>>\nendobj\ntrailer\n<<>>\n%%EOF\n")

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
            phone="+1-555-010-9999",
            default_resume_filename="Alex_Resume.pdf",
        )
    )

    memory_store = MemoryStore(session_factory)

    vault: dict[tuple[str, str], str] = {}
    monkeypatch.setattr(keyring, "set_password", lambda s, u, p: vault.__setitem__((s, u), p))
    monkeypatch.setattr(keyring, "get_password", lambda s, u: vault.get((s, u)))
    monkeypatch.setattr(
        keyring, "delete_password", lambda s, u: vault.pop((s, u), None)
    )
    monkeypatch.delenv("ATS_DEFAULT_EMAIL", raising=False)
    monkeypatch.delenv("ATS_DEFAULT_PASSWORD", raising=False)
    credential_store = CredentialStore(env_file=tmp_path / "missing.env")

    with session_factory() as session:
        job = Job(
            url="https://boards.greenhouse.io/acme/jobs/1001",
            title="Firmware Engineering Intern",
            company="Acme Silicon",
            ats_type="greenhouse",
            status=JobStatus.READY_FOR_REVIEW.value,
        )
        session.add(job)
        session.commit()
        session.refresh(job)
        job_id = job.id

    return session_factory, profile_store, memory_store, credential_store, job_id


class _FakeBrowserManager(BrowserManager):
    def __init__(self, cdp_url: str = "http://127.0.0.1:9222") -> None:
        super().__init__(cdp_port=9222, headless=True)
        self._fake_cdp_url = cdp_url

    @asynccontextmanager
    async def acquire_session(self):
        yield self._fake_cdp_url


async def _collect_events(orchestrator: AutoApplyOrchestrator, collected: list[dict]):
    async for event in orchestrator.subscribe_events():
        collected.append(event)


@pytest.mark.asyncio
async def test_tier2_skipped_when_tier1_reaches_review_with_zero_remaining_fields(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    session_factory, profile_store, memory_store, cred_store, job_id = _setup_env(
        tmp_path, monkeypatch
    )

    class _FakeTier1(Tier1PlaywrightFiller):
        async def fill(self, **kwargs) -> Tier1Result:
            return Tier1Result(
                filled_count=6,
                remaining_fields=[],
                reached_review_step=True,
                auth_pause_reason=None,
                elapsed_ms=180,
            )

    tier2_calls = 0

    class _SpyTier2(Tier2BrowserUseRunner):
        async def run(self, **kwargs) -> Tier2Result:
            nonlocal tier2_calls
            tier2_calls += 1
            return Tier2Result(completed=True)

    toasts: list[tuple[str, str]] = []
    orchestrator = AutoApplyOrchestrator(
        browser_manager=_FakeBrowserManager(),
        tier1_filler=_FakeTier1(memory_store, cred_store),
        tier2_runner=_SpyTier2(Settings()),
        profile_store=profile_store,
        memory_store=memory_store,
        credential_store=cred_store,
        notifier=lambda title, msg: toasts.append((title, msg)),
    )

    events: list[dict] = []
    sub_task = asyncio.create_task(_collect_events(orchestrator, events))
    await asyncio.sleep(0)

    try:
        result_status = await orchestrator.run_job(job_id, session_factory)
    finally:
        sub_task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await sub_task

    assert result_status == JobStatus.AWAITING_SUBMIT
    assert tier2_calls == 0

    with session_factory() as session:
        job = session.get(Job, job_id)
        assert job is not None
        assert job.status == JobStatus.AWAITING_SUBMIT.value

    stages = [e["stage"] for e in events]
    assert "tier1_start" in stages
    assert "tier1_done" in stages
    assert "awaiting_submit" in stages
    assert "tier2_start" not in stages
    assert "cdp_handoff" not in stages
    assert len(toasts) == 1
    assert "Acme Silicon" in toasts[0][1]


@pytest.mark.asyncio
async def test_tier2_controller_blocks_submit_click_and_raises_guardrail(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    # 1. Controller / helper layer blocks Submit controls and allows intermediate wizard buttons
    assert_click_allowed(
        "Save and Continue",
        automation_id="bottom-navigation-next-button",
        step_name="My Information",
    )

    with pytest.raises(SubmitGuardrailTriggered) as exc_info:
        assert_click_allowed("Submit Application")
    assert exc_info.value.control_label == "Submit Application"

    runner = Tier2BrowserUseRunner(Settings())
    controller = runner.build_guarded_controller()
    assert isinstance(controller, GuardedController)

    guarded_tool = next(
        t for t in controller.functions if t.name == "guarded_click"
    )
    with pytest.raises(SubmitGuardrailTriggered):
        await guarded_tool.function(label="Submit Application")

    with pytest.raises(SubmitGuardrailTriggered):
        await guarded_tool.function(
            label="Next",
            automation_id="bottom-navigation-next-button",
            step_name="Review",
        )

    # 2. Live DOM-layer capture-phase click blocker prevents Submit button click
    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=True)
        try:
            page = await browser.new_page()
            await page.set_content(
                """
                <!doctype html>
                <html>
                  <body>
                    <script>window.__submitted = false;</script>
                    <form id="app-form" onsubmit="event.preventDefault(); window.__submitted = true;">
                      <button id="next-btn" type="button">Save and Continue</button>
                      <button id="submit-btn" type="submit" onclick="window.__submitted = true;">
                        Submit Application
                      </button>
                    </form>
                  </body>
                </html>
                """
            )
            await install_dom_submit_guard(page)

            # Direct DOM click on Submit Application must be neutralized by capture-phase guard
            await page.locator("#submit-btn").click()
            assert await page.evaluate("() => window.__submitted") is False
            with pytest.raises(SubmitGuardrailTriggered) as dom_exc:
                await check_dom_guard_triggered(page)
            assert "Submit Application" in dom_exc.value.control_label

            # guarded_dom_click helper also blocks before clicking
            with pytest.raises(SubmitGuardrailTriggered):
                await guarded_dom_click(page, "#submit-btn")
            assert await page.evaluate("() => window.__submitted") is False
        finally:
            await browser.close()

    # 3. Orchestrator catches SubmitGuardrailTriggered from Tier 2 and transitions to AWAITING_SUBMIT
    session_factory, profile_store, memory_store, cred_store, job_id = _setup_env(
        tmp_path, monkeypatch
    )

    class _PartialTier1(Tier1PlaywrightFiller):
        async def fill(self, **kwargs) -> Tier1Result:
            return Tier1Result(
                filled_count=3,
                remaining_fields=[{"label": "Why Acme?", "required": True}],
                reached_review_step=False,
            )

    class _BlockingTier2(Tier2BrowserUseRunner):
        async def run(self, **kwargs) -> Tier2Result:
            raise SubmitGuardrailTriggered(
                control_label="Submit Application",
                automation_id="bottom-navigation-next-button",
                step_name="Review",
            )

    toasts: list[tuple[str, str]] = []
    orchestrator = AutoApplyOrchestrator(
        browser_manager=_FakeBrowserManager(),
        tier1_filler=_PartialTier1(memory_store, cred_store),
        tier2_runner=_BlockingTier2(Settings()),
        profile_store=profile_store,
        memory_store=memory_store,
        credential_store=cred_store,
        notifier=lambda title, msg: toasts.append((title, msg)),
    )

    events: list[dict] = []
    sub_task = asyncio.create_task(_collect_events(orchestrator, events))
    await asyncio.sleep(0)

    try:
        status = await orchestrator.run_job(job_id, session_factory)
    finally:
        sub_task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await sub_task

    assert status == JobStatus.AWAITING_SUBMIT
    with session_factory() as session:
        job = session.get(Job, job_id)
        assert job is not None
        assert job.status == JobStatus.AWAITING_SUBMIT.value

    stages = [e["stage"] for e in events]
    assert "guardrail_triggered" in stages
    assert "awaiting_submit" in stages
    assert len(toasts) == 1


@pytest.mark.asyncio
async def test_tier2_context_excludes_credentials_and_sse_redacts_secrets(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    session_factory, profile_store, memory_store, cred_store, job_id = _setup_env(
        tmp_path, monkeypatch
    )
    ats_secret = "SuperSecretATS!98765"
    dirty_password = "DirtyPasswordValue!4321"
    dirty_token = "tok_secret_xyz_111"
    cred_store.set_credentials("boards.greenhouse.io", "candidate@example.com", ats_secret)

    # Part A: Inspect exact prompt passed to browser_use.Agent even when dirty dict is passed
    captured_agent_kwargs: dict = {}

    class _FakeAgent:
        def __init__(self, task: str, llm=None, **kwargs):
            captured_agent_kwargs["task"] = task
            captured_agent_kwargs["llm"] = llm
            captured_agent_kwargs.update(kwargs)

        async def run(self, max_steps: int = 15):
            return SimpleNamespace(
                status="completed",
                text="Filled screening field",
                steps=2,
                final_result=lambda: "Filled screening field",
            )

    import app.services.auto_apply.tier2_browser_use as tier2_mod

    monkeypatch.setattr(tier2_mod, "Agent", _FakeAgent)

    runner = Tier2BrowserUseRunner(Settings())
    dirty_profile = profile_store.to_llm_context()
    dirty_profile["password"] = dirty_password
    dirty_profile["ats_password"] = ats_secret
    dirty_profile["credentials"] = {"api_key": "key-999", "secret_token": dirty_token}

    result = await runner.run(
        cdp_url="http://127.0.0.1:59999",
        remaining_fields=[{"label": "Why Acme?", "required": True}],
        profile_context=dirty_profile,
        learned_answers={"Why Acme?": "Firmware", "ats_password": dirty_password},
        drafted_answers=[{"question": "Why Acme?", "answer": "STM32", "token": dirty_token}],
    )
    assert result.completed is True

    prompt_sent = captured_agent_kwargs["task"]
    assert ats_secret not in prompt_sent
    assert dirty_password not in prompt_sent
    assert dirty_token not in prompt_sent
    assert "key-999" not in prompt_sent
    assert "ats_password" not in prompt_sent.lower()
    assert "password" not in prompt_sent.lower()
    assert captured_agent_kwargs["use_vision"] is False
    assert captured_agent_kwargs["judge"] is False

    # Part B: Orchestrator SSE event bus must redact any credential secret from all payloads
    class _LeakyTier1(Tier1PlaywrightFiller):
        async def fill(self, **kwargs) -> Tier1Result:
            return Tier1Result(
                filled_count=2,
                remaining_fields=[{"label": "Custom Question", "required": True}],
                reached_review_step=False,
            )

    class _LeakyTier2(Tier2BrowserUseRunner):
        async def run(self, **kwargs) -> Tier2Result:
            return Tier2Result(
                completed=True,
                actions_taken=1,
                summary=f"Completed with debug echo {ats_secret}",
            )

    orchestrator = AutoApplyOrchestrator(
        browser_manager=_FakeBrowserManager(),
        tier1_filler=_LeakyTier1(memory_store, cred_store),
        tier2_runner=_LeakyTier2(Settings()),
        profile_store=profile_store,
        memory_store=memory_store,
        credential_store=cred_store,
        notifier=lambda _t, _m: None,
    )

    events: list[dict] = []
    sub_task = asyncio.create_task(_collect_events(orchestrator, events))
    await asyncio.sleep(0)

    try:
        status = await orchestrator.run_job(job_id, session_factory)
    finally:
        sub_task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await sub_task

    assert status == JobStatus.AWAITING_SUBMIT
    assert len(events) >= 4
    for event in events:
        serialized = json.dumps(event)
        assert ats_secret not in serialized
        assert dirty_password not in serialized


@pytest.mark.asyncio
async def test_orchestrator_halts_in_needs_human_auth_and_resumes_after_signin(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    session_factory, profile_store, memory_store, cred_store, job_id = _setup_env(
        tmp_path, monkeypatch
    )

    attempts = 0

    class _AuthThenSuccessTier1(Tier1PlaywrightFiller):
        async def fill(self, **kwargs) -> Tier1Result:
            nonlocal attempts
            attempts += 1
            if attempts == 1:
                return Tier1Result(
                    filled_count=1,
                    remaining_fields=[],
                    reached_review_step=False,
                    auth_pause_reason="otp",
                )
            return Tier1Result(
                filled_count=4,
                remaining_fields=[{"label": "Available Term", "required": True}],
                reached_review_step=False,
                auth_pause_reason=None,
            )

    class _CompletingTier2(Tier2BrowserUseRunner):
        async def run(self, **kwargs) -> Tier2Result:
            return Tier2Result(
                completed=True,
                guardrail_triggered=False,
                actions_taken=2,
                summary="Filled Available Term",
            )

    toasts: list[tuple[str, str]] = []
    orchestrator = AutoApplyOrchestrator(
        browser_manager=_FakeBrowserManager(),
        tier1_filler=_AuthThenSuccessTier1(memory_store, cred_store),
        tier2_runner=_CompletingTier2(Settings()),
        profile_store=profile_store,
        memory_store=memory_store,
        credential_store=cred_store,
        notifier=lambda title, msg: toasts.append((title, msg)),
    )

    events: list[dict] = []
    sub_task = asyncio.create_task(_collect_events(orchestrator, events))
    await asyncio.sleep(0)

    try:
        paused_status = await orchestrator.run_job(job_id, session_factory)
        assert paused_status == JobStatus.NEEDS_HUMAN_AUTH

        with session_factory() as session:
            job = session.get(Job, job_id)
            assert job is not None
            assert job.status == JobStatus.NEEDS_HUMAN_AUTH.value

        resumed_status = await orchestrator.resume_job(job_id, session_factory)
        assert resumed_status == JobStatus.AWAITING_SUBMIT
    finally:
        sub_task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await sub_task

    with session_factory() as session:
        job = session.get(Job, job_id)
        assert job is not None
        assert job.status == JobStatus.AWAITING_SUBMIT.value

    stages = [e["stage"] for e in events]
    assert "auth_paused" in stages
    assert "tier2_start" in stages
    assert "awaiting_submit" in stages
    assert len(toasts) == 2
