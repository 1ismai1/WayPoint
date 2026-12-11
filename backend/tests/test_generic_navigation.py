"""Generic sites: click Apply (incl. new tabs), sign in, step through Next pages,
and never press the final Submit / Apply-now-on-a-form button."""

import functools
import http.server
import socket
import socketserver
import threading
from pathlib import Path

import keyring
import pytest
from playwright.async_api import async_playwright

from app.db.session import init_db
from app.services.ats_detector import detect_ats
from app.services.auto_apply.browser_manager import BrowserManager
from app.services.auto_apply.guardrails import is_entry_apply_control, is_submit_control
from app.services.auto_apply.tier1_playwright import Tier1PlaywrightFiller
from app.services.auto_apply.tier2_browser_use import (
    GuardedController,
    SubmitGuardrailTriggered,
    check_dom_guard_triggered,
    install_dom_submit_guard,
)
from app.services.credential_store import CredentialStore
from app.services.memory_store import MemoryStore
from app.services.profile_store import CandidateProfile

FIXTURES_DIR = Path(__file__).resolve().parent / "fixtures"


class _QuietHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, format: str, *args) -> None:  # noqa: A002
        return


class _Server(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


@pytest.fixture()
def base_url():
    handler = functools.partial(_QuietHandler, directory=str(FIXTURES_DIR))
    server = _Server(("127.0.0.1", 0), handler)
    thread = threading.Thread(target=server.serve_forever, daemon=True)
    thread.start()
    try:
        yield f"http://127.0.0.1:{server.server_address[1]}"
    finally:
        server.shutdown()
        server.server_close()


@pytest.fixture()
def stores(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    vault: dict[tuple[str, str], str] = {}
    monkeypatch.setattr(keyring, "set_password", lambda s, u, p: vault.__setitem__((s, u), p))
    monkeypatch.setattr(keyring, "get_password", lambda s, u: vault.get((s, u)))
    monkeypatch.setattr(keyring, "delete_password", lambda s, u: vault.pop((s, u), None))
    monkeypatch.delenv("ATS_DEFAULT_EMAIL", raising=False)
    monkeypatch.delenv("ATS_DEFAULT_PASSWORD", raising=False)
    memory = MemoryStore(init_db(tmp_path / "nav.db"))
    creds = CredentialStore(env_file=tmp_path / "missing.env")
    return memory, creds


@pytest.fixture()
def resume(tmp_path: Path) -> Path:
    pdf = tmp_path / "resume.pdf"
    pdf.write_bytes(b"%PDF-1.4\n%%EOF\n")
    return pdf


@pytest.fixture()
def profile() -> CandidateProfile:
    return CandidateProfile(
        full_name="Alex Test",
        first_name="Alex",
        last_name="Test",
        email="candidate@example.com",
        phone="+1-555-010-9999",
    )


async def _run_fill(tmp_path, stores, resume, profile, url, tenant="127.0.0.1"):
    memory, creds = stores
    port = _free_port()
    manager = BrowserManager(
        cdp_port=port, user_data_dir=tmp_path / "bp", headless=True
    )
    filler = Tier1PlaywrightFiller(memory, creds)
    async with manager.acquire_session() as cdp_url:
        result = await filler.fill(
            cdp_url=cdp_url,
            job_url=url,
            ats_type=detect_ats(url),
            resume_path=resume,
            profile=profile,
            tenant_host=tenant,
        )
    return manager, port, result


async def _page_with(port: int, fragment: str):
    p = await async_playwright().start()
    browser = await p.chromium.connect_over_cdp(f"http://127.0.0.1:{port}")
    page = next(
        pg for ctx in browser.contexts for pg in ctx.pages if fragment in pg.url
    )
    return p, browser, page


# ---- pure guardrail rules -------------------------------------------------


def test_entry_apply_only_allowed_on_pages_without_a_form():
    assert is_entry_apply_control("Apply now", page_has_form_fields=False)
    assert is_entry_apply_control("Apply for this job", page_has_form_fields=False)
    assert is_entry_apply_control("Start application ›", page_has_form_fields=False)
    assert is_entry_apply_control("I’m interested", page_has_form_fields=False)
    # Same words on a form page or review step could send the application.
    assert not is_entry_apply_control("Apply now", page_has_form_fields=True)
    assert not is_entry_apply_control(
        "Apply", page_has_form_fields=False, step_name="Review your application"
    )
    assert not is_entry_apply_control("Submit application", page_has_form_fields=False)
    # The plain Submit rule is unchanged.
    assert is_submit_control("Apply now")


def test_ukg_ultipro_hosts_detected():
    assert detect_ats(
        "https://recruiting.ultipro.ca/HAM5000HAMM/JobBoard/x/OpportunityDetail?opportunityId=1"
    ) == "ukg"
    assert detect_ats("https://recruiting.ultipro.com/SHE1011SPHS/JobBoard/y") == "ukg"
    assert detect_ats("https://abmgrp.rec.pro.ukg.net/ATL1013ABMG/JobBoard/z") == "ukg"
    assert detect_ats("https://example.com/careers") == "generic"


def test_navigator_controller_allows_entry_but_still_blocks_submit():
    nav = GuardedController(allow_entry_apply=True)
    assert "allowed" in nav._guarded_click_result("Apply now").extracted_content
    with pytest.raises(SubmitGuardrailTriggered):
        nav._guarded_click_result("Submit application")
    filler = GuardedController()
    with pytest.raises(SubmitGuardrailTriggered):
        filler._guarded_click_result("Apply now")


# ---- Tier 1 end to end ----------------------------------------------------


@pytest.mark.asyncio
async def test_clicks_apply_into_new_tab_then_next_and_stops_before_submit(
    tmp_path, base_url, stores, resume, profile
):
    manager, port, result = await _run_fill(
        tmp_path, stores, resume, profile, f"{base_url}/generic_job_posting.html"
    )
    try:
        assert result.auth_pause_reason is None
        assert result.page_url and "generic_apply_step2.html" in result.page_url
        # step 1: first/last/email, step 2: phone + resume
        assert result.filled_count >= 5
        assert result.remaining_fields == []

        p, browser, page = await _page_with(port, "generic_apply_step2.html")
        try:
            assert "first_name=Alex" in page.url  # step 1 really went through Next
            assert await page.locator("#tel").input_value() == "5550109999"
            assert await page.evaluate("() => window.__submitted") is False
        finally:
            await browser.close()
            await p.stop()
    finally:
        await manager.close()


@pytest.mark.asyncio
async def test_signs_in_with_catch_all_login_after_apply(
    tmp_path, base_url, stores, resume, profile
):
    _, creds = stores
    creds.set_credentials("everything", "candidate@example.com", "pw-not-printed")
    manager, port, result = await _run_fill(
        tmp_path, stores, resume, profile, f"{base_url}/generic_signin_posting.html"
    )
    try:
        assert result.auth_pause_reason is None
        assert result.page_url and "generic_apply_step2.html" in result.page_url
    finally:
        await manager.close()


@pytest.mark.asyncio
async def test_login_wall_without_saved_login_pauses_for_human(
    tmp_path, base_url, stores, resume, profile
):
    manager, port, result = await _run_fill(
        tmp_path, stores, resume, profile, f"{base_url}/generic_signin_posting.html"
    )
    try:
        assert result.auth_pause_reason == "sign_in"
        assert result.page_url and "generic_signin.html" in result.page_url
    finally:
        await manager.close()


@pytest.mark.asyncio
async def test_apply_now_on_a_form_page_is_never_clicked(
    tmp_path, base_url, stores, resume, profile
):
    manager, port, result = await _run_fill(
        tmp_path, stores, resume, profile, f"{base_url}/generic_apply_now_final.html"
    )
    try:
        assert result.filled_count == 2
        p, browser, page = await _page_with(port, "generic_apply_now_final.html")
        try:
            assert await page.evaluate("() => window.__submitted") is False
        finally:
            await browser.close()
            await p.stop()
    finally:
        await manager.close()


# ---- DOM guard used by the browser-use agent ------------------------------


@pytest.mark.asyncio
async def test_dom_guard_lets_apply_open_form_but_blocks_it_on_a_form(base_url):
    async with async_playwright() as p:
        browser = await p.chromium.launch(args=["--no-sandbox"])
        try:
            page = await browser.new_page()
            await page.goto(f"{base_url}/generic_job_posting.html")
            await install_dom_submit_guard(page)
            async with page.context.expect_page() as new_tab:
                await page.click("#apply-btn")
            await (await new_tab.value).close()
            await check_dom_guard_triggered(page)  # no raise: entry click allowed

            await page.goto(f"{base_url}/generic_apply_now_final.html")
            await install_dom_submit_guard(page)
            await page.click("button")
            assert await page.evaluate("() => window.__submitted") is False
            with pytest.raises(SubmitGuardrailTriggered):
                await check_dom_guard_triggered(page)
        finally:
            await browser.close()


# ---- orchestrator: agent finds the Apply button Tier 1 didn't know ----------


@pytest.mark.asyncio
async def test_orchestrator_runs_navigator_when_no_form_then_refills(
    tmp_path, monkeypatch
):
    from app.config import Settings
    from app.db.models import Job, JobStatus
    from app.services.auto_apply import (
        AutoApplyOrchestrator,
        Tier1Result,
        Tier2BrowserUseRunner,
        Tier2Result,
    )
    from tests.test_tier2_and_orchestrator import _FakeBrowserManager, _setup_env

    session_factory, profile_store, memory_store, cred_store, job_id = _setup_env(
        tmp_path, monkeypatch
    )
    fills: list[bool] = []

    class _Tier1(Tier1PlaywrightFiller):
        async def fill(self, **kwargs) -> Tier1Result:
            fills.append(kwargs.get("reuse_open_page", False))
            if len(fills) == 1:  # job description, no recognised Apply button
                return Tier1Result(page_url="https://acme.example/jobs/1")
            return Tier1Result(filled_count=4, reached_review_step=True)

    navigated: list[str | None] = []

    class _Tier2(Tier2BrowserUseRunner):
        async def navigate_to_form(self, cdp_url, page_url=None, max_steps=8, tier=2):
            navigated.append(page_url)
            return Tier2Result(completed=True)

        async def run(self, **kwargs) -> Tier2Result:
            raise AssertionError("fill agent not needed")

    orch = AutoApplyOrchestrator(
        browser_manager=_FakeBrowserManager(),
        tier1_filler=_Tier1(memory_store, cred_store),
        tier2_runner=_Tier2(Settings()),
        profile_store=profile_store,
        memory_store=memory_store,
        credential_store=cred_store,
        notifier=lambda *_: None,
    )
    status = await orch.run_job(job_id, session_factory)

    assert navigated == ["https://acme.example/jobs/1"]
    assert fills == [False, True]  # second pass keeps working in the opened tab
    assert status == JobStatus.AWAITING_SUBMIT
    with session_factory() as s:
        assert s.get(Job, job_id).status == JobStatus.AWAITING_SUBMIT.value


@pytest.mark.asyncio
async def test_late_rendered_icon_apply_button_is_found(
    tmp_path, base_url, stores, resume, profile
):
    """UKG: "Apply now" has a Material icon ligature ("list_alt") and the page
    renders after load."""
    manager, port, result = await _run_fill(
        tmp_path, stores, resume, profile, f"{base_url}/ukg_like_posting.html"
    )
    try:
        assert result.page_url and "generic_apply_step2.html" in result.page_url
        assert any("Apply now" in n for n in result.notes)
    finally:
        await manager.close()


@pytest.mark.asyncio
async def test_dom_guard_allows_icon_apply_button_on_posting(base_url):
    async with async_playwright() as p:
        browser = await p.chromium.launch(args=["--no-sandbox"])
        try:
            page = await browser.new_page()
            await page.goto(f"{base_url}/ukg_like_posting.html")
            await page.wait_for_selector("#apply")
            await install_dom_submit_guard(page)
            await page.click("#apply")
            await page.wait_for_url("**/generic_apply_step1.html")
        finally:
            await browser.close()


def test_icon_ligature_prefix_ignored_but_risky_words_kept():
    assert is_entry_apply_control("list_alt Apply now", page_has_form_fields=False)
    assert not is_entry_apply_control("Easy Apply", page_has_form_fields=False)
    assert not is_entry_apply_control("Submit and apply", page_has_form_fields=False)


@pytest.mark.asyncio
async def test_eightfold_one_time_code_fields_are_not_an_otp_gate(
    tmp_path, base_url, stores, resume, profile
):
    """Eightfold marks phone/school with autocomplete=one-time-code: still a form, not a code screen."""
    profile.university = "University of Waterloo"
    manager, port, result = await _run_fill(
        tmp_path, stores, resume, profile, f"{base_url}/eightfold_like_apply.html"
    )
    try:
        assert result.auth_pause_reason is None
        p, browser, page = await _page_with(port, "eightfold_like_apply.html")
        try:
            assert await page.locator("#Contact_Information_firstname").input_value() == "Alex"
            assert await page.locator("#Contact_Information_phone").input_value() == "5550109999"
            assert await page.locator("#Position_Specific_Questions_QUESTION_SETUP_6_NCGSchoolName").input_value() == "University of Waterloo"
            # Styled (covered) radio still gets picked.
            assert await page.locator("#rel-yes").is_checked()
            assert await page.evaluate("() => document.getElementById('resume').files.length") == 1
            # Sponsorship answered from the question, not the "Yes" label.
            assert await page.locator('input[name="spon"][value="no"]').is_checked()
            assert not await page.locator('input[name="spon"][value="yes"]').is_checked()
            assert await page.evaluate("() => window.__submitted") is False
            # Custom dropdowns are never typed into; Tier 2 gets them.
            assert await page.locator("#cc").input_value() == ""
        finally:
            await browser.close()
            await p.stop()
        left = {f["label"]: f for f in result.remaining_fields}
        assert left["Country code"]["field_type"] == "dropdown"
        status = left["Which best describes your status?"]
        assert status["field_type"] == "radio" and len(status["options"]) == 2
        assert not any(f["field_type"] == "radio" and "sponsorship" in f["label"] for f in result.remaining_fields)
        # Tier 2/3 answers are applied by Playwright (the model only picks the option).
        memory, creds = stores
        filler = Tier1PlaywrightFiller(memory, creds)
        done = await filler.apply_answers(
            f"http://127.0.0.1:{port}", result.page_url,
            [(status, "I'm in my final year of school")],
        )
        assert done == [0]
        p, browser, page = await _page_with(port, "eightfold_like_apply.html")
        try:
            assert await page.locator('input[name="status"][value="a"]').is_checked()
        finally:
            await browser.close()
            await p.stop()
    finally:
        await manager.close()


@pytest.mark.asyncio
async def test_signin_chooser_takes_email_route_and_declines_cookies(
    tmp_path, base_url, stores, resume, profile
):
    """Workday 'Sign in with Apple / Google / email' + cookie banner (ASML)."""
    _, creds = stores
    creds.set_credentials("everything", "candidate@example.com", "pw-not-printed")
    manager, port, result = await _run_fill(
        tmp_path, stores, resume, profile, f"{base_url}/workday_like_signin_chooser.html"
    )
    try:
        assert result.auth_pause_reason is None
        assert result.page_url and "generic_apply_step2.html" in result.page_url
        assert any("Sign in with email".lower() in n.lower() for n in result.notes)
        assert any("decline" in n.lower() for n in result.notes)
        assert not any("apple" in n.lower() and "never" not in n.lower() for n in result.notes)
    finally:
        await manager.close()



@pytest.mark.asyncio
async def test_slow_signin_chooser_after_apply_manually_is_waited_for(
    tmp_path, base_url, stores, resume, profile
):
    """ASML/Workday: 'Apply Manually' opens a page that draws the Apple/Google/email
    chooser a few seconds later. Tier 1 waits for it and takes the email route
    instead of handing a blank page to the browser agents."""
    _, creds = stores
    creds.set_credentials("everything", "candidate@example.com", "pw-not-printed")
    manager, port, result = await _run_fill(
        tmp_path, stores, resume, profile, f"{base_url}/workday_like_apply_manually.html"
    )
    try:
        assert result.auth_pause_reason is None
        assert any("apply manually" in n.lower() for n in result.notes)
        assert any("sign in with email" in n.lower() for n in result.notes)
        assert result.page_url and "generic_apply_step" in result.page_url
    finally:
        await manager.close()


def test_tiers_skip_35b_when_disabled():
    from app.services.auto_apply import AutoApplyOrchestrator

    orch = AutoApplyOrchestrator.__new__(AutoApplyOrchestrator)
    orch.tier2_runner = object()
    orch.local_busy = lambda: False
    orch._gemini_key = lambda: "k"
    orch.skip_tier3 = False
    assert orch._tiers() == (2, 3, 4)
    orch.skip_tier3 = True
    assert orch._tiers() == (2, 4)
    orch._gemini_key = lambda: None
    assert orch._tiers() == (2,)


@pytest.mark.asyncio
async def test_navigation_escalates_to_tier3_after_tier2_gets_nowhere(tmp_path, monkeypatch):
    """Tier 2 (8B) can't find the form; Tier 3 (35B) does, after the 8B is unloaded."""
    from app.config import Settings
    from app.db.models import JobStatus
    from app.services.auto_apply import (
        AutoApplyOrchestrator,
        Tier1Result,
        Tier2BrowserUseRunner,
        Tier2Result,
    )
    from tests.test_tier2_and_orchestrator import _FakeBrowserManager, _setup_env

    session_factory, profile_store, memory_store, cred_store, job_id = _setup_env(
        tmp_path, monkeypatch
    )
    calls: list[str] = []

    class _Tier1(Tier1PlaywrightFiller):
        async def fill(self, **kwargs) -> Tier1Result:
            calls.append("tier1")
            if "tier3" in calls:
                return Tier1Result(filled_count=4, reached_review_step=True)
            return Tier1Result(page_url="https://acme.example/jobs/1")

    class _Tier2(Tier2BrowserUseRunner):
        async def navigate_to_form(self, cdp_url, page_url=None, max_steps=8, tier=2):
            calls.append(f"tier{tier}")
            return Tier2Result(completed=True)

        async def unload_model(self, model):
            calls.append(f"unload:{model}")

        async def run(self, **kwargs) -> Tier2Result:
            raise AssertionError("fill agent not needed")

    settings = Settings()
    orch = AutoApplyOrchestrator(
        browser_manager=_FakeBrowserManager(),
        tier1_filler=_Tier1(memory_store, cred_store),
        tier2_runner=_Tier2(settings),
        profile_store=profile_store,
        memory_store=memory_store,
        credential_store=cred_store,
        notifier=lambda *_: None,
    )
    status = await orch.run_job(job_id, session_factory)

    assert calls == [
        "tier1", "tier2", "tier1", f"unload:{settings.ollama_agent_model}", "tier3", "tier1",
    ]
    assert status == JobStatus.AWAITING_SUBMIT


@pytest.mark.asyncio
async def test_react_select_dropdowns_filled_from_profile(tmp_path, base_url, stores, resume, profile):
    """Greenhouse searchable dropdowns: open, pick the option, value shows in a div."""
    profile.university = "McMaster University"
    profile.degree = "B.Eng. Computer Engineering"
    profile.major = "Computer Engineering"
    profile.graduation_date = "2029-04"
    profile.current_employer = "The Pipes and Taps"
    profile.current_job_title = "Kitchen Aide"
    profile.current_job_start = "2025-09"
    profile.currently_employed = True
    profile.current_job_description = "Prep and plating."
    manager, port, result = await _run_fill(
        tmp_path, stores, resume, profile, f"{base_url}/greenhouse_like_selects.html"
    )
    try:
        p, browser, page = await _page_with(port, "greenhouse_like_selects.html")
        try:
            shown = await page.evaluate(
                "() => Object.fromEntries([...document.querySelectorAll('.select')].map((b) => "
                "[b.querySelector('input').id, (b.querySelector('.select__single-value')||{}).textContent || '']))"
            )
            assert await page.evaluate("() => window.__submitted") is not True
            assert await page.locator("#company-name-0").input_value() == "The Pipes and Taps"
            assert await page.locator("#title-0").input_value() == "Kitchen Aide"
            assert await page.locator("#start-year-0").input_value() == "2025"
            assert await page.locator("#end-year-0").input_value() == ""
            assert await page.locator("#current-role-0").is_checked()
            assert await page.locator("#role-desc-0").input_value() == "Prep and plating."
        finally:
            await browser.close()
            await p.stop()
        assert shown["school--0"] == "McMaster University"
        assert shown["degree--0"] == "Bachelor's Degree"
        assert shown["discipline--0"] == "Computer Engineering"
        assert shown["edu-end-month"] == "April"
        assert shown["emp-start-month"] == "September"
        assert shown["emp-end-month"] == ""  # still working there: no end date
        left = {f["id"]: f for f in result.remaining_fields}
        assert "degree--0" not in left and "emp-end-month" not in left and "end-year-0" not in left
    finally:
        await manager.close()


@pytest.mark.asyncio
async def test_fields_revealed_by_earlier_answers_get_filled(tmp_path, base_url, stores, resume, profile):
    profile.city = "Testville"
    manager, port, result = await _run_fill(
        tmp_path, stores, resume, profile, f"{base_url}/revealed_fields.html"
    )
    try:
        p, browser, page = await _page_with(port, "revealed_fields.html")
        try:
            assert await page.locator("#email").input_value() == "candidate@example.com"
            assert await page.locator("#legal_first").input_value() == profile.first_name
            assert await page.locator("#legal_city").input_value() == "Testville"
        finally:
            await browser.close()
            await p.stop()
    finally:
        await manager.close()


@pytest.mark.parametrize(
    "label",
    ["Create Account", "Sign In", "Log in", "Register", "Sign up", "Continue with Google",
     "Next", "Save and Continue", "Continue", "Verify"],
)
def test_guard_never_blocks_signin_account_or_next_buttons(label):
    from app.services.auto_apply.guardrails import is_submit_control

    assert not is_submit_control(label, control_type="submit")
    assert not is_submit_control(label, control_type="submit", step_name="My Information")


def test_guard_still_blocks_the_final_submit():
    from app.services.auto_apply.guardrails import is_submit_control

    assert is_submit_control("Submit application", control_type="submit")
    assert is_submit_control("Submit", control_type="submit", step_name="Review")
    assert is_submit_control("Send application")
    assert is_submit_control("Next", automation_id="bottom-navigation-next-button", step_name="Review")


@pytest.mark.asyncio
async def test_dom_guard_lets_create_account_click_through(base_url):
    async with async_playwright() as p:
        browser = await p.chromium.launch(args=["--no-sandbox"])
        try:
            page = await browser.new_page()
            await page.set_content(
                "<h2>Create Account</h2><form onsubmit=\"event.preventDefault(); window.__made = true;\">"
                "<input type=password><button type=submit>Create Account</button></form>"
                "<button type=submit id=final onclick=\"window.__final = true\">Submit application</button>"
            )
            await install_dom_submit_guard(page)
            await page.click("text=Create Account >> nth=1")
            assert await page.evaluate("() => window.__made") is True
            await check_dom_guard_triggered(page)  # no raise
            await page.click("#final")
            assert await page.evaluate("() => !!window.__final") is False
            with pytest.raises(SubmitGuardrailTriggered):
                await check_dom_guard_triggered(page)
        finally:
            await browser.close()


@pytest.mark.asyncio
async def test_greenhouse_redraw_after_resume_and_transcript_slot(
    tmp_path, base_url, stores, resume, profile
):
    """Tenstorrent (Greenhouse): attaching the resume re-draws the form, so the
    boxes tagged before it are new elements. The run used to wait 30s on a gone
    box and fail with a 500; the transcript slot (labelled "Attach") got the resume."""
    profile.degree = "B.Eng. Computer Engineering"
    profile.gpa = "3.7/4.0"
    manager, port, result = await _run_fill(
        tmp_path, stores, resume, profile, f"{base_url}/greenhouse_like_uploads.html"
    )
    try:
        p, browser, page = await _page_with(port, "greenhouse_like_uploads.html")
        try:
            assert await page.evaluate("() => window.__redraws") == 1
            assert await page.locator("#resume-chip").inner_text() == "resume.pdf"
            assert await page.locator("#gpa").input_value() == "3.7/4.0"
            assert await page.locator("#level").input_value() == "Bachelor's Degree"
            assert await page.evaluate("() => document.getElementById('question_9001').files.length") == 0
            assert await page.evaluate("() => document.getElementById('cover_letter').files.length") == 0
            assert await page.evaluate("() => window.__submitted") is not True
        finally:
            await browser.close()
            await p.stop()
        left = {f["id"]: f for f in result.remaining_fields}
        assert "question_9001" in left
        assert "transcript" in left["question_9001"]["label"].lower()
    finally:
        await manager.close()
