"""Open the application: click Apply, handle popups, menus and new tabs, and walk Next/Continue on generic sites."""

from __future__ import annotations

import logging
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from playwright.async_api import Error as PlaywrightError
from playwright.async_api import Frame, Page

from app.services.ats_detector import ATSType
from app.services.auto_apply.guardrails import (
    FORWARD_WIZARD_LABELS,
    detect_otp_or_captcha,
    is_entry_apply_control,
    is_submit_control,
)
from app.services.auto_apply.tier1.account_flow import _DETECT_SIGNUP_FORM_JS
from app.services.auto_apply.tier1.google_signin import _FIND_GOOGLE_SIGNIN_JS
from app.services.auto_apply.tier1.page_inspect import (
    _DISMISS_COOKIE_JS,
    _FIND_EMAIL_SIGNIN_OPTION_JS,
    _FIND_GUEST_OPTION_JS,
    _PAGE_SIGNATURE_JS,
    _PAGE_STATE_JS,
)
from app.services.profile_store import CandidateProfile

logger = logging.getLogger(__name__)


_LOOKS_LIKE_AUTH_PAGE_JS = """
() => {
  const vis = (el) => { const r = el.getBoundingClientRect(); return r.width > 0 && r.height > 0; };
  const head = Array.from(document.querySelectorAll('h1, h2, [data-automation-id="pageHeader"]'))
    .filter(vis).map((h) => h.textContent || '').join(' ').toLowerCase();
  const pws = Array.from(document.querySelectorAll('input[type="password"]')).filter(vis).length;
  return pws === 1 || /(create account|sign in|log ?in|register)/.test(head);
}
"""

GENERIC_MAX_STEPS = 12
ENTRY_MAX_HOPS = 3


