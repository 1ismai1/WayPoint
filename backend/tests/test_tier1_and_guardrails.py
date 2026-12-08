import functools
import http.server
import socket
import socketserver
import threading
from pathlib import Path

import httpx
import keyring
import pytest
from playwright.async_api import async_playwright

from app.db.session import init_db
from app.services.auto_apply.browser_manager import BrowserManager
from app.services.auto_apply.guardrails import detect_otp_or_captcha, is_submit_control
from app.services.auto_apply.tier1_playwright import (
    Tier1PlaywrightFiller,
    Tier1Result,
    _resolve_profile_value,
    capture_user_interventions,
)
from app.services.credential_store import CredentialStore
from app.services.memory_store import MemoryStore
from app.services.profile_store import CandidateProfile

FIXTURES_DIR = Path(__file__).resolve().parent / "fixtures"


class _QuietHandler(http.server.SimpleHTTPRequestHandler):
    def log_message(self, format: str, *args) -> None:  # noqa: A002
        return


class _ThreadingHTTPServer(socketserver.ThreadingMixIn, http.server.HTTPServer):
    daemon_threads = True


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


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


@pytest.fixture()
def test_stores(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    db_path = tmp_path / "tier1_test.db"
    session_factory = init_db(db_path)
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
    return memory_store, credential_store


@pytest.fixture()
def sample_pdf(tmp_path: Path) -> Path:
    pdf_path = tmp_path / "resume.pdf"
    pdf_path.write_bytes(b"%PDF-1.4\n1 0 obj\n<<>>\nendobj\ntrailer\n<<>>\n%%EOF\n")
    return pdf_path


@pytest.fixture()
def sample_profile() -> CandidateProfile:
    return CandidateProfile(
        full_name="Alex Test",
        first_name="Alex",
        last_name="Test",
        email="candidate@example.com",
        phone="+1-555-010-9999",
        github_url="https://github.com/alex-example",
        portfolio_url="https://alex-example.dev",
        work_authorization_canada=True,
    )


async def _cdp_is_up(port: int) -> bool:
    try:
        async with httpx.AsyncClient(timeout=1.0, trust_env=False) as client:
            resp = await client.get(f"http://127.0.0.1:{port}/json/version")
            return resp.status_code == 200
    except Exception:
        return False


@pytest.mark.asyncio
async def test_browser_manager_recovers_dead_cdp_and_releases_lock_on_error(
    tmp_path: Path,
):
    port = _free_port()
    manager = BrowserManager(
        cdp_port=port,
        user_data_dir=tmp_path / "browser_profile",
        headless=True,
    )
    try:
        # 1. Lock must be released even if caller raises inside acquire_session()
        with pytest.raises(RuntimeError, match="boom"):
            async with manager.acquire_session() as cdp_url:
                assert cdp_url == f"http://127.0.0.1:{port}"
                assert manager._lock.locked()
                assert await _cdp_is_up(port)
                raise RuntimeError("boom")

        assert not manager._lock.locked()

        # 2. Simulate crashed/dead Chromium subprocess while manager still exists
        assert manager._process is not None
        manager._process.kill()
        manager._process.wait(timeout=5)
        assert not await _cdp_is_up(port)

        # 3. Subsequent acquire_session() must recover by relaunching Chromium
        async with manager.acquire_session() as recovered_url:
            assert recovered_url == f"http://127.0.0.1:{port}"
            assert await _cdp_is_up(port)

        assert not manager._lock.locked()
    finally:
        await manager.close()


@pytest.mark.asyncio
async def test_tier1_greenhouse_fills_fields_and_uploads_pdf_under_3s(
    tmp_path: Path,
    fixture_base_url: str,
    test_stores,
    sample_pdf: Path,
    sample_profile: CandidateProfile,
):
    memory_store, credential_store = test_stores
    port = _free_port()
    manager = BrowserManager(
        cdp_port=port,
        user_data_dir=tmp_path / "browser_profile",
        headless=True,
    )
    try:
        filler = Tier1PlaywrightFiller(memory_store, credential_store)
        async with manager.acquire_session() as cdp_url:
            result = await filler.fill(
                cdp_url=cdp_url,
                job_url=f"{fixture_base_url}/greenhouse_mock.html",
                ats_type="greenhouse",
                resume_path=sample_pdf,
                profile=sample_profile,
                tenant_host="boards.greenhouse.io",
            )

        assert isinstance(result, Tier1Result)
        assert result.auth_pause_reason is None
        assert result.elapsed_ms < 3000
        assert result.filled_count >= 6
        assert any(
            "embedded firmware" in (f.get("label") or "").lower()
            for f in result.remaining_fields
        )

        # Every Tier 1 fill lands in the local training log, tagged tier 1.
        from app.services import training_data

        logged = [r for r in training_data.read_jsonl("fields.jsonl") if r["kind"] == "fill"]
        assert len(logged) >= 5
        assert {r["tier"] for r in logged} == {1}
        assert any(r["answer"] == "Alex" and r["source"] == "profile" for r in logged)

        # CDP endpoint must remain alive after Tier1 disconnects its Playwright handle
        assert await _cdp_is_up(port)

        async with async_playwright() as p:
            browser = await p.chromium.connect_over_cdp(f"http://127.0.0.1:{port}")
            try:
                page = next(
                    pg
                    for ctx in browser.contexts
                    for pg in ctx.pages
                    if "greenhouse_mock.html" in pg.url
                )
                assert await page.locator("#first_name").input_value() == "Alex"
                assert await page.locator("#last_name").input_value() == "Test"
                assert (
                    await page.locator("#email").input_value()
                    == "candidate@example.com"
                )
                assert await page.locator("#phone").input_value() == "5550109999"
                assert (
                    await page.locator("#github_url").input_value()
                    == "https://github.com/alex-example"
                )
                assert await page.locator("#work_auth_canada").input_value() == "Yes"
                uploaded = await page.locator("#resume_file").evaluate(
                    "el => el.files && el.files[0] ? el.files[0].name : ''"
                )
                assert uploaded == "resume.pdf"
                assert await page.evaluate("() => window.__submitted") is False
            finally:
                await browser.close()
    finally:
        await manager.close()


@pytest.mark.asyncio
async def test_workday_next_allowed_on_step_1_blocked_on_review_step(
    tmp_path: Path,
    fixture_base_url: str,
    test_stores,
    sample_pdf: Path,
    sample_profile: CandidateProfile,
):
    # Guardrail unit checks (Review Focus #5)
    assert (
        is_submit_control(
            "Save and Continue",
            automation_id="bottom-navigation-next-button",
            step_name="My Information",
        )
        is False
    )
    assert (
        is_submit_control(
            "Next",
            automation_id="bottom-navigation-next-button",
            step_name="My Information",
        )
        is False
    )
    assert (
        is_submit_control(
            "Next",
            automation_id="bottom-navigation-next-button",
            step_name="Review",
        )
        is True
    )
    assert (
        is_submit_control(
            "Submit",
            automation_id="bottom-navigation-next-button",
            step_name="Review",
        )
        is True
    )
    assert is_submit_control("Submit Application") is True
    assert is_submit_control("Apply Now") is True
    assert is_submit_control("Send Application") is True
    assert is_submit_control("Confirm Submission") is True
    assert is_submit_control("Finish", control_type="submit") is True
    assert (
        is_submit_control("Continue", control_type="submit", step_name="My Information")
        is False
    )

    memory_store, credential_store = test_stores
    port = _free_port()
    manager = BrowserManager(
        cdp_port=port,
        user_data_dir=tmp_path / "browser_profile",
        headless=True,
    )
    try:
        filler = Tier1PlaywrightFiller(memory_store, credential_store)
        async with manager.acquire_session() as cdp_url:
            result = await filler.fill(
                cdp_url=cdp_url,
                job_url=f"{fixture_base_url}/workday_mock.html",
                ats_type="workday",
                resume_path=sample_pdf,
                profile=sample_profile,
                tenant_host="nvidia.wd5.myworkdayjobs.com",
            )

        assert result.reached_review_step is True
        assert result.auth_pause_reason is None
        assert result.filled_count >= 5

        async with async_playwright() as p:
            browser = await p.chromium.connect_over_cdp(f"http://127.0.0.1:{port}")
            try:
                page = next(
                    pg
                    for ctx in browser.contexts
                    for pg in ctx.pages
                    if "workday_mock.html" in pg.url
                )
                assert await page.evaluate("() => window.__currentStep") == "Review"
                assert await page.evaluate("() => window.__submitted") is False
            finally:
                await browser.close()
    finally:
        await manager.close()


@pytest.mark.asyncio
async def test_tier1_auto_signs_in_with_keyring_and_pauses_only_on_otp_or_captcha(
    tmp_path: Path,
    fixture_base_url: str,
    test_stores,
    sample_pdf: Path,
    sample_profile: CandidateProfile,
):
    memory_store, credential_store = test_stores
    credential_store.set_credentials(
        "127.0.0.1", "candidate@example.com", "super-secret-ats-pass"
    )

    port = _free_port()
    manager = BrowserManager(
        cdp_port=port,
        user_data_dir=tmp_path / "browser_profile",
        headless=True,
    )
    try:
        filler = Tier1PlaywrightFiller(memory_store, credential_store)
        async with manager.acquire_session() as cdp_url:
            result = await filler.fill(
                cdp_url=cdp_url,
                job_url=f"{fixture_base_url}/otp_gate_mock.html",
                ats_type="workday",
                resume_path=sample_pdf,
                profile=sample_profile,
                tenant_host="127.0.0.1",
            )

        assert result.auth_pause_reason == "otp"

        async with async_playwright() as p:
            browser = await p.chromium.connect_over_cdp(f"http://127.0.0.1:{port}")
            try:
                page = next(
                    pg
                    for ctx in browser.contexts
                    for pg in ctx.pages
                    if "otp_gate_mock.html" in pg.url
                )
                assert await page.evaluate("() => window.__signInAttempted") is True
                assert (
                    await page.evaluate("() => window.__signedInEmail")
                    == "candidate@example.com"
                )
                assert await page.evaluate("() => window.__signedInHasPassword") is True
                assert await page.locator("#otp-input").is_visible() is True

                # Verify CAPTCHA detection ignores hidden ancestor containers
                captcha_page = await browser.contexts[0].new_page()
                await captcha_page.set_content(
                    '<section style="display:none"><div class="cf-turnstile" data-sitekey="abc"></div></section>'
                )
                assert await detect_otp_or_captcha(captcha_page) is None

                # Verify visible CAPTCHA widget is detected
                await captcha_page.set_content(
                    '<div class="cf-turnstile" data-sitekey="abc"></div>'
                )
                assert await detect_otp_or_captcha(captcha_page) == "captcha"
                await captcha_page.close()
            finally:
                await browser.close()
    finally:
        await manager.close()


@pytest.mark.asyncio
async def test_dom_readback_handles_closed_tab_gracefully(
    tmp_path: Path,
    fixture_base_url: str,
    test_stores,
    sample_pdf: Path,
    sample_profile: CandidateProfile,
):
    memory_store, credential_store = test_stores
    port = _free_port()
    manager = BrowserManager(
        cdp_port=port,
        user_data_dir=tmp_path / "browser_profile",
        headless=True,
    )
    job_url = f"{fixture_base_url}/greenhouse_mock.html"
    try:
        filler = Tier1PlaywrightFiller(memory_store, credential_store)
        async with manager.acquire_session() as cdp_url:
            await filler.fill(
                cdp_url=cdp_url,
                job_url=job_url,
                ats_type="greenhouse",
                resume_path=sample_pdf,
                profile=sample_profile,
                tenant_host="boards.greenhouse.io",
            )

            # Simulate human manually answering remaining screening question + typing a password
            async with async_playwright() as p:
                browser = await p.chromium.connect_over_cdp(cdp_url)
                try:
                    page = next(
                        pg
                        for ctx in browser.contexts
                        for pg in ctx.pages
                        if "greenhouse_mock.html" in pg.url
                    )
                    await page.locator("#custom_motivation").fill(
                        "Built bare-metal STM32 OTA bootloader and custom Altium PCBs."
                    )
                    await page.locator("#internal_pin").fill("secret-pin-999")
                    # Add an untouched optional <select> with empty value and placeholder text
                    await page.evaluate(
                        """() => {
                            const form = document.getElementById('application_form');
                            const wrap = document.createElement('div');
                            wrap.innerHTML = '<label for="optional_ref">Referral Source</label>'
                              + '<select id="optional_ref" name="optional_ref">'
                              + '<option value="">-- Select --</option>'
                              + '<option value="linkedin">LinkedIn</option>'
                              + '</select>';
                            form.appendChild(wrap);
                        }"""
                    )
                finally:
                    await browser.close()

            captured = await capture_user_interventions(
                cdp_url=cdp_url,
                job_url_prefix=job_url,
                memory_store=memory_store,
                ats_scope="greenhouse",
            )
            assert len(captured) >= 1
            assert (
                memory_store.lookup_best(
                    "Why do you want to work on embedded firmware here?",
                    ats_scope="greenhouse",
                )
                == "Built bare-metal STM32 OTA bootloader and custom Altium PCBs."
            )
            all_stored = " ".join(
                f"{e.question_text} {e.answer}" for e in memory_store.list_all()
            )
            assert "secret-pin-999" not in all_stored
            assert "-- Select --" not in all_stored
            assert memory_store.lookup_best("Referral Source", ats_scope="greenhouse") is None

            # Close the tab and ensure DOM readback returns [] cleanly without raising
            async with async_playwright() as p:
                browser = await p.chromium.connect_over_cdp(cdp_url)
                try:
                    for ctx in browser.contexts:
                        for pg in list(ctx.pages):
                            if "greenhouse_mock.html" in pg.url:
                                await pg.close()
                finally:
                    await browser.close()

            after_tab_closed = await capture_user_interventions(
                cdp_url=cdp_url,
                job_url_prefix=job_url,
                memory_store=memory_store,
                ats_scope="greenhouse",
            )
            assert after_tab_closed == []
    finally:
        await manager.close()

    # After entire browser closed, DOM readback must still return [] gracefully
    after_browser_closed = await capture_user_interventions(
        cdp_url=f"http://127.0.0.1:{port}",
        job_url_prefix=job_url,
        memory_store=memory_store,
        ats_scope="greenhouse",
    )
    assert after_browser_closed == []


@pytest.mark.asyncio
async def test_tier1_icims_fills_inside_iframe(
    tmp_path: Path,
    fixture_base_url: str,
    test_stores,
    sample_pdf: Path,
    sample_profile: CandidateProfile,
):
    memory_store, credential_store = test_stores
    port = _free_port()
    manager = BrowserManager(
        cdp_port=port,
        user_data_dir=tmp_path / "browser_profile",
        headless=True,
    )
    try:
        filler = Tier1PlaywrightFiller(memory_store, credential_store)
        async with manager.acquire_session() as cdp_url:
            result = await filler.fill(
                cdp_url=cdp_url,
                job_url=f"{fixture_base_url}/icims_mock.html",
                ats_type="amd_icims",
                resume_path=sample_pdf,
                profile=sample_profile,
                tenant_host="careers.amd.com",
            )

        assert result.auth_pause_reason is None
        assert result.filled_count >= 5

        async with async_playwright() as p:
            browser = await p.chromium.connect_over_cdp(f"http://127.0.0.1:{port}")
            try:
                page = next(
                    pg
                    for ctx in browser.contexts
                    for pg in ctx.pages
                    if "icims_mock.html" in pg.url
                )
                frame = page.frame_locator("#icims_content_iframe")
                assert await frame.locator("#icims_first_name").input_value() == "Alex"
                assert await frame.locator("#icims_last_name").input_value() == "Test"
                assert (
                    await frame.locator("#icims_email").input_value()
                    == "candidate@example.com"
                )
                uploaded = await frame.locator("#icims_resume").evaluate(
                    "el => el.files && el.files[0] ? el.files[0].name : ''"
                )
                assert uploaded == "resume.pdf"
                assert await page.evaluate("() => window.__submitted") is False
            finally:
                await browser.close()
    finally:
        await manager.close()


def test_resolve_profile_value_avoids_address_substring_collisions():
    profile = CandidateProfile(
        city="Waterloo",
        province_state="ON",
        country="Canada",
        work_authorization_us=False,
        requires_sponsorship_us=True,
        requires_sponsorship=False,
        ethnicity="Prefer not to say",
    )
    assert (
        _resolve_profile_value(
            {"label": "Are you legally authorized to work in the United States?"},
            profile,
        )
        == "No"
    )
    assert (
        _resolve_profile_value(
            {"label": "Will you require visa sponsorship in the United States?"},
            profile,
        )
        == "Yes"
    )
    assert (
        _resolve_profile_value(
            {"label": "Do you require sponsorship in this country?"},
            profile,
        )
        == "No"
    )
    assert _resolve_profile_value({"label": "Ethnicity"}, profile) == "Prefer not to say"
    assert _resolve_profile_value({"label": "City"}, profile) == "Waterloo"
    assert _resolve_profile_value({"label": "State / Province"}, profile) == "ON"


@pytest.mark.asyncio
async def test_tier1_checkbox_filled_and_required_unchecked_reported(
    tmp_path: Path,
    test_stores,
    sample_pdf: Path,
    sample_profile: CandidateProfile,
):
    memory_store, credential_store = test_stores
    html_file = tmp_path / "checkbox_form.html"
    html_file.write_text(
        """<!DOCTYPE html>
        <html><body><form>
          <label for="coop_cb">Are you currently enrolled in a co-op program?</label>
          <input id="coop_cb" type="checkbox" required />
          <label for="consent_cb">I agree to the privacy policy *</label>
          <input id="consent_cb" type="checkbox" required />
        </form></body></html>""",
        encoding="utf-8",
    )
    port = _free_port()
    manager = BrowserManager(
        cdp_port=port,
        user_data_dir=tmp_path / "browser_profile",
        headless=True,
    )
    try:
        filler = Tier1PlaywrightFiller(memory_store, credential_store)
        async with manager.acquire_session() as cdp_url:
            result = await filler.fill(
                cdp_url=cdp_url,
                job_url=html_file.as_uri(),
                ats_type="generic",
                resume_path=sample_pdf,
                profile=sample_profile,
                tenant_host="example.com",
            )

        assert result.filled_count == 1
        assert any(
            "privacy policy" in (f.get("label") or "").lower()
            for f in result.remaining_fields
        )
        async with async_playwright() as p:
            browser = await p.chromium.connect_over_cdp(f"http://127.0.0.1:{port}")
            try:
                page = next(
                    pg
                    for ctx in browser.contexts
                    for pg in ctx.pages
                    if "checkbox_form.html" in pg.url
                )
                assert await page.locator("#coop_cb").is_checked() is True
                assert await page.locator("#consent_cb").is_checked() is False
            finally:
                await browser.close()
    finally:
        await manager.close()
