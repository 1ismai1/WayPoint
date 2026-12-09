"""Creating job-site accounts (user-approved) and finishing email verification
from the inbox, then carrying on into the application form."""

from email.message import EmailMessage

import pytest

from app.services.auto_apply.guardrails import (
    is_account_create_control,
    is_submit_control,
    is_verification_control,
)
from app.services.auto_apply.tier1_playwright import Tier1PlaywrightFiller, _generate_password
from app.services.inbox_verifier import InboxVerifier, VerificationHit, extract_verification
from tests.test_generic_navigation import (  # noqa: F401  (pytest fixtures)
    _free_port,
    _page_with,
    base_url,
    profile,
    resume,
    stores,
)


class _FakeInbox(InboxVerifier):
    def __init__(self, hit_factory):
        self.hit_factory = hit_factory
        self.calls = 0

    def is_configured(self) -> bool:
        return True

    async def wait_for_verification(self, since, tenant_host, company=None, **_):
        self.calls += 1
        return self.hit_factory()


async def _run(tmp_path, stores, resume, profile, url, inbox):
    from app.services.ats_detector import detect_ats
    from app.services.auto_apply.browser_manager import BrowserManager

    memory, creds = stores
    port = _free_port()
    manager = BrowserManager(cdp_port=port, user_data_dir=tmp_path / "bp", headless=True)
    filler = Tier1PlaywrightFiller(memory, creds, inbox_verifier=inbox)
    async with manager.acquire_session() as cdp_url:
        result = await filler.fill(
            cdp_url=cdp_url, job_url=url, ats_type=detect_ats(url),
            resume_path=resume, profile=profile, tenant_host="127.0.0.1",
        )
    return manager, port, result


# ---- rules ------------------------------------------------------------------


def test_create_and_verify_buttons_only_on_matching_pages():
    assert is_account_create_control("Create Account", page_has_password_field=True)
    assert is_account_create_control("Register", page_has_password_field=True)
    assert not is_account_create_control("Create Account", page_has_password_field=False)
    assert not is_account_create_control("Submit application", page_has_password_field=True)
    assert is_verification_control("Verify", page_has_code_field=True)
    assert not is_verification_control("Verify", page_has_code_field=False)
    assert is_submit_control("Submit application")  # unchanged


def test_generated_password_meets_usual_rules():
    pw = _generate_password()
    assert len(pw) == 16
    assert any(c.isupper() for c in pw) and any(c.islower() for c in pw)
    assert any(c.isdigit() for c in pw) and "!" in pw


def _mail(sender, subject, html="", text=""):
    msg = EmailMessage()
    msg["From"] = sender
    msg["Subject"] = subject
    msg["Date"] = "Sun, 06 Dec 2026 19:00:00 -0500"
    msg.set_content(text or "see html")
    if html:
        msg.add_alternative(html, subtype="html")
    return msg


def test_extracts_link_from_ats_email_and_ignores_other_mail():
    ukg = _mail(
        "Hammond Careers <noreply@ultipro.ca>",
        "Verify your email address",
        html='<a href="https://recruiting.ultipro.ca/HAM5000HAMM/verify?t=abc">Verify email</a>'
        '<a href="https://evil.example/verify">x</a>',
    )
    assert extract_verification(ukg, "recruiting.ultipro.ca") == VerificationHit(
        link="https://recruiting.ultipro.ca/HAM5000HAMM/verify?t=abc"
    )
    phish = _mail(
        "noreply@ultipro.ca", "Confirm your account",
        html='<a href="https://evil.example/confirm">Confirm</a>',
    )
    assert extract_verification(phish, "recruiting.ultipro.ca") is None
    news = _mail("deals@shop.example", "Big sale", text="50% off today")
    assert extract_verification(news, "recruiting.ultipro.ca") is None


def test_extracts_code_from_email():
    msg = _mail(
        "Workday <workday@myworkday.com>", "Your verification code",
        text="Your one-time verification code is: 482913. It expires in 10 minutes.",
    )
    assert extract_verification(msg, "acme.wd5.myworkdayjobs.com") == VerificationHit(code="482913")


