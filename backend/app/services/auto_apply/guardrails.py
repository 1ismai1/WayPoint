from __future__ import annotations

import re
from typing import Literal

from playwright.async_api import Error as PlaywrightError
from playwright.async_api import Page

_SUBMIT_LABEL_PATTERNS = (
    re.compile(r"\bsubmit\b"),
    re.compile(r"\bapply\s+now\b"),
    re.compile(r"\bsend\s+application\b"),
    re.compile(r"\bconfirm\s+submission\b"),
    re.compile(r"\bsubmit\s+application\b"),
    re.compile(r"\bcomplete\s+application\b"),
    re.compile(r"\bfinish\s+and\s+submit\b"),
    re.compile(r"\bfinalize\s+application\b"),
)

_NON_FINAL_WIZARD_LABELS = frozenset(
    {
        "next",
        "next step",
        "continue",
        "save and continue",
        "save & continue",
        "save and next",
        "proceed",
        "back",
        "previous",
        "prev",
        "sign in",
        "log in",
        "login",
    }
)

_REVIEW_STEP_TOKENS = ("review", "summary", "confirm submission")


def is_submit_control(
    label: str,
    automation_id: str | None = None,
    step_name: str | None = None,
    control_type: str | None = None,
) -> bool:
    """Return True if a button/link must be hard-blocked as a final Submit control."""
    norm_label = " ".join((label or "").strip().lower().split())
    norm_auto_id = (automation_id or "").strip().lower()
    norm_step = " ".join((step_name or "").strip().lower().split())
    norm_type = (control_type or "").strip().lower()

    is_review_step = any(token in norm_step for token in _REVIEW_STEP_TOKENS)

    if any(pattern.search(norm_label) for pattern in _SUBMIT_LABEL_PATTERNS):
        return True

    if norm_auto_id == "bottom-navigation-next-button":
        if is_review_step:
            return True
        # Unknown step: a submit-type control is only safe with a known wizard label.
        return norm_type == "submit" and norm_label not in _NON_FINAL_WIZARD_LABELS

    if norm_type == "submit":
        if is_review_step:
            return True
        return norm_label not in _NON_FINAL_WIZARD_LABELS

    return False


_DETECT_AUTH_GATE_JS = """
() => {
  const isVisible = (el) => {
    if (!el) return false;
    const style = window.getComputedStyle(el);
    if (style.display === 'none' || style.visibility === 'hidden' || style.opacity === '0') {
      return false;
    }
    const rect = el.getBoundingClientRect();
    return rect.width > 0 && rect.height > 0;
  };

  // 1. CAPTCHA widgets, iframes, and challenge prompts
  const isNotHidden = (el) => {
    if (!el) return false;
    for (let cur = el; cur && cur.nodeType === 1; cur = cur.parentElement) {
      const style = window.getComputedStyle(cur);
      if (style.display === 'none' || style.visibility === 'hidden' || style.opacity === '0') {
        return false;
      }
    }
    return true;
  };
  const explicitCaptchaSelectors = [
    'iframe[src*="recaptcha"]',
    'iframe[src*="hcaptcha"]',
    'iframe[src*="challenges.cloudflare.com"]',
    '.g-recaptcha',
    '.h-captcha',
    '.cf-turnstile',
    'input[name="cf-turnstile-response"]',
  ];
  for (const sel of explicitCaptchaSelectors) {
    for (const el of document.querySelectorAll(sel)) {
      if (isNotHidden(el)) {
        return 'captcha';
      }
    }
  }
  const genericCaptchaSelectors = [
    '[id*="captcha" i]',
    '[class*="captcha" i]',
    '[aria-label*="captcha" i]',
  ];
  for (const sel of genericCaptchaSelectors) {
    for (const el of document.querySelectorAll(sel)) {
      if (isVisible(el)) {
        return 'captcha';
      }
    }
  }

  const bodyText = (document.body ? document.body.innerText : '').toLowerCase();
  if (
    bodyText.includes('verify you are human') ||
    bodyText.includes("i'm not a robot") ||
    bodyText.includes('complete the captcha')
  ) {
    return 'captcha';
  }

  // 2. Email OTP / MFA / 2FA inputs and prompts
  const otpInputRegex = /(^|[^a-z])(otp|mfa|2fa|passcode|two[-_\\s]?factor|verification[-_\\s]?code|security[-_\\s]?code|one[-_\\s]?time)([^a-z]|$)/i;
  for (const input of document.querySelectorAll('input')) {
    if (!isVisible(input)) continue;
    const ac = (input.getAttribute('autocomplete') || '').toLowerCase();
    if (ac === 'one-time-code') {
      return 'otp';
    }
    const attrs = [
      input.name || '',
      input.id || '',
      input.placeholder || '',
      input.getAttribute('aria-label') || '',
    ].join(' ');
    if (otpInputRegex.test(attrs)) {
      return 'otp';
    }
  }

  const otpPhrases = [
    'verification code',
    'one-time verification',
    'one-time code',
    '6-digit code',
    'enter the code sent',
    'check your email for a code',
    'two-factor authentication',
    'multi-factor authentication',
    'enter otp',
    'enter passcode',
  ];
  if (otpPhrases.some((phrase) => bodyText.includes(phrase))) {
    return 'otp';
  }

  return null;
}
"""


async def detect_otp_or_captcha(page: Page) -> Literal["otp", "captcha"] | None:
    """Detect visible CAPTCHA widgets or Email OTP/MFA gates without bypassing them."""
    try:
        result = await page.evaluate(_DETECT_AUTH_GATE_JS)
        if result in ("otp", "captcha"):
            return result
        for frame in page.frames:
            if frame == page.main_frame:
                continue
            try:
                frame_res = await frame.evaluate(_DETECT_AUTH_GATE_JS)
            except PlaywrightError:
                continue
            if frame_res in ("otp", "captcha"):
                return frame_res
    except PlaywrightError:
        return None
    return None
