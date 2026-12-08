"""Sign-in, account creation, email verification and signup terms."""

from __future__ import annotations

import logging
import secrets
import string
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

from playwright.async_api import Error as PlaywrightError
from playwright.async_api import Frame, Page

from app.services.auto_apply.guardrails import (
    detect_otp_or_captcha,
    is_account_create_control,
    is_submit_control,
    is_verification_control,
)
from app.services.credential_store import CATCH_ALL_SCOPES
from app.services.profile_store import CandidateProfile

logger = logging.getLogger(__name__)

_DETECT_SIGNIN_FORM_JS = """
() => {
  const isVisible = (el) => {
    if (!el) return false;
    const style = window.getComputedStyle(el);
    if (style.display === 'none' || style.visibility === 'hidden') return false;
    if (el.offsetParent === null && style.position !== 'fixed') return false;
    const rect = el.getBoundingClientRect();
    return rect.width > 0 && rect.height > 0;
  };

  for (const pwd of document.querySelectorAll('input[type="password"]')) {
    if (!isVisible(pwd)) continue;
    const container = pwd.closest('form, section, [role="dialog"]') || document.body;
    const buttons = Array.from(container.querySelectorAll('button, input[type="submit"], input[type="button"]'))
      .filter(isVisible);
    const signInBtn = buttons.find((btn) => {
      const txt = (btn.innerText || btn.value || btn.getAttribute('aria-label') || '').toLowerCase();
      return /\\b(sign\\s*in|sign\\s*on|log\\s*in|login)\\b/.test(txt);
    });
    if (!signInBtn) continue;

    pwd.setAttribute('data-wp-signin-password', '1');
    signInBtn.setAttribute('data-wp-signin-btn', '1');

    const emailInput = Array.from(container.querySelectorAll('input'))
      .filter((el) => isVisible(el) && el !== pwd)
      .find((el) => {
        const t = (el.getAttribute('type') || 'text').toLowerCase();
        if (['hidden', 'submit', 'button', 'password', 'checkbox', 'radio', 'file'].includes(t)) return false;
        if (t === 'email') return true;
        const hint = [el.name, el.id, el.placeholder, el.getAttribute('aria-label') || ''].join(' ').toLowerCase();
        return /(email|user|login|account)/.test(hint);
      });
    if (emailInput) {
      emailInput.setAttribute('data-wp-signin-email', '1');
    }
    return {
      found: true,
      hasEmail: Boolean(emailInput),
      buttonLabel: (signInBtn.innerText || signInBtn.value || signInBtn.getAttribute('aria-label') || '').trim(),
      buttonType: (signInBtn.getAttribute('type') || 'button').toLowerCase(),
      automationId: signInBtn.getAttribute('data-automation-id') || null,
    };
  }
  return { found: false };
}
"""