def test_inbox_unconfigured_means_human_verifies(stores):
    _, creds = stores
    assert InboxVerifier(creds).is_configured() is False
    creds.set_credentials("inbox", "me@gmail.com", "app-pass")
    assert InboxVerifier(creds).is_configured() is True


# ---- end to end -----------------------------------------------------------


@pytest.mark.asyncio
async def test_creates_account_verifies_link_signs_in_and_fills(
    tmp_path, base_url, stores, resume, profile
):
    inbox = _FakeInbox(lambda: VerificationHit(link=f"{base_url}/acct_verified.html"))
    manager, port, result = await _run(
        tmp_path, stores, resume, profile, f"{base_url}/acct_posting.html", inbox
    )
    try:
        assert result.auth_pause_reason is None
        assert result.page_url and "generic_apply_step2.html" in result.page_url
        assert inbox.calls == 1

        _, creds = stores
        saved = creds.get_credentials("127.0.0.1")
        assert saved is not None and saved[0] == "candidate@example.com"

        p, browser, page = await _page_with(port, "generic_apply_step2.html")
        try:
            ls = await page.evaluate("() => Object.assign({}, localStorage)")
            assert ls["acct_email"] == ls["acct_email2"] == "candidate@example.com"
            assert ls["acct_pw"] == saved[1]  # the saved password is the one used
            assert ls["acct_pw_match"] == "true"
            assert ls["acct_tos"] == "true" and ls["acct_mkt"] == "false"
            assert ls["acct_first"] == "Alex"
            assert await page.evaluate("() => window.__submitted") is False
        finally:
            await browser.close()
            await p.stop()
    finally:
        await manager.close()


@pytest.mark.asyncio
async def test_creates_account_with_catch_all_login_and_email_code(
    tmp_path, base_url, stores, resume, profile
):
    _, creds = stores
    creds.set_credentials("everything", "me@example.com", "My-Own-Pass1!")
    inbox = _FakeInbox(lambda: VerificationHit(code="482913"))
    manager, port, result = await _run(
        tmp_path, stores, resume, profile, f"{base_url}/acct_posting.html?mode=code", inbox
    )
    try:
        assert result.auth_pause_reason is None
        assert result.page_url and "generic_apply_step2.html" in result.page_url
        assert creds.get_credentials("127.0.0.1") == ("me@example.com", "My-Own-Pass1!")
    finally:
        await manager.close()


@pytest.mark.asyncio
async def test_without_inbox_pauses_after_creating_account(
    tmp_path, base_url, stores, resume, profile
):
    manager, port, result = await _run(
        tmp_path, stores, resume, profile, f"{base_url}/acct_posting.html", None
    )
    try:
        assert result.auth_pause_reason == "otp"
        assert result.page_url and "acct_check_email.html" in result.page_url
        _, creds = stores
        assert creds.get_credentials("127.0.0.1") is not None  # login kept for Resume
    finally:
        await manager.close()


# ---- CAPTCHA: solved widgets don't block, CAPTCHAs on forms don't stop filling


@pytest.mark.asyncio
async def test_solved_turnstile_is_not_a_gate_and_wall_still_is(base_url):
    from playwright.async_api import async_playwright

    from app.services.auto_apply.guardrails import detect_otp_or_captcha

    async with async_playwright() as p:
        browser = await p.chromium.launch(args=["--no-sandbox"])
        try:
            page = await browser.new_page()
            await page.goto(f"{base_url}/captcha_form_solved.html")
            assert await detect_otp_or_captcha(page) is None
            await page.goto(f"{base_url}/captcha_wall.html")
            assert await detect_otp_or_captcha(page) == "captcha"
        finally:
            await browser.close()


@pytest.mark.asyncio
async def test_unsolved_captcha_on_form_still_gets_filled(tmp_path, base_url, stores, resume, profile):
    manager, port, result = await _run(
        tmp_path, stores, resume, profile, f"{base_url}/captcha_form_unsolved.html", None
    )
    try:
        assert result.auth_pause_reason is None
        assert result.filled_count == 2
        assert any("CAPTCHA" in n for n in result.notes)
        p, browser, page = await _page_with(port, "captcha_form_unsolved.html")
        try:
            assert await page.evaluate("() => window.__submitted") is False
        finally:
            await browser.close()
            await p.stop()
    finally:
        await manager.close()


