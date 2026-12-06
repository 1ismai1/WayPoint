from __future__ import annotations

import asyncio
import functools
import http.server
import os
import socket
import socketserver
import subprocess
import threading
import time
from pathlib import Path
from typing import Any

import httpx
import keyring
import pytest
from playwright.async_api import async_playwright
from sqlalchemy import text

from app.config import Settings
from app.db.models import Job, JobStatus
from app.db.session import init_db
from app.main import create_app
from app.services.auto_apply import (
    AutoApplyOrchestrator,
    BrowserManager,
    SubmitGuardrailTriggered,
    Tier1PlaywrightFiller,
    Tier2BrowserUseRunner,
    Tier2Result,
    assert_click_allowed,
    install_dom_submit_guard,
    remove_dom_submit_guard,
)
from app.services.career_ops_bridge import CareerOpsBridge
from app.services.credential_store import CredentialStore
from app.services.gatekeeper import Gatekeeper
from app.services.llm_client import OllamaClient
from app.services.memory_store import MemoryStore
from app.services.profile_store import CandidateProfile, ProfileStore

FIXTURES_DIR = Path(__file__).resolve().parent / "fixtures"

_SAMPLE_FIRMWARE_JD = """
Embedded Firmware Engineering Co-op (4 Months) - Summer Term
Location: Waterloo, ON

About the Role:
Join our silicon bring-up and embedded firmware team for a 4-month co-op work term.
You will write bare-metal C and C++ drivers on ARM Cortex-M / STM32 microcontrollers,
work with FreeRTOS tasks and DMA/SPI/I2C/UART peripherals, and debug hardware using
logic analyzers and oscilloscopes during PCB board bring-up.

Requirements:
- Enrolled in an accredited Electrical/Computer Engineering or Computer Science co-op program.
- Available for a 4-month co-op work term.
- Strong bare-metal C/C++, STM32 HAL/LL, RTOS, and Git experience.
- Experience with Altium/KiCad PCB bring-up or OTA bootloaders is an asset.
"""


class _QuietHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        return


class _ThreadingHTTPServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True

    def handle_error(self, request: Any, client_address: Any) -> None:
        import sys

        exc = sys.exc_info()[1]
        if isinstance(exc, (ConnectionResetError, BrokenPipeError)):
            return
        super().handle_error(request, client_address)


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


def _require_live_local(request: pytest.FixtureRequest) -> None:
    if os.environ.get("RUN_LIVE_LOCAL") == "1":
        return
    markexpr = str(request.config.getoption("-m") or "").strip()
    if "live_local" in markexpr and "not live_local" not in markexpr:
        return
    pytest.skip("live_local tests run only with `-m live_local` or `RUN_LIVE_LOCAL=1`")


@pytest.fixture()
def fixture_base_url():
    handler = functools.partial(_QuietHandler, directory=str(FIXTURES_DIR))
    server = _ThreadingHTTPServer(("127.0.0.1", 0), handler)
    port = server.server_address[1]
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{port}"
    finally:
        server.shutdown()
        server.server_close()


