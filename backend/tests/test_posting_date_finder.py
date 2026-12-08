"""Posting-date lookup from ATS APIs and job pages (no network: MockTransport)."""
from datetime import date

import httpx
import pytest

from app.services.posting_date_finder import (
    date_from_html,
    find_posted_date,
    normalize_date,
    relative_to_date,
)

TODAY = date(2026, 12, 8)


def test_relative_dates():
    assert relative_to_date("Posted 3 Days Ago", TODAY) == "2026-12-05"
    assert relative_to_date("Posted Today", TODAY) == "2026-12-08"
    assert relative_to_date("Posted Yesterday", TODAY) == "2026-12-07"
    assert relative_to_date("2 weeks ago", TODAY) == "2026-11-24"
    assert relative_to_date("5 hours ago", TODAY) == "2026-12-08"
    assert relative_to_date("Posted 30+ Days Ago", TODAY) is None
    assert relative_to_date("nothing here", TODAY) is None


def test_normalize_rejects_future_and_ancient():
    assert normalize_date("2026-11-30T10:00:00Z", TODAY) == "2026-11-30"
    assert normalize_date(1796000000000, TODAY) is not None
    assert normalize_date("2027-05-01", TODAY) is None  # a start date, not a post date
    assert normalize_date("2019-01-01", TODAY) is None


def test_json_ld_job_posting():
    page = (
        '<html><script type="application/ld+json">{"@context":"https://schema.org",'
        '"@graph":[{"@type":"Organization"},{"@type":"JobPosting","title":"Co-op",'
        '"datePosted":"2026-11-20"}]}</script></html>'
    )
    assert date_from_html(page, TODAY) == "2026-11-20"


def test_meta_tag_and_linkedin_and_text():
    assert date_from_html('<meta itemprop="datePosted" content="2026-10-01">', TODAY) == "2026-10-01"
    assert (
        date_from_html('<span class="posted-time-ago__text topcard__flavor--metadata">1 week ago</span>', TODAY)
        == "2026-12-01"
    )
    assert date_from_html("<div>Posted 4 days ago</div>", TODAY) == "2026-12-04"
    assert date_from_html("<div>Start date 2027-05-01</div>", TODAY) is None


@pytest.mark.asyncio
async def test_workday_api_then_listing_fallback():
    seen = []

    def handler(request: httpx.Request) -> httpx.Response:
        seen.append(str(request.url))
        if "/wday/cxs/acme/External/job/Ottawa/Firmware-Co-op_R1" in str(request.url):
            return httpx.Response(200, json={"jobPostingInfo": {"postedOn": "Posted 2 Days Ago"}})
        return httpx.Response(404)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        found = await find_posted_date(
            ["https://acme.wd3.myworkdayjobs.com/en-US/External/job/Ottawa/Firmware-Co-op_R1"],
            client,
            TODAY,
        )
    assert found == "2026-12-06"


@pytest.mark.asyncio
async def test_falls_back_to_listing_url():
    def handler(request: httpx.Request) -> httpx.Response:
        if "jobs-guest/jobs/api/jobPosting/4497531564" in str(request.url):
            return httpx.Response(
                200, text='<span class="posted-time-ago__text">3 days ago</span>', headers={"content-type": "text/html"}
            )
        return httpx.Response(500)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        found = await find_posted_date(
            ["https://careers.example.com/job/123", "https://www.linkedin.com/jobs/view/4497531564"],
            client,
            TODAY,
        )
    assert found == "2026-12-05"


@pytest.mark.asyncio
async def test_greenhouse_api():
    def handler(request: httpx.Request) -> httpx.Response:
        if request.url.host == "boards-api.greenhouse.io":
            return httpx.Response(200, json={"first_published": "2026-11-02T12:00:00-05:00"})
        return httpx.Response(404)

    async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
        found = await find_posted_date(["https://job-boards.greenhouse.io/acme/jobs/555"], client, TODAY)
    assert found == "2026-11-02"
