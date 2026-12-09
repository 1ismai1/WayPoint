"""SuccessFactors-style postings (job-alert box, "Apply now ▾" menu, privacy
statement popup on signup) and picking the right tab on Resume / for the agent."""

from types import SimpleNamespace

import pytest
from playwright.async_api import async_playwright

from app.services.ats_detector import detect_ats
from app.services.auto_apply.browser_manager import BrowserManager
from app.services.auto_apply.orchestrator import AutoApplyOrchestrator
from app.services.auto_apply.page_picker import (
    is_work_url,
    page_target_id,
    pick_work_page,
    pick_work_page_sync,
    score_page,
)
from app.services.auto_apply.tier1_playwright import _PAGE_STATE_JS, Tier1PlaywrightFiller
from app.services.auto_apply.tier2_browser_use import _close_blank_tabs, _start_on_job_tab
from tests.test_generic_navigation import (  # noqa: F401  (pytest fixtures)
    _free_port,
    _page_with,
    _run_fill,
    base_url,
    profile,
    resume,
    stores,
)

# ---- Celestica (SAP SuccessFactors career site) ---------------------------


@pytest.mark.asyncio
async def test_job_alert_box_is_not_the_form_and_apply_menu_is_opened(
    tmp_path, base_url, stores, resume, profile
):
    manager, port, result = await _run_fill(
        tmp_path, stores, resume, profile, f"{base_url}/sf_like_posting.html"
    )
    try:
        notes = " | ".join(result.notes)
        assert "opening the 'Apply now' menu" in notes
        # The alert-frequency box used to count as a form: Apply was never clicked
        # and the "form" filled was the job alert.
        assert result.page_url and "generic_apply_step2.html" in result.page_url
        assert result.filled_count >= 4
        assert all("alert" not in (f.get("label") or "").lower() for f in result.remaining_fields)
        p, browser, page = await _page_with(port, "generic_apply_step2.html")
        try:
            assert await page.evaluate("() => window.__submitted") is False
        finally:
            await browser.close()
            await p.stop()
    finally:
        await manager.close()


@pytest.mark.asyncio
async def test_apply_menu_never_takes_the_linkedin_option(tmp_path, base_url):
    """With only "Apply with LinkedIn" in the menu, nothing is clicked."""
    port = _free_port()
    manager = BrowserManager(cdp_port=port, user_data_dir=tmp_path / "bp", headless=True)
    try:
        async with manager.acquire_session() as cdp_url:
            p = await async_playwright().start()
            browser = await p.chromium.connect_over_cdp(cdp_url)
            page = await browser.contexts[0].new_page()
            await page.goto(f"{base_url}/sf_like_posting.html")
            await page.evaluate("() => document.getElementById('applyOption-top-manual').closest('li').remove()")
            filler = Tier1PlaywrightFiller(None, None)
            root = page
            state = await root.evaluate(_PAGE_STATE_JS)
            assert state["fieldCount"] == 0  # search bar + alert box don't count
            toggle = next(c for c in state["controls"] if c.get("menu_toggle"))
            picked = await filler._open_apply_menu(page, root, toggle, "")
            assert picked is None
            assert await page.evaluate("() => window.__linkedin") is False
            await browser.close()
            await p.stop()
    finally:
        await manager.close()


@pytest.mark.asyncio
async def test_signup_privacy_popup_accepted_and_job_alerts_unticked(
    tmp_path, base_url, stores, resume, profile
):
    manager, port, result = await _run_fill(
        tmp_path, stores, resume, profile, f"{base_url}/sf_like_signin_posting.html"
    )
    try:
        notes = " | ".join(result.notes)
        assert "accepted the privacy statement" in notes, notes
        assert result.auth_pause_reason is None, notes
        assert result.page_url and "generic_apply_step2.html" in result.page_url
        p, browser, page = await _page_with(port, "generic_apply_step2.html")
        try:
            ls = await page.evaluate("() => Object.assign({}, localStorage)")
            assert ls["sf_email"] == ls["sf_email2"] == "candidate@example.com"
            assert ls["sf_pw_match"] == "true"
            assert ls["sf_first"] == "Alex"
            assert ls["sf_notify"] == "false"  # pre-ticked job alerts unticked
        finally:
            await browser.close()
            await p.stop()
    finally:
        await manager.close()


# ---- picking the tab (Workday resume after sign-in) ------------------------