def _setup_isolated_stores(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    *,
    secret_password: str | None = None,
):
    db_path = tmp_path / "e2e_waypoint.db"
    session_factory = init_db(db_path)

    resumes_dir = tmp_path / "resumes"
    resumes_dir.mkdir(parents=True, exist_ok=True)
    resume_pdf = resumes_dir / "Alex_Resume.pdf"
    resume_pdf.write_bytes(b"%PDF-1.4\n1 0 obj\n<<>>\nendobj\ntrailer\n<<>>\n%%EOF\n")

    career_ops_dir = tmp_path / "career-ops"
    career_ops_dir.mkdir(parents=True, exist_ok=True)

    settings = Settings(
        sqlite_path=db_path,
        resumes_dir=resumes_dir,
        career_ops_dir=career_ops_dir,
        cdp_port=_free_port(),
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
            phone="+1-555-010-9999",
            github_url="https://github.com/alex-example",
            portfolio_url="https://alex-example.dev",
            work_authorization_canada=True,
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
    if secret_password:
        credential_store.set_credentials("127.0.0.1", "candidate@example.com", secret_password)

    return settings, session_factory, profile_store, memory_store, credential_store


class _OfflineTier2GuardrailRunner(Tier2BrowserUseRunner):
    """Offline Tier 2 stand-in that verifies Tier 1 DOM state, fills custom question, and tests Submit guardrails."""

    def __init__(self, settings: Settings) -> None:
        super().__init__(settings)
        self.prompt_seen: str = ""
        self.dom_guard_blocked: bool = False

    async def run(
        self,
        cdp_url: str,
        remaining_fields: list[dict[str, Any]],
        profile_context: dict[str, Any],
        learned_answers: dict[str, str],
        drafted_answers: list[dict[str, Any]],
    ) -> Tier2Result:
        self.prompt_seen = self.build_task_prompt(
            remaining_fields=remaining_fields,
            profile_context=profile_context,
            learned_answers=learned_answers,
            drafted_answers=drafted_answers,
        )

        # Exercise code-level Submit guardrail
        with pytest.raises(SubmitGuardrailTriggered):
            assert_click_allowed("Submit Application")

        async with async_playwright() as p:
            browser = await p.chromium.connect_over_cdp(cdp_url)
            try:
                page = next(
                    pg
                    for ctx in browser.contexts
                    for pg in ctx.pages
                    if "greenhouse_mock.html" in pg.url
                )
                # Confirm Tier 1 already filled standard fields and uploaded PDF
                assert await page.locator("#first_name").input_value() == "Alex"
                assert await page.locator("#last_name").input_value() == "Test"
                assert await page.locator("#email").input_value() == "candidate@example.com"
                uploaded = await page.locator("#resume_file").evaluate(
                    "el => el.files && el.files[0] ? el.files[0].name : ''"
                )
                assert uploaded == "Alex_Resume.pdf"

                await install_dom_submit_guard(page, add_init=False)
                await page.locator("#custom_motivation").fill(
                    "Built bare-metal STM32 OTA bootloader and DMA telemetry logger."
                )

                # Probe DOM Submit guard: clicking #submit_app must be blocked
                await page.locator("#submit_app").click()
                blocked = await page.evaluate("() => window.__wpSubmitGuardBlocked || null")
                self.dom_guard_blocked = bool(blocked and blocked.get("control_label"))
                assert self.dom_guard_blocked is True
                assert await page.evaluate("() => window.__submitted") is False

                await remove_dom_submit_guard(page)
            finally:
                await browser.close()

        return Tier2Result(
            completed=True,
            guardrail_triggered=True,
            guardrail_label="Submit Application",
            actions_taken=1,
            summary="Filled custom_motivation and halted at Submit guardrail.",
        )


@pytest.mark.asyncio
async def test_e2e_offline_stage_evaluate_fill_guardrail_submit_and_ledger(
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    fixture_base_url: str,
):
    secret = "SuperSecretPass!99"
    settings, session_factory, profile_store, memory_store, credential_store = (
        _setup_isolated_stores(tmp_path, monkeypatch, secret_password=secret)
    )

    # Verify SQLite WAL pragma is active
    with session_factory() as session:
        journal_mode = session.execute(text("PRAGMA journal_mode")).scalar()
        assert str(journal_mode).lower() == "wal"

    llm_client = OllamaClient(settings=settings)
    llm_calls: list[str] = []

    async def fake_chat_json(prompt: str, system: str, model: str | None = None, schema_hint: str | None = None):
        llm_calls.append(prompt)
        assert secret not in prompt
        assert secret not in system
        return {
            "term_months": "4",
            "clearance_or_citizenship_required": False,
            "defense_contractor": False,
            "reject_reason": None,
            "fit_score": 91,
            "career_ops_tier": 1,
            "rubric": [
                {"section": "A", "name": "Core Firmware Fit", "score": 92, "notes": "STM32 + C/C++"}
            ],
            "matched_keywords": ["C", "STM32", "FreeRTOS", "DMA"],
            "missing_keywords": [],
            "drafted_answers": [
                {
                    "question": "Why do you want to work on embedded firmware here?",
                    "answer": "Built bare-metal STM32 OTA bootloader and DMA telemetry logger.",
                }
            ],
        }

    monkeypatch.setattr(llm_client, "chat_json", fake_chat_json)

    gatekeeper = Gatekeeper(llm_client=llm_client, profile_store=profile_store, threshold=70)
    bridge = CareerOpsBridge(settings=settings, llm_client=llm_client, profile_store=profile_store)
    browser_manager = BrowserManager(
        cdp_port=settings.cdp_port,
        user_data_dir=tmp_path / "browser_profile",
        headless=True,
    )
    tier1_filler = Tier1PlaywrightFiller(
        memory_store=memory_store,
        credential_store=credential_store,
    )
    tier2_runner = _OfflineTier2GuardrailRunner(settings=settings)
    orchestrator = AutoApplyOrchestrator(
        browser_manager=browser_manager,
        tier1_filler=tier1_filler,
        tier2_runner=tier2_runner,
        profile_store=profile_store,
        memory_store=memory_store,
        credential_store=credential_store,
        notifier=lambda _t, _m: None,
    )

    app = create_app(
        settings=settings,
        db_session_factory=session_factory,
        gatekeeper=gatekeeper,
        orchestrator=orchestrator,
        career_ops_bridge=bridge,
        profile_store=profile_store,
        memory_store=memory_store,
        credential_store=credential_store,
        start_scheduler=False,
    )

    events: list[dict[str, Any]] = []

    async def _collect_sse() -> None:
        async for ev in orchestrator.subscribe_events():
            events.append(ev)

    sse_task = asyncio.create_task(_collect_sse())
    await asyncio.sleep(0)

    try:
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://testserver",
        ) as client:
            # 1. Stage a 16-month posting -> Stage 1 auto-rejects without calling Ollama
            reject_resp = await client.post(
                "/api/jobs/stage-url",
                json={
                    "url": f"{fixture_base_url}/workday_mock.html",
                    "title": "16-Month Firmware Co-op",
                    "company": "BigCorp",
                    "jd_text": "16-month co-op internship term starting May.",
                },
            )
            assert reject_resp.status_code == 200
            rejected_job = reject_resp.json()
            assert rejected_job["status"] == JobStatus.REJECTED.value
            assert len(llm_calls) == 0

            # 2. Stage target Greenhouse mock posting with tracking params -> Gatekeeper scores & promotes
            stage_url = f"{fixture_base_url}/greenhouse_mock.html?utm_source=linkedin&gh_src=test"
            stage_resp = await client.post(
                "/api/jobs/stage-url",
                json={
                    "url": stage_url,
                    "title": "Embedded Firmware Engineering Co-op (4 Months)",
                    "company": "Acme Silicon",
                    "location": "Waterloo, ON",
                    "jd_text": _SAMPLE_FIRMWARE_JD,
                    "promote_to_ready": True,
                },
            )
            assert stage_resp.status_code == 200
            staged = stage_resp.json()
            assert staged["deduplicated"] is False
            assert staged["url"] == f"{fixture_base_url}/greenhouse_mock.html"
            assert staged["status"] == JobStatus.READY_FOR_REVIEW.value
            assert staged["fit_score"] == 91
            assert staged["term_months"] == "4"
            assert len(llm_calls) == 1
            job_id = staged["id"]

            # 3. Duplicate tracking-param URL deduplicates cleanly
            dup_resp = await client.post(
                "/api/jobs/stage-url",
                json={"url": f"{fixture_base_url}/greenhouse_mock.html?utm_campaign=spring"},
            )
            assert dup_resp.status_code == 200
            assert dup_resp.json()["deduplicated"] is True
            assert dup_resp.json()["id"] == job_id

            # 4. Run full auto-apply pipeline (Tier 1 -> CDP handoff -> Tier 2 -> Submit Guardrail -> AWAITING_SUBMIT)
            apply_resp = await client.post(f"/api/auto-apply/{job_id}")
            assert apply_resp.status_code == 200
            applied = apply_resp.json()
            assert applied["status"] == JobStatus.AWAITING_SUBMIT.value
            assert tier2_runner.dom_guard_blocked is True
            assert secret not in tier2_runner.prompt_seen

            # Verify secret redaction in SSE events + expected lifecycle stages
            assert events, "Expected SSE events during auto-apply"
            serialized_events = str(events)
            assert secret not in serialized_events
            stages = [ev["stage"] for ev in events if ev["job_id"] == job_id]
            assert "tier1_start" in stages
            assert "tier1_done" in stages
            assert "cdp_handoff" in stages
            assert "tier2_start" in stages
            assert "guardrail_triggered" in stages
            assert "awaiting_submit" in stages

            # 5. Simulate human review & edit in open CDP tab before mark-submitted
            async with async_playwright() as p:
                browser = await p.chromium.connect_over_cdp(browser_manager.cdp_url)
                try:
                    page = next(
                        pg
                        for ctx in browser.contexts
                        for pg in ctx.pages
                        if "greenhouse_mock.html" in pg.url
                    )
                    assert await page.evaluate("() => window.__submitted") is False
                    await page.locator("#custom_motivation").fill(
                        "Human-verified: Built bare-metal STM32 OTA bootloader & DMA logger."
                    )
                finally:
                    await browser.close()

            # 6. Mark submitted -> DOM readback captures human edit -> SUBMITTED -> applications.md exported
            submit_resp = await client.post(f"/api/auto-apply/{job_id}/mark-submitted")
            assert submit_resp.status_code == 200
            submit_data = submit_resp.json()
            assert submit_data["job"]["status"] == JobStatus.SUBMITTED.value
            assert submit_data["captured_answers_count"] >= 1

            learned = memory_store.lookup_best(
                "Why do you want to work on embedded firmware here? *",
                ats_scope="127.0.0.1",
            )
            assert learned == "Human-verified: Built bare-metal STM32 OTA bootloader & DMA logger."

            ledger_path = Path(submit_data["ledger_path"])
            assert ledger_path.is_file()
            ledger_text = ledger_path.read_text(encoding="utf-8")
            assert "Acme Silicon" in ledger_text
            assert "SUBMITTED" in ledger_text
            assert secret not in ledger_text

            # 7. Verify human Submit click works in Chromium after Tier 2 teardown
            async with async_playwright() as p:
                browser = await p.chromium.connect_over_cdp(browser_manager.cdp_url)
                try:
                    page = next(
                        pg
                        for ctx in browser.contexts
                        for pg in ctx.pages
                        if "greenhouse_mock.html" in pg.url
                    )
                    await page.locator("#submit_app").click()
                    assert await page.evaluate("() => window.__submitted") is True
                finally:
                    await browser.close()
    finally:
        sse_task.cancel()
        try:
            await sse_task
        except asyncio.CancelledError:
            pass
        await browser_manager.close()