# Account signup form: password + confirm-password boxes. Marks the email,
# password and terms boxes and lists the buttons in the same container.
_DETECT_SIGNUP_FORM_JS = """
() => {
  const isVisible = (el) => {
    if (!el) return false;
    const style = window.getComputedStyle(el);
    if (style.display === 'none' || style.visibility === 'hidden') return false;
    if (el.offsetParent === null && style.position !== 'fixed') return false;
    const rect = el.getBoundingClientRect();
    return rect.width > 0 && rect.height > 0;
  };
  const norm = (v) => (v || '').replace(/\\s+/g, ' ').trim();
  ['data-wp-su-pw', 'data-wp-su-email', 'data-wp-su-terms', 'data-wp-su-btn'].forEach((a) =>
    document.querySelectorAll(`[${a}]`).forEach((n) => n.removeAttribute(a)));

  const pws = Array.from(document.querySelectorAll('input[type="password"]')).filter(isVisible);
  if (pws.length < 2) return { found: false, passwordCount: pws.length };
  let container = pws[0].closest('form, [role="dialog"], section, main') || document.body;
  if (!pws.every((p) => container.contains(p))) container = document.body;

  pws.forEach((p, i) => p.setAttribute('data-wp-su-pw', String(i)));
  let emails = 0;
  for (const el of container.querySelectorAll('input')) {
    if (!isVisible(el)) continue;
    const t = (el.getAttribute('type') || 'text').toLowerCase();
    if (['hidden', 'password', 'checkbox', 'radio', 'submit', 'button', 'file'].includes(t)) continue;
    const hint = [el.name, el.id, el.placeholder, el.getAttribute('aria-label') || '',
      el.getAttribute('data-automation-id') || '',
      el.id ? (document.querySelector(`label[for="${CSS.escape(el.id)}"]`)?.textContent || '') : ''].join(' ').toLowerCase();
    if (t === 'email' || /(e-?mail|user ?name|user ?id|login)/.test(hint)) {
      el.setAttribute('data-wp-su-email', String(emails++));
    }
  }
  let terms = 0;
  for (const cb of container.querySelectorAll('input[type="checkbox"]')) {
    const label = norm((cb.closest('label')?.textContent || '') + ' ' +
      (cb.id ? (document.querySelector(`label[for="${CSS.escape(cb.id)}"]`)?.textContent || '') : '') + ' ' +
      (cb.getAttribute('aria-label') || '') + ' ' + (cb.getAttribute('data-automation-id') || '')).toLowerCase();
    if (/(marketing|newsletter|promot|job alert|sms|text message|offers)/.test(label)) continue;
    if (/(terms|privacy|agree|consent|policy|accept|createaccountcheckbox)/.test(label)) {
      cb.setAttribute('data-wp-su-terms', String(terms++));
    }
  }
  const buttons = [];
  let idx = 0;
  for (const b of container.querySelectorAll('button, input[type="submit"], [role="button"], a')) {
    if (!isVisible(b)) continue;
    const label = norm(b.innerText || b.value || b.getAttribute('aria-label') || '');
    if (!label || label.length > 40) continue;
    b.setAttribute('data-wp-su-btn', String(idx));
    buttons.push({ token: String(idx++), label });
  }
  return { found: true, passwordCount: pws.length, emailCount: emails, termsCount: terms, buttons };
}
"""

# Signup forms that take the privacy/terms consent in a popup instead of a
# checkbox (SuccessFactors: "Read and accept the data privacy statement").
_OPEN_TERMS_DIALOG_JS = """
() => {
  const isVisible = (el) => {
    const style = window.getComputedStyle(el);
    if (style.display === 'none' || style.visibility === 'hidden') return false;
    const rect = el.getBoundingClientRect();
    return rect.width > 0 && rect.height > 0;
  };
  const re = /(read and accept|accept the (data )?privacy|privacy (statement|policy|notice)|terms of use|terms (and|&) conditions)/;
  for (const el of document.querySelectorAll('a, button, [role="button"]')) {
    if (!isVisible(el)) continue;
    const label = (el.innerText || el.getAttribute('aria-label') || '').replace(/\\s+/g, ' ').trim().toLowerCase();
    if (!label || label.length > 120 || !re.test(label)) continue;
    const href = (el.getAttribute('href') || '').trim();
    const opensDialog = (el.getAttribute('aria-haspopup') || '').toLowerCase() === 'dialog'
      || /accept/.test(label) && (!href || href === '#' || href.startsWith('javascript:'));
    if (!opensDialog) continue;
    el.click();
    return label.slice(0, 80);
  }
  return null;
}
"""

_ACCEPT_TERMS_DIALOG_JS = """
() => {
  const isVisible = (el) => {
    const style = window.getComputedStyle(el);
    if (style.display === 'none' || style.visibility === 'hidden') return false;
    const rect = el.getBoundingClientRect();
    return rect.width > 0 && rect.height > 0;
  };
  const dialogs = Array.from(document.querySelectorAll('[role="dialog"], [role="alertdialog"], [aria-modal="true"]')).filter(isVisible);
  for (const d of dialogs.reverse()) {
    for (const b of d.querySelectorAll('button, input[type="button"], input[type="submit"], a, [role="button"]')) {
      if (!isVisible(b)) continue;
      const label = (b.innerText || b.value || '').replace(/\\s+/g, ' ').trim().toLowerCase();
      if (/^(accept|i accept|agree|i agree|accept (and|&) continue|ok, i agree)$/.test(label)) {
        b.click();
        return label;
      }
    }
  }
  return null;
}
"""