def test_internal_blank_and_waypoint_tabs_are_never_work_pages():
    assert not is_work_url("about:blank")
    assert not is_work_url("chrome://new-tab-page/")
    assert not is_work_url("chrome-extension://abc/popup.html")
    assert not is_work_url("http://localhost:3000/")
    assert not is_work_url("http://127.0.0.1:8000/api/jobs")
    assert is_work_url("https://marvell.wd1.myworkdayjobs.com/en-US/MarvellCareers/job/x/apply")
    assert is_work_url("http://127.0.0.1:51234/generic_apply_step1.html")


def test_form_tab_on_the_job_site_beats_other_tabs():
    job = "https://marvell.wd1.myworkdayjobs.com/en-US/MarvellCareers/job/Santa-Clara/Intern_R1"
    workday_form = score_page(
        "https://marvell.wd1.myworkdayjobs.com/en-US/MarvellCareers/job/Santa-Clara/Intern_R1/apply/applyManually",
        job_url=job, field_count=12,
    )
    other_signup = score_page(
        "https://career2.successfactors.eu/career?company=x", job_url=job, field_count=8
    )
    other_posting = score_page("https://careers.celestica.com/job/1/", job_url=job)
    assert workday_form > other_signup > other_posting
    assert score_page("chrome://new-tab-page/", job_url=job) < 0
    # Celestica: the signup/form tab on the ATS beats the posting tab on the job's site.
    cel = "https://careers.celestica.com/job/Austin-Student-Intern/1450863433/"
    assert score_page("https://career2.successfactors.eu/career?x=1", job_url=cel, field_count=8) > score_page(
        cel, job_url=cel, field_count=0
    )


@pytest.mark.asyncio
async def test_resume_fills_the_form_tab_not_chrome_new_tab_page(
    tmp_path, base_url, stores, resume, profile
):
    memory, creds = stores
    port = _free_port()
    manager = BrowserManager(cdp_port=port, user_data_dir=tmp_path / "bp", headless=True)
    try:
        async with manager.acquire_session() as cdp_url:
            p = await async_playwright().start()
            browser = await p.chromium.connect_over_cdp(cdp_url)
            ctx = browser.contexts[0]
            form = await ctx.new_page()
            await form.goto(f"{base_url}/generic_apply_step1.html")
            await ctx.new_page()  # about:blank left by the agent
            newest = await ctx.new_page()
            await newest.goto("chrome://version/")
            await browser.close()
            await p.stop()

            filler = Tier1PlaywrightFiller(memory, creds)
            result = await filler.fill(
                cdp_url=cdp_url,
                # The posting itself is no longer open (Workday moved to /apply).
                job_url=f"{base_url}/workday_like_posting_moved.html",
                ats_type="generic",
                resume_path=resume,
                profile=profile,
                tenant_host="127.0.0.1",
                reuse_open_page=True,
            )
        assert result.page_url and "generic_apply_step2.html" in result.page_url
        assert result.filled_count >= 3
        assert result.target_id
    finally:
        await manager.close()


@pytest.mark.asyncio
async def test_last_tab_wins_and_blank_agent_tabs_are_closed(tmp_path, base_url):
    port = _free_port()
    manager = BrowserManager(cdp_port=port, user_data_dir=tmp_path / "bp", headless=True)
    try:
        async with manager.acquire_session() as cdp_url:
            p = await async_playwright().start()
            browser = await p.chromium.connect_over_cdp(cdp_url)
            ctx = browser.contexts[0]
            older = await ctx.new_page()
            await older.goto(f"{base_url}/generic_apply_step1.html")
            newer = await ctx.new_page()
            await newer.goto(f"{base_url}/generic_apply_step2.html")
            await ctx.new_page()
            await ctx.new_page()

            older_id = await page_target_id(older)
            picked = await pick_work_page(list(ctx.pages), job_url=f"{base_url}/x.html")
            assert picked is newer  # same score: the newer tab
            picked = await pick_work_page(
                list(ctx.pages), job_url=f"{base_url}/x.html", last_target_id=older_id
            )
            assert picked is older
            assert pick_work_page_sync(list(ctx.pages), older.url) is older

            # The agent is attached to the job's tab, not a blank one of its own.
            calls = {}

            class _FakeAgentBrowser:
                _agent_tab = None

                async def start(self):
                    calls["started"] = True

                def _attach_agent_tab(self):
                    calls["tab"] = self._agent_tab

            assert await _start_on_job_tab(_FakeAgentBrowser(), browser, older.url)
            assert calls == {"started": True, "tab": older_id}

            closed = await _close_blank_tabs(browser)
            assert closed >= 2
            assert all(pg.url != "about:blank" for pg in ctx.pages)
            await browser.close()
            await p.stop()
    finally:
        await manager.close()


