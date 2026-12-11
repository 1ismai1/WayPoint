"""Failure reports: what gets saved when a fill stalls or you press "Report failure"."""

import json

import pytest
from playwright.async_api import async_playwright

from app.services.auto_apply.browser_manager import BrowserManager
from app.services.auto_apply.failure_report import write_failure_report
from app.services.auto_apply.orchestrator import AutoApplyOrchestrator
from tests.test_generic_navigation import _free_port, base_url  # noqa: F401  (pytest fixture)


@pytest.mark.asyncio
async def test_report_has_screenshot_html_fields_trace_and_index(tmp_path, base_url):  # noqa: F811
    port = _free_port()
    manager = BrowserManager(cdp_port=port, user_data_dir=tmp_path / "bp", headless=True)
    try:
        async with manager.acquire_session() as cdp_url:
            p = await async_playwright().start()
            browser = await p.chromium.connect_over_cdp(cdp_url)
            page = await browser.contexts[0].new_page()
            await page.goto(f"{base_url}/workday_like_my_information.html")
            await page.fill("#name--legalName--firstName", "Alex")
            await browser.close()
            await p.stop()
            out = await write_failure_report(
                cdp_url=cdp_url,
                page_url=f"{base_url}/workday_like_my_information.html",
                job={"id": 7, "company": "Example Corp", "title": "Intern", "ats_type": "workday"},
                reason="Stopped on My Information",
                stage="needs_input",
                trace=[{"timestamp": "t", "stage": "tier1_done", "message": "filled 3 (pw hunter2xx)"}],
                tier1={"notes": ["clicking 'Save and Continue'"]},
                secrets=["hunter2xx"],
                reports_dir=tmp_path / "reports",
            )
    finally:
        await manager.close()
    assert (out / "screenshot.png").stat().st_size > 1000
    assert "Save and Continue" in (out / "page.html").read_text(encoding="utf-8")
    fields = json.loads((out / "fields.json").read_text(encoding="utf-8"))
    values = {f["id"]: f["value"] for fr in fields for f in fr["fields"]}
    assert values["name--legalName--firstName"] == "Alex"
    trace = (out / "trace.txt").read_text(encoding="utf-8")
    assert "tier1_done" in trace and "hunter2xx" not in trace
    report = json.loads((out / "report.json").read_text(encoding="utf-8"))
    assert report["stage"] == "needs_input" and report["snapshot"]["page_found"]
    assert "Example Corp" in (tmp_path / "reports" / "INDEX.md").read_text(encoding="utf-8")


def test_which_events_count_as_failures():
    orch = AutoApplyOrchestrator.__new__(AutoApplyOrchestrator)
    orch._last_tier1 = {
        1: {"page_url": "https://x.wd3.myworkdayjobs.com/a", "reached_review_step": False},
        2: {"page_url": "https://x.wd3.myworkdayjobs.com/a", "reached_review_step": True},
        3: {"page_url": "https://boards.greenhouse.io/x", "reached_review_step": False},
    }
    fail = orch._is_failure_event
    assert fail(9, "error", {})
    assert fail(9, "needs_input", {})
    assert fail(9, "auth_paused", {"reason": "no_form_found"})
    assert not fail(9, "auth_paused", {"reason": "sign_in"})
    assert not fail(9, "auth_paused", {"reason": "otp"})
    assert fail(1, "awaiting_submit", {})  # Workday handed over before Review
    assert not fail(2, "awaiting_submit", {})
    assert not fail(3, "awaiting_submit", {})
    assert not fail(9, "tier1_start", {})


@pytest.mark.asyncio
async def test_report_snapshots_the_jobs_tab_not_a_stale_one(tmp_path, base_url):  # noqa: F811
    """Old tabs (an earlier job's form) must not be photographed for this job."""
    port = _free_port()
    manager = BrowserManager(cdp_port=port, user_data_dir=tmp_path / "bp", headless=True)
    try:
        async with manager.acquire_session() as cdp_url:
            p = await async_playwright().start()
            browser = await p.chromium.connect_over_cdp(cdp_url)
            ctx = browser.contexts[0]
            job_tab = await ctx.new_page()
            await job_tab.goto(f"{base_url}/workday_like_my_information.html")
            stale = await ctx.new_page()  # newer, no fields, other page
            await stale.goto(f"{base_url}/sf_like_posting.html")
            await browser.close()
            await p.stop()
            out = await write_failure_report(
                cdp_url=cdp_url,
                page_url=None,
                job={"id": 8, "company": "X", "url": f"{base_url}/workday_like_my_information.html"},
                reason="no tab known",
                stage="error",
                trace=[],
                reports_dir=tmp_path / "reports",
            )
    finally:
        await manager.close()
    report = json.loads((out / "report.json").read_text(encoding="utf-8"))
    assert report["snapshot"]["page_url"].endswith("workday_like_my_information.html")


def test_page_html_never_keeps_password_values():
    from app.services.auto_apply.failure_report import _hide_password_values

    html = (
        '<input type="text" data-automation-id="email" value="a@example.com">'
        '<input type="password" width="100%" data-automation-id="password" value="Secret2027!" id="p">'
        "<input type=password value='x!y'>"
    )
    out = _hide_password_values(html)
    assert "Secret2027!" not in out and "x!y" not in out
    assert 'value="a@example.com"' in out and 'id="p"' in out
