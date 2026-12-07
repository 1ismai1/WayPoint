import asyncio
import json
import socket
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
    remove_dom_submit_guard,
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


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


@pytest.mark.asyncio
async def test_dom_submit_guard_removed_after_run_and_allows_human_submit(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    import app.services.auto_apply.tier2_browser_use as tier2_mod

    # 1. Direct remove_dom_submit_guard() restores normal human click behavior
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
                    <form onsubmit="event.preventDefault(); window.__submitted = true;">
                      <button id="submit-btn" type="submit" onclick="window.__submitted = true;">
                        Submit Application
                      </button>
                    </form>
                  </body>
                </html>
                """
            )
            await install_dom_submit_guard(page)
            await page.locator("#submit-btn").click()
            assert await page.evaluate("() => window.__submitted") is False

            await remove_dom_submit_guard(page)
            await page.locator("#submit-btn").click()
            assert await page.evaluate("() => window.__submitted") is True
        finally:
            await browser.close()

    # 2. End-to-end Tier2BrowserUseRunner.run() teardown over real CDP leaves human Submit working
    port = _free_port()
    manager = BrowserManager(
        cdp_port=port,
        user_data_dir=tmp_path / "cdp_profile",
        headless=True,
    )

    class _NoOpAgent:
        def __init__(self, *args, **kwargs):
            pass

        async def run(self, max_steps: int = 15):
            return SimpleNamespace(
                status="completed",
                error=None,
                steps=3,
                final_result=lambda: "Done",
            )

    monkeypatch.setattr(tier2_mod, "Agent", _NoOpAgent)
    runner = Tier2BrowserUseRunner(Settings())

    try:
        async with manager.acquire_session() as cdp_url:
            async with async_playwright() as p:
                pw_browser = await p.chromium.connect_over_cdp(cdp_url)
                ctx = pw_browser.contexts[0]
                page = ctx.pages[0] if ctx.pages else await ctx.new_page()
                await page.goto("about:blank")
                await page.set_content(
                    """
                    <!doctype html>
                    <html>
                      <body>
                        <script>window.__submitted = false;</script>
                        <button id="submit-btn" type="submit" onclick="window.__submitted = true;">
                          Submit Application
                        </button>
                      </body>
                    </html>
                    """
                )
                await pw_browser.close()

            result = await runner.run(
                cdp_url=cdp_url,
                remaining_fields=[],
                profile_context={},
                learned_answers={},
                drafted_answers=[],
            )
            assert result.completed is True

            # Human user now clicks Submit in the kept-alive Chromium tab
            async with async_playwright() as p:
                pw_browser = await p.chromium.connect_over_cdp(cdp_url)
                page = pw_browser.contexts[0].pages[0]
                await page.locator("#submit-btn").click()
                assert await page.evaluate("() => window.__submitted") is True
                await pw_browser.close()
    finally:
        await manager.close()


@pytest.mark.asyncio
async def test_dom_guard_detect_step_name_prioritizes_workday_step_title_over_h1():
    async with async_playwright() as p:
        browser = await p.chromium.launch(headless=True)
        try:
            page = await browser.new_page()
            await page.set_content(
                """
                <!doctype html>
                <html>
                  <body>
                    <h1>Acme Careers - Firmware Intern</h1>
                    <h2 data-automation-id="stepTitle">Review</h2>
                    <script>window.__advanced = false;</script>
                    <button
                      id="review-next"
                      type="button"
                      data-automation-id="bottom-navigation-next-button"
                      onclick="window.__advanced = true;"
                    >
                      Next
                    </button>
                  </body>
                </html>
                """
            )
            await install_dom_submit_guard(page)
            await page.locator("#review-next").click()
            assert await page.evaluate("() => window.__advanced") is False
            with pytest.raises(SubmitGuardrailTriggered) as exc_info:
                await check_dom_guard_triggered(page)
            assert exc_info.value.automation_id == "bottom-navigation-next-button"
            assert exc_info.value.step_name == "Review"
        finally:
            await browser.close()


@pytest.mark.asyncio
async def test_orchestrator_build_learned_answers_excludes_unrelated_scopes(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    session_factory, profile_store, memory_store, cred_store, job_id = _setup_env(
        tmp_path, monkeypatch
    )

    memory_store.record_answer(
        question_text="Why do you want to work here?",
        field_type="textarea",
        answer="Because I love OtherCompany!",
        ats_scope="othercompany.myworkdayjobs.com",
    )
    memory_store.record_answer(
        question_text="Are you authorized to work in Canada?",
        field_type="select",
        answer="Yes",
        ats_scope="*",
    )
    memory_store.record_answer(
        question_text="GitHub URL",
        field_type="text",
        answer="https://github.com/alex-example",
        ats_scope="greenhouse",
    )

    captured_learned: dict[str, str] = {}

    class _PartialTier1(Tier1PlaywrightFiller):
        async def fill(self, **kwargs) -> Tier1Result:
            return Tier1Result(
                filled_count=1,
                remaining_fields=[{"label": "Why Acme?", "required": True}],
                reached_review_step=False,
            )

    class _CaptureTier2(Tier2BrowserUseRunner):
        async def run(self, **kwargs) -> Tier2Result:
            captured_learned.update(kwargs["learned_answers"])
            return Tier2Result(completed=True, actions_taken=1)

    orchestrator = AutoApplyOrchestrator(
        browser_manager=_FakeBrowserManager(),
        tier1_filler=_PartialTier1(memory_store, cred_store),
        tier2_runner=_CaptureTier2(Settings()),
        profile_store=profile_store,
        memory_store=memory_store,
        credential_store=cred_store,
        notifier=lambda _t, _m: None,
    )

    status = await orchestrator.run_job(job_id, session_factory)
    assert status == JobStatus.AWAITING_SUBMIT
    assert "Why do you want to work here?" not in captured_learned
    assert captured_learned["Are you authorized to work in Canada?"] == "Yes"
    assert captured_learned["GitHub URL"] == "https://github.com/alex-example"


@pytest.mark.asyncio
async def test_tier2_error_status_raises_and_orchestrator_rolls_back_to_ready_for_review(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    import app.services.auto_apply.tier2_browser_use as tier2_mod

    session_factory, profile_store, memory_store, cred_store, job_id = _setup_env(
        tmp_path, monkeypatch
    )
    ats_secret = "VaultSecretRollback!555"
    cred_store.set_credentials("boards.greenhouse.io", "candidate@example.com", ats_secret)

    class _ErrorAgent:
        def __init__(self, *args, **kwargs):
            pass

        async def run(self, max_steps: int = 15):
            return SimpleNamespace(
                status="error",
                error=f"Ollama connection refused with {ats_secret}",
                steps=0,
                final_result=lambda: None,
            )

    monkeypatch.setattr(tier2_mod, "Agent", _ErrorAgent)

    class _PartialTier1(Tier1PlaywrightFiller):
        async def fill(self, **kwargs) -> Tier1Result:
            return Tier1Result(
                filled_count=2,
                remaining_fields=[{"label": "Portfolio", "required": True}],
                reached_review_step=False,
            )

    orchestrator = AutoApplyOrchestrator(
        browser_manager=_FakeBrowserManager(),
        tier1_filler=_PartialTier1(memory_store, cred_store),
        tier2_runner=Tier2BrowserUseRunner(Settings()),
        profile_store=profile_store,
        memory_store=memory_store,
        credential_store=cred_store,
        notifier=lambda _t, _m: None,
    )

    events: list[dict] = []
    sub_task = asyncio.create_task(_collect_events(orchestrator, events))
    await asyncio.sleep(0)

    try:
        with pytest.raises(RuntimeError, match="Tier 2 agent failed"):
            await orchestrator.run_job(job_id, session_factory)
    finally:
        sub_task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await sub_task

    with session_factory() as session:
        job = session.get(Job, job_id)
        assert job is not None
        assert job.status == JobStatus.READY_FOR_REVIEW.value

    error_events = [e for e in events if e["stage"] == "error"]
    assert len(error_events) == 1
    assert error_events[0]["status"] == JobStatus.READY_FOR_REVIEW.value
    serialized = json.dumps(error_events[0])
    assert ats_secret not in serialized
    assert "[REDACTED]" in serialized


@pytest.mark.asyncio
async def test_tier2_dom_guard_protects_and_cleans_up_new_tabs_opened_during_run(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
):
    import app.services.auto_apply.tier2_browser_use as tier2_mod

    port = _free_port()
    manager = BrowserManager(
        cdp_port=port,
        user_data_dir=tmp_path / "cdp_popup_profile",
        headless=True,
    )
    runner = Tier2BrowserUseRunner(Settings())

    try:
        async with manager.acquire_session() as cdp_url:
            class _PopupOpeningAgent:
                def __init__(self, *args, **kwargs):
                    pass

                async def run(self, max_steps: int = 15):
                    async with async_playwright() as p:
                        b = await p.chromium.connect_over_cdp(cdp_url)
                        try:
                            ctx = b.contexts[0]
                            popup = await ctx.new_page()
                            html = (
                                "<!doctype html><html><body>"
                                "<script>window.__popupSubmitted = false;</script>"
                                "<button id='popup-submit' type='submit' "
                                "onclick='window.__popupSubmitted = true;'>Submit Application</button>"
                                "</body></html>"
                            )
                            await popup.goto(f"data:text/html,{html}")
                            await popup.locator("#popup-submit").click()
                            assert await popup.evaluate("() => window.__popupSubmitted") is False
                        finally:
                            await b.close()
                    return SimpleNamespace(
                        status="completed",
                        error=None,
                        steps=1,
                        final_result=lambda: "Done",
                    )

            monkeypatch.setattr(tier2_mod, "Agent", _PopupOpeningAgent)

            with pytest.raises(SubmitGuardrailTriggered) as exc_info:
                await runner.run(
                    cdp_url=cdp_url,
                    remaining_fields=[{"label": "Extra", "required": True}],
                    profile_context={},
                    learned_answers={},
                    drafted_answers=[],
                )
            assert exc_info.value.control_label == "Submit Application"

            # Guard must also be cleaned up on the newly opened popup tab in finally
            async with async_playwright() as p:
                b = await p.chromium.connect_over_cdp(cdp_url)
                try:
                    popup = next(
                        pg for pg in b.contexts[0].pages if pg.url.startswith("data:text/html")
                    )
                    await popup.locator("#popup-submit").click()
                    assert await popup.evaluate("() => window.__popupSubmitted") is True
                finally:
                    await b.close()
    finally:
        await manager.close()


@pytest.mark.asyncio
async def test_tier2_cleanup_does_not_crash_when_attachment_fails_after_connect_over_cdp(
    monkeypatch: pytest.MonkeyPatch,
):
    from playwright.async_api import Error as PlaywrightError

    import app.services.auto_apply.tier2_browser_use as tier2_mod

    class _FakePage:
        def __init__(self, fail_guard: bool = False) -> None:
            self.fail_guard = fail_guard
            self.frames = []
            self.main_frame = None
            self.removed = False

        def is_closed(self) -> bool:
            return False

    class _FakeContext:
        def __init__(self, pages: list[_FakePage], fail_init: bool = False) -> None:
            self.pages = pages
            self.fail_init = fail_init
            self.listeners: list[tuple[str, object]] = []
            self.removed_listeners: list[tuple[str, object]] = []

        async def add_init_script(self, _script: str) -> None:
            if self.fail_init:
                raise PlaywrightError("context closed during init script")

        def on(self, event: str, handler: object) -> None:
            self.listeners.append((event, handler))

        def remove_listener(self, event: str, handler: object) -> None:
            self.removed_listeners.append((event, handler))

    pg1 = _FakePage()
    pg2 = _FakePage(fail_guard=True)
    ctx1 = _FakeContext([pg1], fail_init=False)
    ctx2 = _FakeContext([pg2], fail_init=True)

    class _FakeConnectedBrowser:
        def __init__(self) -> None:
            self.contexts = [ctx1, ctx2]
            self.closed = False

        async def close(self) -> None:
            self.closed = True

    fake_browser = _FakeConnectedBrowser()

    class _FakePWManager:
        def __init__(self) -> None:
            self.chromium = SimpleNamespace(
                connect_over_cdp=self._connect_over_cdp
            )

        async def _connect_over_cdp(self, _url: str):
            return fake_browser

        async def __aenter__(self):
            return self

        async def __aexit__(self, exc_type, exc, tb):
            return False

    class _NoOpAgent:
        def __init__(self, *args, **kwargs):
            pass

        async def run(self, max_steps: int = 15):
            return SimpleNamespace(
                status="completed",
                error=None,
                steps=3,
                final_result=lambda: "Done",
            )

    async def _fake_reachable(_url: str) -> bool:
        return True

    async def _fake_install(page: _FakePage, **_kwargs) -> None:
        if page.fail_guard:
            raise PlaywrightError("page closed")

    removed_pages: list[_FakePage] = []

    async def _fake_remove(page: _FakePage) -> None:
        page.removed = True
        removed_pages.append(page)

    monkeypatch.setattr(tier2_mod, "_is_cdp_reachable", _fake_reachable)
    monkeypatch.setattr(tier2_mod, "async_playwright", _FakePWManager)
    monkeypatch.setattr(tier2_mod, "install_dom_submit_guard", _fake_install)
    monkeypatch.setattr(tier2_mod, "remove_dom_submit_guard", _fake_remove)
    monkeypatch.setattr(tier2_mod, "Agent", _NoOpAgent)

    runner = Tier2BrowserUseRunner(Settings())
    result = await runner.run(
        cdp_url="http://127.0.0.1:59998",
        remaining_fields=[],
        profile_context={},
        learned_answers={},
        drafted_answers=[],
    )

    assert result.completed is True
    assert fake_browser.closed is True
    assert pg1 in removed_pages
    assert len(ctx1.removed_listeners) == 1


@pytest.mark.asyncio
async def test_stop_all_cancels_fill_and_resets_job(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    session_factory, profile_store, memory_store, cred_store, job_id = _setup_env(
        tmp_path, monkeypatch
    )
    started = asyncio.Event()

    class _SlowTier1(Tier1PlaywrightFiller):
        async def fill(self, **kwargs) -> Tier1Result:
            started.set()
            await asyncio.sleep(60)
            raise AssertionError("should have been stopped")

    orchestrator = AutoApplyOrchestrator(
        browser_manager=_FakeBrowserManager(),
        tier1_filler=_SlowTier1(memory_store, cred_store),
        tier2_runner=Tier2BrowserUseRunner(Settings()),
        profile_store=profile_store,
        memory_store=memory_store,
        credential_store=cred_store,
        notifier=lambda _t, _m: None,
    )
    run = asyncio.create_task(orchestrator.run_job(job_id, session_factory))
    await asyncio.wait_for(started.wait(), 10)
    assert orchestrator.stop_all() == [job_id]
    status = await asyncio.wait_for(run, 10)
    assert status == JobStatus.READY_FOR_REVIEW
    assert not orchestrator.is_running(job_id)
    with session_factory() as session:
        assert session.get(Job, job_id).status == JobStatus.READY_FOR_REVIEW.value
    assert orchestrator.stop_all() == []