@pytest.mark.asyncio
async def test_orchestrator_passes_last_tab_on_resume_only():
    seen: list[dict] = []

    class _Filler:
        async def fill(self, **kwargs):
            seen.append(kwargs)
            return SimpleNamespace(target_id="T1", page_url="https://x.example/apply")

    orch = AutoApplyOrchestrator.__new__(AutoApplyOrchestrator)
    orch.tier1_filler = _Filler()
    orch.last_tab = {}
    await orch._tier1_fill(7, job_url="https://x.example/job", reuse_open_page=False)
    assert "last_target_id" not in seen[-1]
    assert orch.last_tab[7] == ("T1", "https://x.example/apply")
    await orch._tier1_fill(7, job_url="https://x.example/job", reuse_open_page=True)
    assert seen[-1]["last_target_id"] == "T1"
    assert seen[-1]["last_url"] == "https://x.example/apply"


def test_detects_generic_for_successfactors_posting():
    assert detect_ats("https://careers.celestica.com/job/Austin-Student-Intern/1450863433/") == "generic"


@pytest.mark.asyncio
async def test_workday_start_your_application_popup_takes_apply_manually(
    tmp_path, base_url, stores, resume, profile
):
    """Marvell: Apply opens a popup; the posting's Apply button stays visible under
    its glass and was clicked again and again instead of Apply Manually."""
    manager, port, result = await _run_fill(
        tmp_path, stores, resume, profile, f"{base_url}/workday_like_popup_posting.html"
    )
    try:
        notes = " | ".join(result.notes)
        assert "clicking 'Apply Manually'" in notes, notes
        assert result.page_url and "generic_apply_step2.html" in result.page_url
        assert result.filled_count >= 4
    finally:
        await manager.close()


# ---- Workday "My Information" (button dropdowns + search prompt) ----------


@pytest.mark.asyncio
async def test_workday_button_dropdowns_and_source_prompt_are_filled(
    tmp_path, base_url, stores, resume, profile
):
    profile.country = "Canada"
    profile.province_state = "ON"  # the list says "Ontario"
    manager, port, result = await _run_fill(
        tmp_path, stores, resume, profile, f"{base_url}/workday_like_my_information.html"
    )
    try:
        p, browser, page = await _page_with(port, "workday_like_my_information.html")
        try:
            assert (await page.locator("#country--country").inner_text()).strip() == "Canada"
            assert (await page.locator("#address--countryRegion").inner_text()).strip() == "Ontario"
            assert (await page.locator("#phoneNumber--phoneType").inner_text()).strip() == "Mobile"
            chips = await page.locator('[data-automation-id="selectedItem"]').all_inner_texts()
            assert chips == ["LinkedIn"]  # found by searching; a stale popup was ignored
            assert await page.locator("#name--legalName--firstName").input_value() == "Alex"
            assert await page.evaluate("() => window.__submitted") is False
        finally:
            await browser.close()
            await p.stop()
        assert result.remaining_fields == [], result.remaining_fields
    finally:
        await manager.close()


# ---- SuccessFactors application form (CNH, career55.sapsf.eu) -------------


@pytest.mark.asyncio
async def test_successfactors_application_form_is_filled(
    tmp_path, base_url, stores, resume, profile
):
    profile.country = "Canada"
    profile.city = "Waterloo"
    profile.citizenships = ["Canada"]
    profile.gender = "Prefer not to say"
    manager, port, result = await _run_fill(
        tmp_path, stores, resume, profile, f"{base_url}/sf_like_application.html"
    )
    try:
        notes = " | ".join(result.notes)
        p, browser, page = await _page_with(port, "sf_like_application.html")
        try:
            val = lambda sel: page.locator(sel).input_value()  # noqa: E731
            assert await val('[id="109:_input"]') == "Canada"  # was Bolivia
            assert await val('[id="81:_input"]') == "I prefer not to disclose"
            assert await val('[id="95:_write"]') == "Canada"
            assert await val('[id="142:_input"]') == "LinkedIn"
            assert await val('[id="149:_input"]') == "No"
            assert await val('[id="229:_txtFld"]') == "Alex Test"  # e-signature = full name
            assert await val('[id="155:_txtFld"]') == ""  # nobody referred you
            assert await val('[id="64:_txtFld"]') == "Alex"
            assert await page.evaluate("() => window.__resume") == "resume.pdf", notes
            assert await page.evaluate("() => window.__cover") is False
            assert await page.evaluate("() => window.__submitted") is False
        finally:
            await browser.close()
            await p.stop()
    finally:
        await manager.close()