# Pre-ticked "send me job alerts / notifications" boxes on a signup form.
_UNTICK_MARKETING_JS = """
() => {
  let n = 0;
  for (const cb of document.querySelectorAll('input[type="checkbox"]')) {
    if (!cb.checked || cb.disabled) continue;
    // Its own label; else the small row around it (SuccessFactors uses a table row).
    let text = (cb.labels && cb.labels[0] && cb.labels[0].textContent) || '';
    if (!text) {
      const box = cb.closest('tr, li, .form-group') || cb.parentElement;
      const boxText = box ? (box.textContent || '') : '';
      if (boxText.length < 200) text = boxText;
    }
    const label = text + ' ' + (cb.name || '') + ' ' + (cb.id || '');
    if (/(notification|newsletter|marketing|job alert|promot|offers|sms|text message|emailenabled)/i.test(label)
        && !/(terms|privacy|consent|agree)/i.test(label)) {
      cb.click();
      n += 1;
    }
  }
  return n;
}
"""


# Link/button from a sign-in page to the signup page.
_FIND_CREATE_ACCOUNT_LINK_JS = """
() => {
  const isVisible = (el) => {
    const style = window.getComputedStyle(el);
    if (style.display === 'none' || style.visibility === 'hidden') return false;
    const rect = el.getBoundingClientRect();
    return rect.width > 0 && rect.height > 0;
  };
  document.querySelectorAll('[data-wp-create-link]').forEach((n) => n.removeAttribute('data-wp-create-link'));
  const re = /(create (an |a new |new |your |my )?(account|profile)|\\bsign ?up\\b|\\bregister\\b|new user|create one|join now|need an account|don'?t have an account)/;
  for (const el of document.querySelectorAll('a, button, [role="button"], [role="link"]')) {
    if (!isVisible(el)) continue;
    const label = (el.innerText || el.getAttribute('aria-label') || '').replace(/\\s+/g, ' ').trim().toLowerCase().replace(/’/g, "'");
    if (label.length > 60) continue;
    if (re.test(label) || el.getAttribute('data-automation-id') === 'createAccountLink') {
      el.setAttribute('data-wp-create-link', '1');
      return label;
    }
  }
  return null;
}
"""

# Sign-in pages that first ask "how": Apple / Google / email (Workday). Only the
# email route is ever taken, never a third-party (Apple, Google...) login.
# Visible error after a signup click ("account already exists", Workday's error
# banner, invalid password...). Returns its text or null.
_SIGNUP_ERROR_JS = r"""
() => {
  const vis = (el) => {
    const st = window.getComputedStyle(el);
    if (st.display === 'none' || st.visibility === 'hidden') return false;
    const r = el.getBoundingClientRect();
    return r.width > 0 && r.height > 0;
  };
  const sel = '[data-automation-id*="error" i], [data-automation-id*="Error"], [role="alert"], '
    + '[aria-live="assertive"], .error, .error-message, .errorMessage, .alert-danger';
  for (const el of document.querySelectorAll(sel)) {
    if (!vis(el)) continue;
    const t = (el.innerText || '').replace(/\s+/g, ' ').trim();
    if (t.length >= 4 && t.length <= 400) return t;
  }
  const body = (document.body && document.body.innerText) || '';
  const m = body.match(/[^.\n]*(already (exists|registered|in use|been used|associated)|account with this email)[^.\n]*/i);
  return m ? m[0].trim().slice(0, 300) : null;
}
"""

_NEEDS_EMAIL_VERIFY_JS = """
() => /(verify your email|verification (email|link)|check your (email|inbox)|confirm your email|activation (email|link)|activate your account|sent (you )?an? (email|link)|we('ve| have) sent)/i
  .test(document.body ? document.body.innerText : '')
"""

