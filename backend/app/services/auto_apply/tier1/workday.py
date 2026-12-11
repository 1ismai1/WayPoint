"""Workday adapter: read the wizard's step title and walk its steps
(fill each step, click Next, stop at Review / Submit)."""

from __future__ import annotations

import asyncio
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


# My Experience: sections with only an "Add" button and no rows yet.
# Returns [{key, heading}] for each one (button marked data-wp-add=key).
_EMPTY_ADD_SECTIONS_JS = """
() => {
  const vis = (el) => { const r = el.getBoundingClientRect(); return r.width > 0 && r.height > 0; };
  const out = [];
  const buttons = Array.from(document.querySelectorAll('button, [role="button"]')).filter(vis);
  for (const b of buttons) {
    // SuccessFactors puts an icon-font glyph before the word ("\\ue1f6 Add").
    const text = (b.innerText || '').replace(/[\\ue000-\\uf8ff]/g, '').replace(/\\s+/g, ' ').trim();
    const aria = (b.getAttribute('aria-label') || '').trim();
    const title = (b.getAttribute('title') || '').trim();
    if (!/^\\+?\\s*add$/i.test(text) && !/^add\\b/i.test(aria) && !/^add new row$/i.test(title)) continue;
    if (/another/i.test(text + ' ' + aria)) continue;
    let heading = '';
    let box = null;
    for (let n = b.parentElement, i = 0; n && n !== document.body && i < 6; n = n.parentElement, i++) {
      const h = n.querySelector('h2, h3, h4, legend');
      if (h) { heading = h.textContent.replace(/\\s+/g, ' ').trim(); box = n; break; }
    }
    const label = (heading + ' ' + aria).toLowerCase();
    let key = '';
    if (/educat/.test(label)) key = 'education';
    else if (/language/.test(label)) key = 'languages';
    else if (/work experience|employment|work history/.test(label)) key = 'work';
    if (!key || !box) continue;
    const rows = Array.from(box.querySelectorAll('input:not([type=hidden]), textarea, button[aria-haspopup="listbox"]')).filter(vis);
    if (rows.length) continue;
    b.setAttribute('data-wp-add', key);
    out.push({key, heading});
  }
  return out;
}
"""


# Visible Workday validation messages (error banner / per-field errors).
_WORKDAY_ERRORS_JS = """
() => {
  const vis = (el) => { const r = el.getBoundingClientRect(); return r.width > 0 && r.height > 0; };
  const out = [];
  const sel = '[data-automation-id="errorMessage"], [data-automation-id="errorBanner"], '
    + '[data-automation-id*="inputError"], [role="alert"]';
  for (const el of document.querySelectorAll(sel)) {
    if (!vis(el)) continue;
    const t = (el.innerText || '').replace(/\\s+/g, ' ').trim();
    if (t && !out.includes(t)) out.push(t);
  }
  return out.slice(0, 4).join(' | ').slice(0, 300);
}
"""


async def _workday_errors(page: Any) -> str:
    try:
        return str(await asyncio.wait_for(page.evaluate(_WORKDAY_ERRORS_JS), 3) or "")
    except Exception:  # noqa: BLE001 - only for the note
        return ""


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
            # step's remaining_fields for the Tier 2 hand-off). Optional
            # leftovers (a dropdown with a profile hint, an optional radio)
            # never block Save and Continue: the orchestrator only checks
            # required boxes, so stopping on them re-ran this step forever
            # without ever pressing the button.
            if any(f.get("required") for f in step_remaining):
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

            await self._press_workday_next(next_btn)
            # Workday swaps steps asynchronously: wait (max ~5s) for the
            # step title to change so the next pass never re-reads the
            # previous step's DOM.
            moved = False
            for _ in range(50):
                await page.wait_for_timeout(100)
                try:
                    new_root = await self._resolve_target_root(page, ats_type)
                    new_step = await new_root.evaluate(_DETECT_WORKDAY_STEP_JS)
                except PlaywrightError:
                    continue
                if new_step != step_name:
                    moved = True
                    break
            if not moved:
                # Still on the same step: Workday rejected it (an error banner),
                # so stop here for the human / next tier instead of looping.
                errors = await _workday_errors(page)
                self._note(
                    f"Workday stayed on '{step_name}' after Save and Continue; stopping"
                    + (f". Workday says: {errors}" if errors else "")
                )
                break

            auth_pause_reason = await detect_otp_or_captcha(page)
            if auth_pause_reason is not None:
                break
        return filled_total, remaining_fields, reached_review_step, auth_pause_reason

    async def _press_workday_next(self, next_btn: Any) -> None:
        """Save and Continue: a real click first; if something covers the
        button (a password-manager popup, a sticky footer) or it never becomes
        clickable, scroll it in and click it from the page itself."""
        try:
            await next_btn.scroll_into_view_if_needed(timeout=3000)
        except PlaywrightError:
            pass
        try:
            await next_btn.click(timeout=8000)
            return
        except PlaywrightError as exc:
            self._note(f"Save and Continue click blocked ({str(exc).splitlines()[0][:80]}); clicking it directly")
        await next_btn.evaluate("(el) => el.click()")

    async def _add_empty_rows(self, root: Any, profile: CandidateProfile) -> None:
        """Click "Add" on empty Work Experience / Education / Languages sections
        (Workday My Experience, SuccessFactors). Never "Add Another"."""
        wanted = {
            "work": bool(profile.current_employer),
            "education": bool(profile.university),
            "languages": bool((profile.languages or "").strip()),
        }
        try:
            sections = await root.evaluate(_EMPTY_ADD_SECTIONS_JS)
        except PlaywrightError:
            return
        for sec in sections or []:
            key = sec.get("key", "")
            if not wanted.get(key):
                continue
            btn = root.locator(f'[data-wp-add="{key}"]').first
            try:
                await btn.click(timeout=3000)
                await asyncio.sleep(0.7)
                self._note(f"added a row in '{sec.get('heading') or key}'")
            except PlaywrightError:
                continue