# ---- Workday My Experience: Add rows for Work / Education / Languages --------


@pytest.mark.asyncio
async def test_workday_my_experience_adds_and_fills_rows(
    tmp_path, base_url, stores, resume, profile
):
    profile.current_employer = "Example Bistro"
    profile.current_job_title = "Line Cook"
    profile.current_job_start = "2025-09"
    profile.currently_employed = True
    profile.current_job_description = "Prep and plate dishes during service."
    profile.university = "Example University"
    profile.degree = "B.Eng. Computer Engineering"
    profile.major = "Computer Engineering"
    profile.graduation_date = "2029-04"
    profile.languages = "English"
    manager, port, result = await _run_fill(
        tmp_path, stores, resume, profile, f"{base_url}/workday_like_my_experience.html"
    )
    try:
        p, browser, page = await _page_with(port, "workday_like_my_experience.html")
        try:
            val = lambda sel: page.locator(sel).input_value()  # noqa: E731
            txt = lambda sel: page.locator(sel).inner_text()  # noqa: E731
            assert await val("#workExperience-1--jobTitle") == "Line Cook"
            assert await val("#workExperience-1--roleDescription") == "Prep and plate dishes during service."
            assert await val("#workExperience-1--startDate-dateSectionMonth-input") == "09"
            assert await val("#workExperience-1--startDate-dateSectionYear-input") == "2025"
            assert await val("#education-1--schoolName") == "Example University"
            assert (await txt("#education-1--degree")).strip() == "Bachelor's Degree"
            # Searched for, not settled for "Applied Electronics" from the first page.
            chips = await page.locator('[data-automation-id="selectedItem"] span:first-child').all_inner_texts()
            assert chips == ["Computer Engineering"]
            assert await val("#education-1--firstYearAttended-dateSectionYear-input") == "2025"
            assert await val("#education-1--lastYearAttended-dateSectionYear-input") == "2029"
            assert (await txt("#language-1--language")).strip() == "English"
            assert await page.locator("#language-1--native").is_checked()
            assert (await txt("#language-1--overall")).strip() == "4 - Fluent"
            # No row added where the profile has nothing to put in it.
            assert await page.locator("#webAddress-1--url").count() == 0
            assert await page.evaluate("() => window.__submitted") is False
            # Next didn't change the step: clicked once, not looped.
            assert await page.evaluate("() => window.__next") <= 1
        finally:
            await browser.close()
            await p.stop()
        assert result.remaining_fields == [], result.remaining_fields
    finally:
        await manager.close()


# ---- SuccessFactors: icon-glyph "Add" buttons on empty sections -------------


@pytest.mark.asyncio
async def test_successfactors_adds_and_fills_education_and_language_rows(
    tmp_path, base_url, stores, resume, profile
):
    profile.current_employer = "Example Bistro"
    profile.current_job_title = "Line Cook"
    profile.current_job_start = "2025-09"
    profile.currently_employed = True
    profile.university = "Example University"
    profile.degree = "Bachelor of Engineering"
    profile.major = "Computer Engineering"
    profile.graduation_date = "2029-05"
    profile.languages = "English"
    manager, port, result = await _run_fill(
        tmp_path, stores, resume, profile, f"{base_url}/sf_like_add_rows.html"
    )
    try:
        notes = " | ".join(result.notes)
        p, browser, page = await _page_with(port, "sf_like_add_rows.html")
        try:
            val = lambda sel: page.locator(sel).input_value()  # noqa: E731
            assert await page.evaluate("() => window.__adds") == {"work": 1, "edu": 1, "lang": 1}, notes
            assert await val("#edu-school") == "Example University"
            assert await val("#edu-degree") == "Bachelor of Engineering"
            assert await val("#edu-major") == "Computer Engineering"
            assert await val("#edu-end") == "05/01/2029"
            assert await val("#edu-start") == "09/01/2025"
            assert await val("#lang-language") == "English"
            assert await val("#lang-speaking") == "Fluent"
            assert await val("#lang-writing") == "Fluent"
            assert await val("#work-employer") == "Example Bistro"
            assert await val("#work-start") == "09/01/2025"
            assert await page.evaluate("() => window.__geo") is False
            assert await page.evaluate("() => window.__submitted") is False
        finally:
            await browser.close()
            await p.stop()
    finally:
        await manager.close()
