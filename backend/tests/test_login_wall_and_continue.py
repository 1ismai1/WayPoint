"""A fill that ends on a sign-in / create-account page isn't 'done', and a finished
fill can be continued on the open tab (after the user signs in by hand)."""
import pytest

from app.db.models import VALID_TRANSITIONS, JobStatus
from app.services.auto_apply.screening import _LOGIN_WALL_JS
from tests.test_generic_navigation import base_url  # noqa: F401


def test_finished_fill_can_continue():
    assert JobStatus.FILLING in VALID_TRANSITIONS[JobStatus.AWAITING_SUBMIT]


@pytest.mark.asyncio
@pytest.mark.parametrize(
    "page,expected",
    [
        ("wd_acct_signup.html", True),
        ("acct_signin.html", True),
        ("greenhouse_mock.html", False),  # application form with an optional PIN box
        ("generic_apply_step1.html", False),
    ],
)
async def test_login_wall_detection(base_url, page, expected):  # noqa: F811
    from playwright.async_api import async_playwright

    async with async_playwright() as p:
        browser = await p.chromium.launch()
        try:
            pg = await browser.new_page()
            await pg.goto(f"{base_url}/{page}")
            assert await pg.evaluate(_LOGIN_WALL_JS) is expected
        finally:
            await browser.close()