# Email-code boxes: one input, or one box per digit. Lists Verify-style buttons.
_FIND_CODE_INPUTS_JS = """
() => {
  const isVisible = (el) => {
    const style = window.getComputedStyle(el);
    if (style.display === 'none' || style.visibility === 'hidden') return false;
    const rect = el.getBoundingClientRect();
    return rect.width > 0 && rect.height > 0;
  };
  ['data-wp-code', 'data-wp-code-btn'].forEach((a) =>
    document.querySelectorAll(`[${a}]`).forEach((n) => n.removeAttribute(a)));
  const re = /(otp|mfa|2fa|passcode|code|pin|token|verification)/i;
  const inputs = Array.from(document.querySelectorAll('input')).filter((el) => {
    if (!isVisible(el) || el.disabled) return false;
    const t = (el.getAttribute('type') || 'text').toLowerCase();
    if (!['text', 'tel', 'number', 'password'].includes(t)) return false;
    if (t === 'password' && el.getAttribute('autocomplete') !== 'one-time-code') return false;
    const hint = [el.name, el.id, el.placeholder, el.getAttribute('aria-label') || '', el.getAttribute('autocomplete') || ''].join(' ');
    return re.test(hint) || el.maxLength === 1;
  });
  inputs.forEach((el, i) => el.setAttribute('data-wp-code', String(i)));
  const split = inputs.length >= 4 && inputs.every((el) => el.maxLength === 1);
  const buttons = [];
  let idx = 0;
  for (const b of document.querySelectorAll('button, input[type="submit"], [role="button"]')) {
    if (!isVisible(b)) continue;
    const label = (b.innerText || b.value || b.getAttribute('aria-label') || '').replace(/\\s+/g, ' ').trim();
    if (!label || label.length > 30) continue;
    b.setAttribute('data-wp-code-btn', String(idx));
    buttons.push({ token: String(idx++), label });
  }
  return { count: inputs.length, split, buttons };
}
"""


def _generate_password() -> str:
    """16 chars with upper, lower, digit and symbol: passes typical ATS rules."""
    alphabet = string.ascii_letters + string.digits
    core = "".join(secrets.choice(alphabet) for _ in range(12))
    return f"{core}{secrets.choice(string.ascii_uppercase)}{secrets.choice(string.ascii_lowercase)}{secrets.choice(string.digits)}!"