@pytest.mark.asyncio
async def test_captcha_wall_pauses(tmp_path, base_url, stores, resume, profile):
    manager, port, result = await _run(
        tmp_path, stores, resume, profile, f"{base_url}/captcha_wall.html", None
    )
    try:
        assert result.auth_pause_reason == "captcha"
    finally:
        await manager.close()


@pytest.mark.asyncio
async def test_guest_option_beats_signing_in(tmp_path, base_url, stores, resume, profile):
    manager, port, result = await _run(
        tmp_path, stores, resume, profile, f"{base_url}/guest_posting.html", None
    )
    try:
        assert result.auth_pause_reason is None
        assert result.page_url and "generic_apply_step2.html" in result.page_url
        assert any("guest" in n for n in result.notes)
    finally:
        await manager.close()


@pytest.mark.asyncio
async def test_failed_catch_all_login_falls_through_to_account_creation(
    tmp_path, base_url, stores, resume, profile
):
    _, creds = stores
    creds.set_credentials("everything", "me@example.com", "My-Own-Pass1!")
    inbox = _FakeInbox(lambda: VerificationHit(link=f"{base_url}/acct_verified.html"))
    manager, port, result = await _run(
        tmp_path, stores, resume, profile, f"{base_url}/acct_posting.html", inbox
    )
    try:
        notes = " | ".join(result.notes)
        assert "catch-all" in notes and "didn't go through" in notes
        assert "creating the account" in notes
        assert result.page_url and "generic_apply_step2.html" in result.page_url
    finally:
        await manager.close()


# ---- Workday-style signup: invisible click_filter over the button, slow reply ----


@pytest.mark.asyncio
async def test_workday_create_account_clicks_through_overlay_and_waits(
    tmp_path, base_url, stores, resume, profile
):
    """ASML/Workday: the Create Account button is covered by a click_filter div and
    the site answers ~2.5s later. The click must land and the wait must cover it."""
    manager, port, result = await _run(
        tmp_path, stores, resume, profile, f"{base_url}/wd_acct_signup.html", None
    )
    try:
        notes = " | ".join(result.notes)
        assert "creating the account" in notes
        assert "didn't accept" not in notes and "refused" not in notes
        assert result.page_url and "acct_check_email.html" in result.page_url
        _, creds = stores
        assert creds.get_credentials("127.0.0.1") is not None
    finally:
        await manager.close()


@pytest.mark.asyncio
async def test_workday_account_exists_error_is_reported_and_login_dropped(
    tmp_path, base_url, stores, resume, profile
):
    manager, port, result = await _run(
        tmp_path, stores, resume, profile, f"{base_url}/wd_acct_signup.html?mode=exists", None
    )
    try:
        notes = " | ".join(result.notes)
        assert "already exists" in notes
        assert result.auth_pause_reason == "sign_in"
        _, creds = stores
        assert creds.get_credentials("127.0.0.1") is None
    finally:
        await manager.close()


@pytest.mark.asyncio
async def test_workday_signup_with_late_password_boxes_fills_both_passwords(
    tmp_path, base_url, stores, resume, profile
):
    """ADI: the email box showed first, Tier 1 filled it and stopped, and the
    agent then clicked Create Account with both password boxes empty."""
    from app.services.auto_apply.browser_manager import BrowserManager

    memory, creds = stores
    port = _free_port()
    manager = BrowserManager(cdp_port=port, user_data_dir=tmp_path / "bp", headless=True)
    filler = Tier1PlaywrightFiller(memory, creds, inbox_verifier=None)
    try:
        async with manager.acquire_session() as cdp_url:
            result = await filler.fill(
                cdp_url=cdp_url, job_url=f"{base_url}/wd_acct_signup_late.html",
                ats_type="workday", resume_path=resume, profile=profile,
                tenant_host="127.0.0.1",
            )
        notes = " | ".join(result.notes)
        assert "creating the account" in notes, notes
        assert result.page_url and "acct_check_email.html" in result.page_url
        saved = creds.get_credentials("127.0.0.1")
        assert saved is not None and saved[1]  # the generated password was used
    finally:
        await manager.close()
