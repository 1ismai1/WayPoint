"""Tier 1: deterministic Playwright auto-fill (no LLM).

The work is split by job under ``tier1/``:
  profile_values  map a field to a profile answer (pure functions)
  page_inspect    JS that reads the page (fields, buttons, choosers)
  field_fill      type / pick / tick / upload into fields
  navigation      Apply buttons, menus, popups, tabs, Next/Continue
  account_flow    sign-in, account creation, email verification
  workday         Workday's step-by-step wizard
  interventions   learn answers the human typed
This module keeps the public entry points and re-exports the helpers other
modules and tests import from here.
"""

from __future__ import annotations

import logging
import re
import time
from pathlib import Path
from typing import Any
from urllib.parse import urlparse

from playwright.async_api import async_playwright
from pydantic import BaseModel, Field

from app.services.ats_detector import ATSType
from app.services.auto_apply.page_picker import find_job_tab, page_target_id, pick_work_page
from app.services.auto_apply.tier1.account_flow import (
    AccountFlowMixin,
    _generate_password,
)
from app.services.auto_apply.tier1.google_signin import GoogleSigninMixin
from app.services.auto_apply.tier1.field_fill import FieldFillMixin
from app.services.auto_apply.tier1.interventions import capture_user_interventions
from app.services.auto_apply.tier1.navigation import (
    ENTRY_MAX_HOPS,
    GENERIC_MAX_STEPS,
    NavigationMixin,
)
from app.services.auto_apply.tier1.page_inspect import (
    _INSPECT_CONTROLS_JS,
    _PAGE_STATE_JS,
)
from app.services.auto_apply.tier1.profile_values import (
    _is_non_resume_file_slot,
    _match_select_option,
    _resolve_profile_value,
)
from app.services.auto_apply.tier1.workday import WorkdayMixin
from app.services.credential_store import CredentialStore
from app.services.inbox_verifier import InboxVerifier
from app.services.memory_store import MemoryStore
from app.services.profile_store import CandidateProfile

__all__ = [
    "ENTRY_MAX_HOPS",
    "GENERIC_MAX_STEPS",
    "Tier1PlaywrightFiller",
    "Tier1Result",
    "_INSPECT_CONTROLS_JS",
    "_PAGE_STATE_JS",
    "_generate_password",
    "_is_non_resume_file_slot",
    "_match_select_option",
    "_resolve_profile_value",
    "capture_user_interventions",
]


logger = logging.getLogger(__name__)


class Tier1Result(BaseModel):
    """Structured outcome from deterministic Tier 1 Playwright form filling."""

    filled_count: int = 0
    remaining_fields: list[dict[str, Any]] = Field(default_factory=list)
    reached_review_step: bool = False
    auth_pause_reason: str | None = None
    elapsed_ms: int = 0
    page_url: str | None = None
    # Chrome's id for the tab Tier 1 ended in, so a resume finds it again.
    target_id: str | None = None
    # What Tier 1 saw and did on generic sites (shown in the trace when stuck).
    notes: list[str] = Field(default_factory=list)


