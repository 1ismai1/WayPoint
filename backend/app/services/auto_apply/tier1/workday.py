"""Workday adapter: read the wizard's step title and walk its steps
(fill each step, click Next, stop at Review / Submit)."""

from __future__ import annotations

from pathlib import Path
from typing import Any

from playwright.async_api import Error as PlaywrightError
from playwright.async_api import Page

from app.services.ats_detector import ATSType
from app.services.auto_apply.guardrails import detect_otp_or_captcha, is_submit_control
from app.services.profile_store import CandidateProfile

_DETECT_WORKDAY_STEP_JS = """
() => {
  const isVisible = (el) => {
    if (!el) return false;
    const style = window.getComputedStyle(el);
    if (style.display === 'none' || style.visibility === 'hidden') return false;
    if (el.offsetParent === null && style.position !== 'fixed') return false;
    const rect = el.getBoundingClientRect();
    return rect.width > 0 && rect.height > 0;
  };
  const candidates = document.querySelectorAll(
    '[data-automation-id="stepTitle"], [data-automation-id="step-title"], [data-automation-id="progressBarActiveStep"], h1, h2'
  );
  for (const el of candidates) {
    if (isVisible(el)) {
      const txt = (el.textContent || '').trim();
      if (txt) return txt;
    }
  }
  return '';
}
"""


class WorkdayMixin:
    """Workday's own step loop, run after the generic flow opened the form."""

    async def _fill_workday_steps(
        self,
        page: Page,
        ats_type: ATSType,
        resume_path: Path,
        profile: CandidateProfile,
        tenant_host: str,
    ) -> tuple[int, list[dict[str, Any]], bool, str | None]:
        """Returns (filled, remaining_fields, reached_review_step, auth_pause_reason)."""
        filled_total = 0
        remaining_fields: list[dict[str, Any]] = []
        reached_review_step = False
        auth_pause_reason: str | None = None
        max_steps = 10
        for _ in range(max_steps):
            root = await self._resolve_target_root(page, ats_type)
            step_name = (
                await root.evaluate(_DETECT_WORKDAY_STEP_JS)
                if ats_type == "workday"
                else ""
            )

            step_filled, step_remaining = await self._fill_visible_fields(
                root, ats_type, resume_path, profile, tenant_host
            )
            filled_total += step_filled
            remaining_fields = step_remaining

            if ats_type != "workday":
                break

            # Stop on a step with unfilled required fields: clicking Next
            # would only bounce off Workday validation (and lose this
            # step's remaining_fields for the Tier 2 hand-off).
            if step_remaining:
                if "review" in step_name.lower():
                    reached_review_step = True
                break

            if "review" in step_name.lower():
                reached_review_step = True

            next_btn = root.locator(
                '[data-automation-id="bottom-navigation-next-button"]:visible'
            ).first
            if await next_btn.count() == 0:
                break

            btn_label = (await next_btn.inner_text()).strip() or (
                await next_btn.get_attribute("aria-label") or ""
            ).strip()
            btn_type = await next_btn.get_attribute("type")
            if is_submit_control(
                label=btn_label,
                automation_id="bottom-navigation-next-button",
                step_name=step_name,
                control_type=btn_type,
            ):
                if "review" in step_name.lower():
                    reached_review_step = True
                break

            await next_btn.click()
            # Workday swaps steps asynchronously: wait (max ~5s) for the
            # step title to change so the next pass never re-reads the
            # previous step's DOM.
            for _ in range(50):
                await page.wait_for_timeout(100)
                try:
                    new_root = await self._resolve_target_root(page, ats_type)
                    new_step = await new_root.evaluate(_DETECT_WORKDAY_STEP_JS)
                except PlaywrightError:
                    continue
                if new_step != step_name:
                    break

            auth_pause_reason = await detect_otp_or_captcha(page)
            if auth_pause_reason is not None:
                break
        return filled_total, remaining_fields, reached_review_step, auth_pause_reason