class AccountFlowMixin:
    """Sign in, create an account and verify email for Tier1PlaywrightFiller."""

    async def _handle_sign_in(
        self,
        root: Page | Frame,
        page: Page,
        tenant_host: str,
        pause_without_creds: bool = False,
    ) -> str | None:
        """Sign in with saved credentials when a login form is showing.

        pause_without_creds: on generic sites, a login wall with no saved (or
        working) login pauses for the human ("sign_in") instead of being
        treated as an application form.
        """
        info = await root.evaluate(_DETECT_SIGNIN_FORM_JS)
        if not isinstance(info, dict) or not info.get("found"):
            return None

        creds = self.credential_store.get_credentials(tenant_host)
        if creds is None:
            self._note("sign-in page, but no saved login (not even \"everything\")")
            return "sign_in" if pause_without_creds else None
        self._note(
            "sign-in page: trying the saved login for this site"
            if self._has_site_login(tenant_host)
            else "sign-in page: trying your catch-all (\"everything\") login"
        )

        email, password = creds
        if info.get("hasEmail"):
            await root.locator('[data-wp-signin-email="1"]').fill(email)
        await root.locator('[data-wp-signin-password="1"]').fill(password)

        if not is_submit_control(
            info.get("buttonLabel", ""),
            automation_id=info.get("automationId"),
            control_type=info.get("buttonType"),
        ):
            await root.locator('[data-wp-signin-btn="1"]').click()
            await page.wait_for_timeout(150)
            if pause_without_creds:
                # Give the login a moment to land, then check it actually worked.
                try:
                    await page.wait_for_load_state("domcontentloaded", timeout=10000)
                except PlaywrightError:
                    pass
                await page.wait_for_timeout(1500)

        gate = await detect_otp_or_captcha(page)
        if gate is not None:
            return gate
        if pause_without_creds:
            try:
                still = await root.evaluate(_DETECT_SIGNIN_FORM_JS)
            except PlaywrightError:
                still = None
            if isinstance(still, dict) and still.get("found"):
                self._note("login didn't go through (no account yet, or wrong password)")
                return "sign_in"
            self._note("signed in")
        return None

    def _has_site_login(self, tenant_host: str) -> bool:
        norm = self.credential_store._normalize_scope(tenant_host)
        return self.credential_store._read_keyring_scope(norm) is not None

    async def _verify_via_inbox(
        self,
        context: Any,
        page: Page,
        tenant_host: str,
        since: datetime,
        job_url: str,
    ) -> tuple[Page, str | None]:
        """Finish email verification from the inbox: type the code, or open the
        link. Returns ("otp") when it can't, so the human does it."""
        if self.inbox_verifier is None or not self.inbox_verifier.is_configured():
            return page, "otp"
        hit = await self.inbox_verifier.wait_for_verification(since, tenant_host)
        if hit is None:
            return page, "otp"

        if hit.code:
            root = await self._resolve_target_root(page, "generic")
            info = await root.evaluate(_FIND_CODE_INPUTS_JS)
            if not info.get("count"):
                return page, "otp"
            if info.get("split"):
                for i, ch in enumerate(hit.code[: info["count"]]):
                    await root.locator(f'[data-wp-code="{i}"]').fill(ch)
            else:
                await root.locator('[data-wp-code="0"]').fill(hit.code)
            btn = next(
                (
                    b for b in info.get("buttons", [])
                    if is_verification_control(b["label"], page_has_code_field=True)
                ),
                None,
            )
            if btn is not None:
                page = await self._click_and_settle(
                    context, page, root, f'[data-wp-code-btn="{btn["token"]}"]'
                )
            else:
                await page.wait_for_timeout(2000)  # some forms auto-submit the code
            return page, await detect_otp_or_captcha(page)

        # Verification link: open it in its own tab, then go back to the job.
        link_page = await context.new_page()
        try:
            await link_page.goto(hit.link, wait_until="domcontentloaded", timeout=30000)
            await link_page.wait_for_timeout(3000)
        except PlaywrightError:
            pass
        finally:
            await link_page.close()
        try:
            await page.goto(job_url, wait_until="domcontentloaded")
            await page.wait_for_timeout(800)
        except PlaywrightError:
            pass
        return page, None

    async def _create_account(
        self,
        context: Any,
        page: Page,
        profile: CandidateProfile,
        tenant_host: str,
        job_url: str,
    ) -> tuple[Page, str | None]:
        """Create a job-site account (user-approved), save its login, verify
        the email if asked. Returns a pause reason when a human is needed."""
        root = await self._resolve_target_root(page, "generic")
        info = await root.evaluate(_DETECT_SIGNUP_FORM_JS)
        if not info.get("found"):
            link = await root.evaluate(_FIND_CREATE_ACCOUNT_LINK_JS)
            if link is None:
                self._note("no Create account / Sign up link on the page")
                return page, "sign_in"
            self._note(f"clicking {link!r} to make an account")
            page = await self._click_and_settle(
                context, page, root, '[data-wp-create-link="1"]'
            )
            root = await self._resolve_target_root(page, "generic")
            info = await root.evaluate(_DETECT_SIGNUP_FORM_JS)
            if not info.get("found"):
                self._note("signup page has no password + confirm-password boxes")
                return page, "sign_in"

        # Use the catch-all login if there is one (the user knows it), else a
        # strong generated password. Either way it is saved for this site.
        creds = next(
            (
                c for c in (
                    self.credential_store._read_keyring_scope(scope)
                    for scope in CATCH_ALL_SCOPES
                )
                if c is not None
            ),
            None,
        )
        email_addr, password = creds if creds else (profile.email, _generate_password())
        if not email_addr:
            return page, "sign_in"

        for i in range(int(info.get("emailCount", 0))):
            await root.locator(f'[data-wp-su-email="{i}"]').fill(email_addr)
        for i in range(int(info.get("passwordCount", 0))):
            await root.locator(f'[data-wp-su-pw="{i}"]').fill(password)
        for i in range(int(info.get("termsCount", 0))):
            try:
                await root.locator(f'[data-wp-su-terms="{i}"]').check(timeout=3000)
            except PlaywrightError:
                await root.locator(f'[data-wp-su-terms="{i}"]').evaluate(
                    "(el) => { if (!el.checked) el.click(); }"
                )
        # Name / phone / anything else the profile answers.
        _, remaining = await self._fill_visible_fields(
            root, "generic", Path(""), profile, tenant_host
        )
        if remaining:
            self._note(
                "signup form asks for things I can't answer: "
                + ", ".join(f.get("label", "?") for f in remaining)[:200]
            )
            return page, "sign_in"

        await self._accept_signup_terms(page, root)

        btn = next(
            (
                b for b in info.get("buttons", [])
                if is_account_create_control(b["label"], page_has_password_field=True)
            ),
            None,
        )
        if btn is None:
            self._note(
                "no Create account button; saw "
                + str([b["label"] for b in info.get("buttons", [])][:8])
            )
            return page, "sign_in"

        self._note(f"creating the account ({btn['label']!r}); login saved for {tenant_host}")
        self.credential_store.set_credentials(tenant_host, email_addr, password)
        since = datetime.now(timezone.utc)
        btn_sel = f'[data-wp-su-btn="{btn["token"]}"]'
        try:
            baseline_error = await root.evaluate(_SIGNUP_ERROR_JS)
        except PlaywrightError:
            baseline_error = None
        page = await self._press_like_a_person(context, page, root, btn_sel)

        # Workday answers a few seconds later (new page, "verify your email", or an
        # error banner), so watch for up to ~15s instead of judging right away.
        error_text: str | None = None
        retried = False
        for tick in range(30):
            gate = await detect_otp_or_captcha(page)
            if gate == "captcha":
                return page, gate
            root = await self._resolve_target_root(page, "generic")
            if gate == "otp" or await root.evaluate(_NEEDS_EMAIL_VERIFY_JS):
                return await self._verify_via_inbox(
                    context, page, tenant_host, since, job_url
                )
            error_text = await root.evaluate(_SIGNUP_ERROR_JS)
            if error_text and error_text != baseline_error:
                break
            error_text = None
            still = await root.evaluate(_DETECT_SIGNUP_FORM_JS)
            if not still.get("found"):
                self._note("account created")
                return page, None
            if tick == 12 and not retried:
                # Nothing happened: the click probably didn't land. Try once more.
                retried = True
                self._note("Create Account click didn't register; clicking again")
                page = await self._press_like_a_person(
                    context, page, root, '[data-wp-su-btn]', fallback_js=True
                )
            await page.wait_for_timeout(500)

        deleter = getattr(self.credential_store, "delete_credentials", None)
        if deleter is not None:
            deleter(tenant_host)
        if error_text:
            self._note(f"site refused the signup: {error_text[:160]}")
        else:
            self._note("site didn't accept the signup (no change after clicking Create Account)")
        return page, "sign_in"

    async def _accept_signup_terms(self, page: Page, root: Page | Frame) -> None:
        """Untick pre-ticked job-alert boxes, and accept a privacy statement
        that opens in a popup (the user approved accepting terms, not marketing)."""
        try:
            unticked = await root.evaluate(_UNTICK_MARKETING_JS)
            if unticked:
                self._note(f"unticked {unticked} job-alert / marketing box(es)")
            opened = await root.evaluate(_OPEN_TERMS_DIALOG_JS)
        except PlaywrightError:
            return
        if not opened:
            return
        for _ in range(15):  # ~3s for the popup
            await page.wait_for_timeout(200)
            try:
                accepted = await root.evaluate(_ACCEPT_TERMS_DIALOG_JS)
            except PlaywrightError:
                continue
            if accepted:
                self._note(f"accepted the privacy statement ({opened!r})")
                await page.wait_for_timeout(500)
                return
        self._note(f"opened {opened!r} but found no Accept button in it")
