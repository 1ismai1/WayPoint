"""Sign in with Google: account chooser + Continue are clicked; passwords go to the human."""

import pytest
from playwright.async_api import async_playwright

from app.services.auto_apply.browser_manager import BrowserManager
from app.services.auto_apply.guardrails import is_submit_control
from app.services.auto_apply.tier1.google_signin import _FIND_GOOGLE_SIGNIN_JS
from app.services.auto_apply.tier1_playwright import Tier1PlaywrightFiller
from tests.test_generic_navigation import _free_port, base_url, profile  # noqa: F401


def test_guardrail_allows_google_signin_but_not_submit():
    for label in ("Continue with Google", "Sign in with Google", "Log in with Google"):
        assert not is_submit_control(label, control_type="submit")
    assert is_submit_control("Submit application", control_type="submit")


CHOOSER = """<html><body><h1>Choose an account</h1>
<div data-identifier="other@example.com" onclick="document.title='other'"><span>other@example.com</span></div>
<div data-identifier="{email}" onclick="location.href='{back}'"><span>{email}</span></div>
</body></html>"""

CONSENT = """<html><body><p>Sign in to Example with Google</p>
<button onclick="location.href='{back}'">Continue</button></body></html>"""

PASSWORD = "<html><body><p>Welcome</p><input type='password' id='pw'></body></html>"


async def _run(tmp_path, base_url, profile, google_html):  # noqa: F811
    port = _free_port()
    manager = BrowserManager(cdp_port=port, user_data_dir=tmp_path / "bp", headless=True)
    back = f"{base_url}/generic_apply_step1.html"
    try:
        async with manager.acquire_session() as cdp_url:
            p = await async_playwright().start()
            browser = await p.chromium.connect_over_cdp(cdp_url)
            ctx = browser.contexts[0]

            async def serve(route):
                body = google_html.replace("{back}", back).replace("{email}", profile.email)
                await route.fulfill(status=200, content_type="text/html", body=body)

            await ctx.route("https://accounts.google.com/**", serve)
            page = await ctx.new_page()
            await page.goto(f"{base_url}/google_signin_posting.html")
            filler = Tier1PlaywrightFiller(None, None)
            assert await page.evaluate(_FIND_GOOGLE_SIGNIN_JS) == "continue with google"
            result = await filler._google_signin(ctx, page, page, profile)
            url = result[0].url
            notes = list(filler._notes)
            await browser.close()
            await p.stop()
            return result[1], url, notes
    finally:
        await manager.close()


@pytest.mark.asyncio
async def test_account_chooser_picks_the_profile_email(tmp_path, base_url, profile):  # noqa: F811
    profile.email = "me@example.com"
    gate, url, notes = await _run(tmp_path, base_url, profile, CHOOSER)
    assert gate is None
    assert url.endswith("generic_apply_step1.html")
    assert any("me@example.com" in n for n in notes)


@pytest.mark.asyncio
async def test_consent_continue_is_clicked(tmp_path, base_url, profile):  # noqa: F811
    gate, url, _ = await _run(tmp_path, base_url, profile, CONSENT)
    assert gate is None and url.endswith("generic_apply_step1.html")


@pytest.mark.asyncio
async def test_password_page_pauses_for_the_human(tmp_path, base_url, profile):  # noqa: F811
    gate, url, notes = await _run(tmp_path, base_url, profile, PASSWORD)
    assert gate == "sign_in"
    assert any("password" in n for n in notes)