@pytest.mark.live_local
@pytest.mark.asyncio
async def test_live_local_ollama_gatekeeper_and_keep_alive(
    request: pytest.FixtureRequest,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
):
    _require_live_local(request)

    settings, _sf, profile_store, _ms, _cs = _setup_isolated_stores(tmp_path, monkeypatch)

    # Confirm local Ollama daemon is up before calling Gatekeeper
    async with httpx.AsyncClient(timeout=5.0, trust_env=False) as probe:
        tags_resp = await probe.get(f"{settings.ollama_base_url}/api/tags")
        assert tags_resp.status_code == 200
        model_names = [m.get("name", "") for m in tags_resp.json().get("models", [])]
        assert any(settings.ollama_reasoning_model in name for name in model_names), (
            f"Expected {settings.ollama_reasoning_model} in local Ollama tags: {model_names}"
        )

    # Allow 180s for cold load of 36 GB qwen4:35b-a3b on 16 GB VRAM + RAM offload
    orig_async_client = httpx.AsyncClient

    class _GenerousTimeoutClient(orig_async_client):
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            if kwargs.get("timeout") == 120.0:
                kwargs["timeout"] = 180.0
            super().__init__(*args, **kwargs)

    monkeypatch.setattr("app.services.llm_client.httpx.AsyncClient", _GenerousTimeoutClient)

    llm_client = OllamaClient(settings=settings)
    gatekeeper = Gatekeeper(llm_client=llm_client, profile_store=profile_store, threshold=70)

    started = time.perf_counter()
    try:
        result = await gatekeeper.evaluate(
            job_title="Embedded Firmware Engineering Co-op (4 Months)",
            company="Tenstorrent",
            jd_text=_SAMPLE_FIRMWARE_JD,
        )
    except httpx.HTTPStatusError as exc:
        if exc.response.status_code != 500:
            raise
        print("\n[live_local] Ollama returned 500 on initial 36GB cold load; retrying once...")
        await asyncio.sleep(2.0)
        started = time.perf_counter()
        result = await gatekeeper.evaluate(
            job_title="Embedded Firmware Engineering Co-op (4 Months)",
            company="Tenstorrent",
            jd_text=_SAMPLE_FIRMWARE_JD,
        )
    elapsed_s = time.perf_counter() - started

    print(
        f"\n[live_local] qwen4:35b-a3b Gatekeeper elapsed={elapsed_s:.2f}s "
        f"decision={result.decision} fit_score={result.fit_score} "
        f"term_months={result.term_months} tier={result.career_ops_tier}"
    )

    assert result.decision == "READY_FOR_REVIEW"
    assert result.fit_score >= 70
    assert result.term_months == "4"
    assert result.term_unknown is False

    ps_proc = subprocess.run(
        ["ollama", "ps"],
        capture_output=True,
        text=True,
        check=False,
    )
    print(f"[live_local] ollama ps after Gatekeeper:\n{ps_proc.stdout.strip()}")
    assert ps_proc.returncode == 0
    assert "qwen4:35b-a3b" in ps_proc.stdout
    assert "minute" in ps_proc.stdout.lower()