class Tier1PlaywrightFiller(
    AccountFlowMixin, GoogleSigninMixin, NavigationMixin, WorkdayMixin, FieldFillMixin
):
    """Deterministic sub-3s Playwright fast-filler for known ATS forms."""

    def __init__(
        self,
        memory_store: MemoryStore,
        credential_store: CredentialStore,
        inbox_verifier: InboxVerifier | None = None,
        auto_create_accounts: bool = True,
    ) -> None:
        self.memory_store = memory_store
        self.credential_store = credential_store
        self.inbox_verifier = inbox_verifier
        self.auto_create_accounts = auto_create_accounts
        self._notes: list[str] = []

    def _note(self, text: str) -> None:
        logger.info("Tier1: %s", text)
        self._notes.append(text)

    async def fill(
        self,
        cdp_url: str,
        job_url: str,
        ats_type: ATSType,
        resume_path: Path,
        profile: CandidateProfile,
        tenant_host: str,
        reuse_open_page: bool = False,
        last_url: str | None = None,
        last_target_id: str | None = None,
    ) -> Tier1Result:
        """Connect over CDP, fill deterministic fields, respect Submit guardrails, and disconnect.

        reuse_open_page: on Resume, keep working in the tab the human left open
        (they may have clicked Apply onto another page or site) instead of
        reloading the original job URL.
        """
        started = time.monotonic()
        self._notes = []
        final_page_url: str | None = None
        final_target_id: str | None = None
        filled_total = 0
        remaining_fields: list[dict[str, Any]] = []
        reached_review_step = False
        auth_pause_reason: str | None = None

        async with async_playwright() as p:
            browser = await p.chromium.connect_over_cdp(cdp_url)
            try:
                context = (
                    browser.contexts[0]
                    if browser.contexts
                    else await browser.new_context()
                )
                page = None
                if reuse_open_page:
                    # Resume / after the agent: the tab holding this job's form,
                    # never Chrome's New Tab page or a blank agent tab.
                    page = await pick_work_page(
                        list(context.pages),
                        job_url=job_url,
                        last_url=last_url,
                        last_target_id=last_target_id,
                    )
                    if page is not None:
                        self._note(f"working in the tab at {page.url[:100]}")
                if page is None:
                    # Run again after a failure: keep going in the tab that
                    # already holds this job (Workday rewrites the URL with
                    # /en-US/ and %2C, so startswith(job_url) opened a new tab).
                    page = await find_job_tab(
                        list(context.pages),
                        job_url=job_url,
                        last_url=last_url,
                        last_target_id=last_target_id,
                    )
                    if page is not None:
                        reuse_open_page = True
                        self._note(f"continuing in this job's open tab at {page.url[:100]}")
                if page is None:
                    blank = next(
                        (pg for pg in context.pages if pg.url == "about:blank"), None
                    )
                    page = blank if blank is not None else await context.new_page()
                    await page.goto(job_url, wait_until="domcontentloaded")

                if ats_type != "workday" and not reuse_open_page:
                    # Company career pages (asml.com) that hand off to Workday:
                    # go straight to the Workday posting and use its wizard.
                    wd_url = await _workday_link_on(page)
                    if wd_url:
                        self._note(f"company page links to Workday: {wd_url[:100]}")
                        await page.goto(wd_url, wait_until="domcontentloaded")
                        ats_type = "workday"
                        tenant_host = urlparse(wd_url).hostname or tenant_host

                if ats_type != "workday":
                    (
                        page,
                        filled_total,
                        remaining_fields,
                        reached_review_step,
                        auth_pause_reason,
                    ) = await self._fill_generic_flow(
                        context, page, ats_type, resume_path, profile, tenant_host,
                        job_url=job_url,
                    )
                else:
                    # Workday: open the form / sign in / create the account the
                    # same way, then run its own step loop below.
                    page, _, _, _, auth_pause_reason = await self._fill_generic_flow(
                        context, page, ats_type, resume_path, profile, tenant_host,
                        job_url=job_url, stop_at_form=True,
                    )

                if (
                    ats_type != "workday"
                    and auth_pause_reason is None
                    and not reached_review_step
                    and _is_workday_url(page.url)
                ):
                    # The generic flow followed an Apply link onto Workday.
                    self._note("landed on Workday; running its step loop")
                    ats_type = "workday"
                    tenant_host = urlparse(page.url).hostname or tenant_host
                    filled_before = filled_total
                else:
                    filled_before = 0
                if ats_type == "workday" and auth_pause_reason is None:
                    (
                        filled_total,
                        remaining_fields,
                        reached_review_step,
                        auth_pause_reason,
                    ) = await self._fill_workday_steps(
                        page, ats_type, resume_path, profile, tenant_host
                    )
                    filled_total += filled_before
                final_page_url = page.url
                final_target_id = await page_target_id(page)
            finally:
                # Disconnect CDP client only; keeps managed Chromium subprocess alive
                await browser.close()

        elapsed_ms = int((time.monotonic() - started) * 1000)
        return Tier1Result(
            filled_count=filled_total,
            remaining_fields=remaining_fields,
            reached_review_step=reached_review_step,
            auth_pause_reason=auth_pause_reason,
            elapsed_ms=elapsed_ms,
            page_url=final_page_url,
            target_id=final_target_id,
            notes=list(self._notes),
        )


_WORKDAY_HOST_RE = re.compile(r"(^|\.)(myworkdayjobs|myworkdaysite|workday)\.com$", re.I)


def _is_workday_url(url: str) -> bool:
    return bool(_WORKDAY_HOST_RE.search(urlparse(url or "").hostname or ""))


async def _workday_link_on(page: Any) -> str | None:
    """The Workday posting/apply URL a company careers page links to, if any."""
    try:
        hrefs = await page.evaluate(
            """() => Array.from(document.querySelectorAll('a[href]'))
                 .map(a => a.href)
                 .filter(h => /myworkdayjobs\\.com|myworkdaysite\\.com/i.test(h))"""
        )
    except Exception:  # noqa: BLE001 - a page that can't be read just keeps the old flow
        return None
    hrefs = [h for h in hrefs or [] if "/job/" in h or "/apply" in h]
    if not hrefs:
        return None
    # Prefer the posting's own Apply link.
    hrefs.sort(key=lambda h: (0 if h.rstrip("/").endswith("/apply") else 1, len(h)))
    return hrefs[0]
