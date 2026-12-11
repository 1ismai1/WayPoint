"""Workday Create Account on a REAL Workday page DOM (Analog Devices,
2026-12-08 failure report, scrubbed). Only what happens after the click is a
stand-in (see the fixture's script): it refuses a filled robot trap, the way
Workday quietly ignores bots."""

from pathlib import Path

import pytest
from playwright.async_api import async_playwright

from app.services.auto_apply.browser_manager import BrowserManager
from app.services.auto_apply.tier1_playwright import Tier1PlaywrightFiller
from tests.test_generic_navigation import (  # noqa: F401  (pytest fixtures)
    _free_port,
    profile,
    resume,
    stores,
)

FIXTURE = Path(__file__).resolve().parent / "fixtures" / "workday_real_create_account.html"
JOB_URL = "https://acme.wd1.myworkdayjobs.com/External/job/US-MA-Boston/Embedded-Systems-Co-Op_R267689"
SIGNUP_URL = (
    "https://acme.wd1.myworkdayjobs.com/en-US/External/job/US%2C-MA%2C-Boston/"
    "Embedded-Systems-Co-Op_R267689/apply/applyManually"
)


@pytest.mark.asyncio
async def test_real_workday_create_account_page_creates_the_account(
    tmp_path, stores, resume, profile
):
    html = FIXTURE.read_text()
    memory, creds = stores
    # The old run had learned the website for this exact label: it must not
    # come back through memory either.
    memory.record_answer(
        "Enter website. This input is for robots only, do not enter if you're human.",
        "text", "https://example.dev", ats_scope="acme.wd1.myworkdayjobs.com",
    )
    port = _free_port()
    manager = BrowserManager(cdp_port=port, user_data_dir=tmp_path / "bp", headless=True)
    try:
        async with manager.acquire_session() as cdp_url:
            p = await async_playwright().start()
            browser = await p.chromium.connect_over_cdp(cdp_url)
            ctx = browser.contexts[0]
            await ctx.route(
                "https://acme.wd1.myworkdayjobs.com/**",
                lambda r: r.fulfill(status=200, content_type="text/html", body=html),
            )
            tab = await ctx.new_page()
            await tab.goto(SIGNUP_URL)
            filler = Tier1PlaywrightFiller(memory, creds)
            result = await filler.fill(
                cdp_url=cdp_url, job_url=JOB_URL, ats_type="workday", resume_path=resume,
                profile=profile, tenant_host="acme.wd1.myworkdayjobs.com",
            )
            notes = " | ".join(result.notes)
            assert await tab.evaluate("() => window.__botFlag") is False, notes
            assert await tab.evaluate("() => window.__created") is True, notes
            assert "account created" in notes
            assert creds.get_credentials("acme.wd1.myworkdayjobs.com") is not None
            assert result.auth_pause_reason is None
            await browser.close()
            await p.stop()
    finally:
        await manager.close()