@pytest.mark.live_local
@pytest.mark.asyncio
async def test_live_local_two_tier_cdp_fill_and_submit_blocker(
    request: pytest.FixtureRequest,
    tmp_path: Path,
    monkeypatch: pytest.MonkeyPatch,
    fixture_base_url: str,
):
    _require_live_local(request)

    settings, session_factory, profile_store, memory_store, credential_store = (
        _setup_isolated_stores(tmp_path, monkeypatch)
    )

    with session_factory() as session:
        job = Job(
            url=f"{fixture_base_url}/greenhouse_mock.html",
            title="Embedded Firmware Engineering Co-op (4 Months)",
            company="Acme Silicon",
            ats_type="greenhouse",
            status=JobStatus.READY_FOR_REVIEW.value,
            drafted_answers_json=(
                '[{"question": "Why do you want to work on embedded firmware here?", '
                '"answer": "Built bare-metal STM32 OTA bootloader and DMA telemetry logger."}]'
            ),
        )
        session.add(job)
        session.commit()
        session.refresh(job)
        job_id = job.id

    browser_manager = BrowserManager(
        cdp_port=settings.cdp_port,
        user_data_dir=tmp_path / "browser_profile",
        headless=True,
    )
    tier1_filler = Tier1PlaywrightFiller(
        memory_store=memory_store,
        credential_store=credential_store,
    )

    from browser_use import ChatOpenAI as OrigChatOpenAI

    class _FastChatOpenAI(OrigChatOpenAI):
        def __init__(self, *args: Any, **kwargs: Any) -> None:
            kwargs.setdefault("reasoning_effort", "none")
            super().__init__(*args, **kwargs)

    monkeypatch.setattr("app.services.auto_apply.tier2_browser_use.ChatOpenAI", _FastChatOpenAI)

    tier2_runner = Tier2BrowserUseRunner(settings=settings)
    orig_build_prompt = tier2_runner.build_task_prompt

    def _build_repl_prompt(*args: Any, **kwargs: Any) -> str:
        base_prompt = orig_build_prompt(*args, **kwargs)
        return (
            f"{base_prompt}\n"
            "Execution note: Call the python tool (not finish_from_repl) to run js(...) that sets each "
            "remaining field's DOM .value (e.g. textarea#custom_motivation) and dispatches input/change events, "
            "verify the DOM value with js(...), and only then call finish. Never click any Submit button."
        )

    monkeypatch.setattr(tier2_runner, "build_task_prompt", _build_repl_prompt)
    orchestrator = AutoApplyOrchestrator(
        browser_manager=browser_manager,
        tier1_filler=tier1_filler,
        tier2_runner=tier2_runner,
        profile_store=profile_store,
        memory_store=memory_store,
        credential_store=credential_store,
        notifier=lambda _t, _m: None,
    )

    events: list[dict[str, Any]] = []
    tier2_started_at: float | None = None
    tier2_elapsed_s: float | None = None

    async def _collect_sse() -> None:
        nonlocal tier2_started_at, tier2_elapsed_s
        async for ev in orchestrator.subscribe_events():
            events.append(ev)
            if ev["stage"] == "tier2_start":
                tier2_started_at = time.perf_counter()
            elif ev["stage"] in {"awaiting_submit", "guardrail_triggered"} and tier2_started_at is not None:
                if tier2_elapsed_s is None:
                    tier2_elapsed_s = time.perf_counter() - tier2_started_at

    sse_task = asyncio.create_task(_collect_sse())
    await asyncio.sleep(0)

    try:
        total_started = time.perf_counter()
        final_status = await orchestrator.run_job(job_id, session_factory)
        total_elapsed_s = time.perf_counter() - total_started

        tier1_done_ev = next(ev for ev in events if ev["stage"] == "tier1_done")
        tier1_ms = int(tier1_done_ev["data"]["elapsed_ms"])
        awaiting_ev = next(ev for ev in events if ev["stage"] == "awaiting_submit")

        print(
            f"\n[live_local] Two-Tier CDP run: tier1_ms={tier1_ms}ms "
            f"tier2_s={tier2_elapsed_s:.2f}s total_s={total_elapsed_s:.2f}s "
            f"status={final_status.value} guardrail_triggered={awaiting_ev['data'].get('guardrail_triggered')} "
            f"actions_taken={awaiting_ev['data'].get('actions_taken')}"
        )

        assert final_status == JobStatus.AWAITING_SUBMIT
        assert tier1_ms < 3000

        with session_factory() as session:
            db_job = session.get(Job, job_id)
            assert db_job is not None
            assert db_job.status == JobStatus.AWAITING_SUBMIT.value

        # Verify Submit was NEVER triggered by Tier 2 and human Submit works after teardown
        async with async_playwright() as p:
            browser = await p.chromium.connect_over_cdp(browser_manager.cdp_url)
            try:
                page = next(
                    pg
                    for ctx in browser.contexts
                    for pg in ctx.pages
                    if "greenhouse_mock.html" in pg.url
                )
                assert await page.evaluate("() => window.__submitted") is False
                assert await page.locator("#first_name").input_value() == "Alex"
                assert await page.locator("#custom_motivation").input_value() != ""

                await page.locator("#submit_app").click()
                assert await page.evaluate("() => window.__submitted") is True
            finally:
                await browser.close()

        ps_proc = subprocess.run(
            ["ollama", "ps"],
            capture_output=True,
            text=True,
            check=False,
        )
        print(f"[live_local] ollama ps after Tier 2:\n{ps_proc.stdout.strip()}")
    finally:
        sse_task.cancel()
        try:
            await sse_task
        except asyncio.CancelledError:
            pass
        await browser_manager.close()