class NavigationMixin:
    """Clicking through Apply buttons, menus, tabs and wizard steps."""

    async def _resolve_target_root(self, page: Page, ats_type: ATSType) -> Page | Frame:
        if ats_type == "amd_icims":
            iframe_handle = await page.query_selector("#icims_content_iframe")
            if iframe_handle is not None:
                # Ensure frame_locator resolves the embedded iCIMS frame cleanly
                await page.frame_locator("#icims_content_iframe").locator("body").wait_for(
                    state="attached", timeout=3000
                )
                frame = await iframe_handle.content_frame()
                if frame is not None:
                    return frame
        return page

    async def _click_and_settle(
        self,
        context: Any,
        page: Page,
        root: Page | Frame,
        selector: str,
        ats_type: ATSType = "generic",
    ) -> Page:
        """Click a control and wait for whatever it opens: a new tab, a new URL,
        or an in-place re-render. Returns the page to keep working in."""
        before_pages = list(context.pages)
        try:
            before_sig = await root.evaluate(_PAGE_SIGNATURE_JS)
        except PlaywrightError:
            before_sig = ""
        locator = root.locator(selector).first
        try:
            await locator.click(timeout=5000)
        except PlaywrightError:
            # Overlays (cookie bars, sticky headers) can intercept the pointer.
            try:
                await locator.evaluate("(el) => el.click()")
            except PlaywrightError:
                return page

        target = page
        for _ in range(80):  # ~8s
            try:
                await page.wait_for_timeout(100)
            except PlaywrightError:
                pass
            fresh = [
                pg for pg in context.pages
                if pg not in before_pages and not pg.is_closed()
            ]
            if fresh:
                target = fresh[-1]
                break
            if page.is_closed():
                break
            try:
                cur_root = await self._resolve_target_root(page, ats_type)
                if await cur_root.evaluate(_PAGE_SIGNATURE_JS) != before_sig:
                    break
            except PlaywrightError:
                continue  # mid-navigation
        try:
            await target.wait_for_load_state("domcontentloaded", timeout=10000)
            await target.wait_for_timeout(800)  # let SPA forms render
        except PlaywrightError:
            pass
        try:
            await target.bring_to_front()
        except PlaywrightError:
            pass
        return target

    async def _press_like_a_person(
        self,
        context: Any,
        page: Page,
        root: Page | Frame,
        selector: str,
        fallback_js: bool = False,
    ) -> Page:
        """Click where a person would: the mouse at the button's centre. Workday lays
        an invisible click_filter div over its buttons that takes the real click, so
        a DOM-level click on the <button> itself does nothing."""
        locator = root.locator(selector).first
        try:
            await locator.scroll_into_view_if_needed(timeout=3000)
            box = await locator.bounding_box()
        except PlaywrightError:
            box = None
        if box and box["width"] > 0 and box["height"] > 0:
            try:
                await page.mouse.click(box["x"] + box["width"] / 2, box["y"] + box["height"] / 2)
                await page.wait_for_timeout(300)
                if fallback_js:
                    await locator.evaluate(
                        "(el) => { const f = el.parentElement && el.parentElement.querySelector("
                        "'[data-automation-id=\"click_filter\"]'); (f || el).click(); }"
                    )
                return page
            except PlaywrightError:
                pass
        return await self._click_and_settle(context, page, root, selector)

    async def _fill_generic_flow(
        self,
        context: Any,
        page: Page,
        ats_type: ATSType,
        resume_path: Path,
        profile: CandidateProfile,
        tenant_host: str,
        job_url: str = "",
        stop_at_form: bool = False,
    ) -> tuple[Page, int, list[dict[str, Any]], bool, str | None]:
        """Click Apply until a form shows, sign in (or create the account) if
        asked, fill each page and click Next/Continue. Never clicks a final
        Submit. stop_at_form: return as soon as the form shows (Workday has its
        own step loop)."""
        filled_total = 0
        remaining: list[dict[str, Any]] = []
        reached_review = False
        entry_hops = 0
        advanced = False
        account_attempted = False
        inbox_attempts = 0
        captcha_noted = False
        guest_clicked = False
        email_signin_clicked = False
        google_signin_tried = False
        auth_waits = 0
        cookie_dismissed = False

        for _ in range(GENERIC_MAX_STEPS):
            gate = await detect_otp_or_captcha(page)
            if gate == "otp" and inbox_attempts < 1:
                # e.g. a login code: fetch it from the inbox if we can.
                inbox_attempts += 1
                page, gate = await self._verify_via_inbox(
                    context, page, tenant_host,
                    datetime.now(timezone.utc) - timedelta(minutes=5), job_url,
                )
                if gate is None:
                    entry_hops = 0
                    continue
            if gate == "captcha":
                # A CAPTCHA at the bottom of an application form is the human's
                # to tick before Submit; only a CAPTCHA wall blocks filling.
                probe = await (await self._resolve_target_root(page, ats_type)).evaluate(
                    _PAGE_STATE_JS
                )
                if probe.get("fieldCount", 0) >= 2 or probe.get("hasFile"):
                    if not captcha_noted:
                        self._note("CAPTCHA on the form: filling anyway; tick it before Submit")
                        captcha_noted = True
                    gate = None
            if gate is not None:
                self._note(f"paused: {gate}")
                return page, filled_total, remaining, reached_review, gate
            root = await self._resolve_target_root(page, ats_type)

            if not cookie_dismissed:
                try:
                    cookie = await root.evaluate(_DISMISS_COOKIE_JS)
                except PlaywrightError:
                    cookie = None
                if cookie:
                    cookie_dismissed = True
                    self._note(f"cookie banner: clicked {cookie!r}")
                    await page.wait_for_timeout(500)

            guest = await root.evaluate(_FIND_GUEST_OPTION_JS)
            if guest and not guest_clicked:
                guest_clicked = True
                self._note(f"clicking {guest!r} (no account needed)")
                page = await self._click_and_settle(
                    context, page, root, '[data-wp-guest="1"]', ats_type
                )
                continue

            email_option = await root.evaluate(_FIND_EMAIL_SIGNIN_OPTION_JS)
            if email_option and not email_signin_clicked:
                # "Sign in with Apple / Google / email": take the email route.
                email_signin_clicked = True
                self._note(f"clicking {email_option!r} (never Apple/Google)")
                page = await self._click_and_settle(
                    context, page, root, '[data-wp-email-signin="1"]', ats_type
                )
                continue

            # No saved login for this site but it offers "Continue with Google":
            # use the Chrome profile's Google login (never types a password).
            if (
                not google_signin_tried
                and not email_option
                and self.credential_store is not None
                and self.credential_store.get_credentials(tenant_host) is None
            ):
                google_label = await root.evaluate(_FIND_GOOGLE_SIGNIN_JS)
                if google_label:
                    google_signin_tried = True
                    page, gate = await self._google_signin(context, page, root, profile)
                    if gate is not None:
                        return page, filled_total, remaining, reached_review, gate
                    entry_hops = 0
                    continue

            signup = await root.evaluate(_DETECT_SIGNUP_FORM_JS)
            if signup.get("found") and not self._has_site_login(tenant_host):
                gate = "sign_in"
            else:
                gate = await self._handle_sign_in(
                    root, page, tenant_host, pause_without_creds=True
                )
            if gate == "sign_in" and self.auto_create_accounts and not account_attempted:
                account_attempted = True
                page, gate = await self._create_account(
                    context, page, profile, tenant_host, job_url
                )
                if gate is None:
                    entry_hops = 0
                    continue
            if gate is not None:
                return page, filled_total, remaining, reached_review, gate
            root = await self._resolve_target_root(page, ats_type)

            state = await root.evaluate(_PAGE_STATE_JS)
            # Single-page apps (UKG, Workday...) draw the page after load: give
            # them a few seconds before deciding there is no form / no Apply.
            # A blank page (no buttons at all yet) gets longer, and a sign-in
            # chooser that appears meanwhile is handled at the top of the loop.
            chooser_appeared = False
            for waited in range(15):
                if state.get("fieldCount") or state.get("hasFile") or any(
                    c["kind"] in ("entry", "forward") for c in state.get("controls", [])
                ):
                    break
                if waited >= 8 and state.get("controls"):
                    break
                if not email_signin_clicked and await root.evaluate(_FIND_EMAIL_SIGNIN_OPTION_JS):
                    chooser_appeared = True
                    break
                await page.wait_for_timeout(1000)
                root = await self._resolve_target_root(page, ats_type)
                state = await root.evaluate(_PAGE_STATE_JS)
            if chooser_appeared:
                continue
            controls: list[dict[str, Any]] = state.get("controls", [])
            self._note(
                f"{page.url[:120]} fields={state.get('fieldCount', 0)} "
                f"buttons={[c['label'] for c in controls][:12]}"
            )
            step_name = "review" if state.get("review") else ""
            # Any real field counts: "Apply now" next to even one field could be
            # the final button of a short form, so it is never clicked there.
            has_form = bool(
                state.get("fieldCount", 0) >= 1
                or state.get("hasFile")
                or state.get("hasTextarea")
            )

            can_open = not (advanced or filled_total or entry_hops >= ENTRY_MAX_HOPS)
            if not has_form and can_open and any(
                c["kind"] == "entry" for c in controls
            ):
                # Job description (or a landing page): open the application.
                cookie = next((c for c in controls if c["kind"] == "cookie"), None)
                if cookie is not None:
                    page = await self._click_and_settle(
                        context, page, root, f'[data-wp-cand="{cookie["token"]}"]', ats_type
                    )
                    root = await self._resolve_target_root(page, ats_type)
                    state = await root.evaluate(_PAGE_STATE_JS)
                    controls = state.get("controls", [])
                entry = next(
                    (
                        # A popup's own buttons first, anything under an overlay last.
                        c for c in sorted(
                            controls,
                            key=lambda c: (bool(c.get("covered")), not c.get("in_dialog")),
                        )
                        if c["kind"] == "entry"
                        and not c.get("external_oauth")
                        and is_entry_apply_control(
                            c["label"], page_has_form_fields=False, step_name=step_name
                        )
                    ),
                    None,
                )
                if entry is None:
                    self._note("no button matched Apply / Apply now / Start application")
                if entry is not None and entry.get("menu_toggle"):
                    # "Apply now ▾" (SuccessFactors, Radancy): open the menu, then
                    # take its plain Apply option, never Apply with LinkedIn.
                    entry = await self._open_apply_menu(page, root, entry, step_name)
                    root = await self._resolve_target_root(page, ats_type)
                if entry is not None:
                    self._note(f"clicking {entry['label']!r}")
                    page = await self._click_and_settle(
                        context, page, root, f'[data-wp-cand="{entry["token"]}"]', ats_type
                    )
                    entry_hops += 1
                    continue
                # Nothing we recognise as Apply: fill whatever is on the page.

            if stop_at_form:
                # Workday draws its Create Account page in pieces: the email box
                # shows before the password boxes. Give a page that looks like
                # a sign-in / create-account page a moment to finish, so the
                # account step sees both passwords instead of filling the email
                # only (ADI, 2026-12-08).
                if auth_waits < 5 and await root.evaluate(_LOOKS_LIKE_AUTH_PAGE_JS):
                    auth_waits += 1
                    await page.wait_for_timeout(1000)
                    continue
                break

            step_filled, remaining = await self._fill_visible_fields(
                root, ats_type, resume_path, profile, tenant_host
            )
            filled_total += step_filled

            if step_name:
                reached_review = True
                break
            if remaining:
                # Required answers missing: Tier 2 / the human finish this page.
                break

            forward = next(
                (
                    c for c in controls
                    if c["kind"] == "forward"
                    and c["label"].strip().lower() in FORWARD_WIZARD_LABELS
                    and not is_submit_control(
                        c["label"],
                        automation_id=c.get("automation_id"),
                        step_name=step_name,
                        control_type=c.get("control_type"),
                    )
                ),
                None,
            )
            if forward is None:
                break  # last page: only Submit left, which the human clicks
            self._note(f"clicking {forward['label']!r}")
            try:
                before_sig = await root.evaluate(_PAGE_SIGNATURE_JS)
            except PlaywrightError:
                before_sig = None
            page = await self._click_and_settle(
                context, page, root, f'[data-wp-cand="{forward["token"]}"]', ats_type
            )
            advanced = True
            try:
                after_sig = await (await self._resolve_target_root(page, ats_type)).evaluate(
                    _PAGE_SIGNATURE_JS
                )
            except PlaywrightError:
                after_sig = None
            if before_sig is not None and after_sig == before_sig:
                # Same page after Next: the site refused (an error on the page)
                # or it's a single-page form. Don't click it again and again.
                self._note(f"{forward['label']!r} didn't move to a new page; stopping here")
                break

        return page, filled_total, remaining, reached_review, None

    async def _open_apply_menu(
        self, page: Page, root: Page | Frame, toggle: dict[str, Any], step_name: str
    ) -> dict[str, Any] | None:
        """Click an Apply button that opens a menu and return the menu's own
        Apply option (a fresh control from the re-read page), or None."""
        self._note(f"opening the {toggle['label']!r} menu")
        locator = root.locator(f'[data-wp-cand="{toggle["token"]}"]').first
        try:
            await locator.click(timeout=5000)
        except PlaywrightError:
            try:
                await locator.evaluate("(el) => el.click()")
            except PlaywrightError:
                return None
        for _ in range(10):  # menus open at once; give slow ones ~2s
            await page.wait_for_timeout(200)
            state = await root.evaluate(_PAGE_STATE_JS)
            options = [
                c for c in state.get("controls", [])
                if c["kind"] == "entry"
                and not c.get("menu_toggle")
                and not c.get("external_oauth")
                and is_entry_apply_control(
                    c["label"], page_has_form_fields=False, step_name=step_name
                )
            ]
            if options:
                options.sort(key=lambda c: not c.get("in_menu"))
                return options[0]
        self._note("the Apply menu had no plain Apply option")
        return None
