"""Company career pages that hand off to Workday (ASML style)."""

import pytest
from playwright.async_api import async_playwright

from app.api.jobs import _company_from_url, _title_from_url
from app.services.auto_apply.tier1_playwright import _is_workday_url, _workday_link_on

PAGE = """<html><body>
<a href="https://example.wd3.myworkdayjobs.com/EXT/job/Town/Other-Role_J-1">Similar job</a>
<a target="_blank" href="https://example.wd3.myworkdayjobs.com/EXT/job/Town/Intern_J-2/apply">Apply Now</a>
</body></html>"""


@pytest.mark.asyncio
async def test_company_page_workday_apply_link_is_found():
    async with async_playwright() as p:
        browser = await p.chromium.launch()
        page = await browser.new_page()
        await page.set_content(PAGE)
        url = await _workday_link_on(page)
        await page.set_content("<a href='/jobs'>Jobs</a>")
        none = await _workday_link_on(page)
        await browser.close()
    assert url == "https://example.wd3.myworkdayjobs.com/EXT/job/Town/Intern_J-2/apply"
    assert none is None


def test_workday_hosts_and_pasted_url_names():
    assert _is_workday_url("https://example.wd3.myworkdayjobs.com/EXT/job/x")
    assert not _is_workday_url("https://www.example.com/careers")
    u = "https://www.example.com/en/careers/find-your-job/internship-electrical-engineer-j00358224?source=LinkedIn"
    assert _company_from_url(u) == "Example"  # was "Www"
    assert _title_from_url(u) == "Internship Electrical Engineer"
