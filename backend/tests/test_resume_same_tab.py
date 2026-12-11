"""Run / Resume after a failure keeps working in the job's own tab, a frozen
frame can't hang the tab picker, and Workday Save and Continue gets pressed
(Cisco Workday, 2026-12-11)."""

import asyncio
import time
from pathlib import Path

import pytest
from playwright.async_api import async_playwright

from app.services.auto_apply.browser_manager import BrowserManager
from app.services.auto_apply.frames import is_readable_frame
from app.services.auto_apply.page_picker import find_job_tab, is_job_tab, pick_work_page
from app.services.auto_apply.tier1_playwright import Tier1PlaywrightFiller
from tests.test_generic_navigation import (  # noqa: F401  (pytest fixtures)
    _free_port,
    base_url,
    profile,
    resume,
    stores,
)

FIXTURES = Path(__file__).resolve().parent / "fixtures"
JOB_URL = (
    "https://acme.wd5.myworkdayjobs.com/Acme_Careers/job/Kanata-Ontario-Canada/"
    "Software-Developer-Embedded-Systems-I--Co-op----Canada_2024111"
)
# What Workday shows once you're in the form: /en-US/ and %2C added.
FORM_URL = (
    "https://acme.wd5.myworkdayjobs.com/en-US/Acme_Careers/job/Kanata%2C-Ontario%2C-Canada/"
    "Software-Developer-Embedded-Systems-I--Co-op----Canada_2024111/apply/applyManually"
)


def test_job_tab_matches_workday_rewritten_url_but_not_other_jobs():
    assert is_job_tab(FORM_URL, JOB_URL)
    other = FORM_URL.replace("_2024111", "_2024641")
    assert not is_job_tab(other, JOB_URL)
    assert not is_job_tab("https://other.example.com/x/Canada_2024111", JOB_URL)
    assert not is_job_tab("chrome://new-tab-page/", JOB_URL)
    gh = "https://boards.greenhouse.io/acme/jobs/4455667"
    assert is_job_tab("https://boards.greenhouse.io/acme/jobs/4455667#app", gh)
    assert not is_job_tab("https://boards.greenhouse.io/acme/jobs/9999999", gh)


class _Frame:
    def __init__(self, url, hang=False):
        self.url = url
        self.hang = hang

    async def evaluate(self, *_a):
        if self.hang:
            await asyncio.Event().wait()  # never answers (frozen tab / extension frame)
        return 3


class _Page:
    def __init__(self, url, frames):
        self.url = url
        self.frames = frames
        self.main_frame = frames[0]
        self.context = self

    def is_closed(self):
        return False

    async def new_cdp_session(self, _page):
        await asyncio.Event().wait()  # CDP never answers either


@pytest.mark.asyncio
async def test_frozen_tab_or_extension_frame_cannot_hang_the_tab_picker():
    ext = _Frame("chrome-extension://pejdijmoenmkgeppbflobdenhhabjlaj/completion_list.html", hang=True)
    assert not is_readable_frame(ext)
    form = _Page(FORM_URL, [_Frame(FORM_URL), ext])
    frozen = _Page("https://www.google.com/search?q=x", [_Frame("https://www.google.com/", hang=True)])
    start = time.monotonic()
    picked = await pick_work_page([frozen, form], job_url=JOB_URL, last_target_id="T1")
    assert picked is form
    found = await find_job_tab([frozen, form], job_url=JOB_URL, last_target_id="T1")
    assert found is form
    assert time.monotonic() - start < 20  # used to wait forever


@pytest.mark.asyncio
async def test_run_again_continues_in_the_jobs_tab_and_presses_save_and_continue(
    tmp_path, stores, resume, profile
):
    html = (FIXTURES / "workday_like_cisco_info.html").read_text()
    memory, creds = stores
    port = _free_port()
    manager = BrowserManager(cdp_port=port, user_data_dir=tmp_path / "bp", headless=True)
    try:
        async with manager.acquire_session() as cdp_url:
            p = await async_playwright().start()
            browser = await p.chromium.connect_over_cdp(cdp_url)
            ctx = browser.contexts[0]
            await ctx.route(
                "https://acme.wd5.myworkdayjobs.com/**",
                lambda route: route.fulfill(status=200, content_type="text/html", body=html),
            )
            other = await ctx.new_page()  # another job's tab, newer than none
            await other.route("**/*", lambda r: r.fulfill(status=200, content_type="text/html",
                              body="<h2>Other</h2><input id='q' aria-label='First Name'>"))
            await other.goto("https://acme.wd5.myworkdayjobs.com/Acme_Careers/job/X/Other_2024641/apply")
            job_tab = await ctx.new_page()
            await job_tab.goto(FORM_URL)
            await job_tab.fill("#phoneNumber--extension", "")
            await other.bring_to_front()
            tabs_before = len(ctx.pages)

            filler = Tier1PlaywrightFiller(memory, creds)
            # A fresh Run (not Resume), with no remembered tab: e.g. after a
            # failure and a backend restart.
            result = await filler.fill(
                cdp_url=cdp_url,
                job_url=JOB_URL,
                ats_type="workday",
                resume_path=resume,
                profile=profile,
                tenant_host="acme.wd5.myworkdayjobs.com",
            )
            notes = " | ".join(result.notes)
            assert "continuing in this job's open tab" in notes
            assert len(ctx.pages) == tabs_before  # no new tab
            assert result.page_url == FORM_URL
            assert await job_tab.evaluate("() => window.__nextClicks") >= 1
            assert await job_tab.inner_text("#title") == "My Experience"
            assert await job_tab.input_value("#phoneNumber--extension") == ""
            assert await job_tab.input_value("#beecatcher") == ""
            assert await job_tab.input_value("#phoneNumber--phoneNumber") == "5550109999"
            assert await other.input_value("#q") == ""  # other job untouched
            assert await job_tab.evaluate("() => window.__submitted") is False
            await browser.close()
            await p.stop()
    finally:
        await manager.close()


@pytest.mark.asyncio
async def test_refused_save_and_continue_says_why(tmp_path, stores, resume, profile):
    html = (FIXTURES / "workday_like_cisco_info.html").read_text()
    memory, creds = stores
    port = _free_port()
    manager = BrowserManager(cdp_port=port, user_data_dir=tmp_path / "bp", headless=True)
    try:
        async with manager.acquire_session() as cdp_url:
            p = await async_playwright().start()
            browser = await p.chromium.connect_over_cdp(cdp_url)
            ctx = browser.contexts[0]
            await ctx.route(
                "https://acme.wd5.myworkdayjobs.com/**",
                lambda route: route.fulfill(status=200, content_type="text/html", body=html),
            )
            job_tab = await ctx.new_page()
            await job_tab.goto(FORM_URL)
            await job_tab.fill("#phoneNumber--extension", "4165550199")  # a bad old fill
            filler = Tier1PlaywrightFiller(memory, creds)
            result = await filler.fill(
                cdp_url=cdp_url, job_url=JOB_URL, ats_type="workday", resume_path=resume,
                profile=profile, tenant_host="acme.wd5.myworkdayjobs.com",
                reuse_open_page=True,
            )
            notes = " | ".join(result.notes)
            assert "stayed on 'My Information'" in notes
            assert "Phone Extension: enter a valid extension" in notes
            await browser.close()
            await p.stop()
    finally:
        await manager.close()
