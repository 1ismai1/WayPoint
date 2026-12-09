"""Sign in with Google (user asked for it, 2026-12-08).

When a site offers "Continue with Google" and there is no saved login for it,
click it and walk Google's pages in the WayPoint Chrome profile:
  - account chooser  -> click the profile's email (else the first account)
  - "Sign in to <site>" -> Continue
Anything that needs a secret or a human (password, 2-Step, "verify it's you",
CAPTCHA, extra-permission "Allow" screens) pauses for the human instead.
The password is never typed.
"""

from __future__ import annotations

import re
from typing import Any
from urllib.parse import urlparse

from playwright.async_api import Error as PlaywrightError
from playwright.async_api import Page

from app.services.profile_store import CandidateProfile

_FIND_GOOGLE_SIGNIN_JS = """
() => {
  const isVisible = (el) => {
    const style = window.getComputedStyle(el);
    if (style.display === 'none' || style.visibility === 'hidden') return false;
    const rect = el.getBoundingClientRect();
    return rect.width > 0 && rect.height > 0;
  };
  document.querySelectorAll('[data-wp-google-signin]').forEach((n) => n.removeAttribute('data-wp-google-signin'));
  const re = /^((sign|log) ?in|login|continue|sign ?up|register|create (an )?account)? ?(with|using|via) google$|^google$/;
  for (const el of document.querySelectorAll('a, button, [role="button"], input[type="button"], input[type="submit"]')) {
    if (!isVisible(el)) continue;
    const label = (el.innerText || el.value || el.getAttribute('aria-label') || el.title || '').replace(/\\s+/g, ' ').trim().toLowerCase();
    if (label.length <= 40 && re.test(label)) {
      el.setAttribute('data-wp-google-signin', '1');
      return label;
    }
  }
  return null;
}
"""

# What the current accounts.google.com page is asking for.
_GOOGLE_STEP_JS = """
(email) => {
  const isVisible = (el) => {
    const style = window.getComputedStyle(el);
    if (style.display === 'none' || style.visibility === 'hidden') return false;
    const rect = el.getBoundingClientRect();
    return rect.width > 0 && rect.height > 0;
  };
  document.querySelectorAll('[data-wp-google-pick]').forEach((n) => n.removeAttribute('data-wp-google-pick'));
  const body = ((document.body && document.body.innerText) || '').toLowerCase();
  if (document.querySelector('input[type="password"]') && isVisible(document.querySelector('input[type="password"]')))
    return {step: 'human', why: 'Google asks for the password'};
  if (/verify it.s you|2-step|two-step|confirm your recovery|captcha|not a robot|unusual activity|couldn.t sign you in/.test(body))
    return {step: 'human', why: 'Google wants a verification'};
  // Account chooser rows: data-identifier / data-email, else rows showing an email.
  const rows = Array.from(document.querySelectorAll('[data-identifier], [data-email]')).filter(isVisible);
  if (rows.length) {
    const want = (email || '').toLowerCase();
    let row = rows.find((r) => ((r.getAttribute('data-identifier') || r.getAttribute('data-email') || '').toLowerCase() === want));
    if (!row) row = rows[0];
    row.setAttribute('data-wp-google-pick', '1');
    return {step: 'chooser', who: row.getAttribute('data-identifier') || row.getAttribute('data-email') || ''};
  }
  // Consent: only a plain "Continue" (basic sign-in). "Allow" asks for more access.
  const btn = Array.from(document.querySelectorAll('button, [role="button"]')).filter(isVisible)
    .find((b) => /^continue$/i.test((b.innerText || '').trim()));
  if (btn && /(sign in to|signing in to|continue to|choose an account)/.test(body)) {
    btn.setAttribute('data-wp-google-pick', '1');
    return {step: 'continue'};
  }
  if (/wants to access|allow .* to|grant access|see, edit, create|permission/.test(body))
    return {step: 'human', why: 'Google asks for extra permissions'};
  return {step: 'unknown'};
}
"""


def _is_google(url: str) -> bool:
    return (urlparse(url or "").hostname or "").lower() == "accounts.google.com"


class GoogleSigninMixin:
    """Signing in through "Continue with Google"."""

    async def _google_signin(
        self,
        context: Any,
        page: Page,
        root: Any,
        profile: CandidateProfile,
    ) -> tuple[Page, str | None]:
        """Click the site's Google button and finish Google's pages. Returns
        (page to keep working in, "sign_in" when a human is needed else None)."""
        before = list(context.pages)
        try:
            await root.locator('[data-wp-google-signin="1"]').first.click(timeout=5000)
        except PlaywrightError:
            return page, None
        self._note("clicked 'Continue with Google' (your Chrome profile's Google login)")

        email = (profile.email or "").strip()
        seen_google = False
        for _ in range(60):  # ~30s
            await page.wait_for_timeout(500)
            g = next(
                (pg for pg in context.pages if not pg.is_closed() and _is_google(pg.url)),
                None,
            )
            if g is None:
                if seen_google:
                    break  # popup closed / redirected back: signed in
                continue
            seen_google = True
            try:
                info = await g.evaluate(_GOOGLE_STEP_JS, email)
            except PlaywrightError:
                continue  # navigating
            step = (info or {}).get("step")
            if step == "human":
                self._note(f"Google: {info.get('why')}; sign in yourself, then Resume")
                return (g if not g.is_closed() else page), "sign_in"
            if step in ("chooser", "continue"):
                if step == "chooser":
                    self._note(f"Google account chooser: picking {info.get('who') or 'first account'}")
                else:
                    self._note("Google: Continue")
                try:
                    await g.locator('[data-wp-google-pick="1"]').first.click(timeout=4000)
                except PlaywrightError:
                    pass
                continue
        # Back on the employer's site (or the same page, re-rendered).
        fresh = [pg for pg in context.pages if pg not in before and not pg.is_closed() and not _is_google(pg.url)]
        target = fresh[-1] if fresh else page
        if target.is_closed():
            target = next((pg for pg in context.pages if not pg.is_closed() and not _is_google(pg.url)), page)
        if any(_is_google(pg.url) for pg in context.pages if not pg.is_closed()):
            self._note("Google sign-in didn't finish in 30s; sign in yourself, then Resume")
            return target, "sign_in"
        return target, None
