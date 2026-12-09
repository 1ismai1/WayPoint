from __future__ import annotations

import asyncio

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
    re.compile(r"\bconfirm\s*(?:&|and)\s*apply\b"),
    re.compile(r"\bsoumettre\b"),
    re.compile(r"\bpostuler\b"),
    re.compile(r"\benvoyer\s+la\s+candidature\b"),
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
        "create account",
        "create an account",
        "sign up",
        "register",
        "join",
        "verify",
        "save",
        "get started",
    }
)

# A submit-type button with a label we don't know is only the final Submit when
# the words say so. Account creation, sign-in, Next, Save and Continue and the
# like are never blocked (user rule, 2026-12-08); the real Submit is still
# caught by _SUBMIT_LABEL_PATTERNS and by the Review step.
_FINALISH_LABEL_RE = re.compile(
    r"\b(apply|send|finish|finali[sz]e|confirm|complete|done|submit|agree\s+and)\b"
)

_ACCOUNT_LABELS = frozenset(
    {
        "create account", "create an account", "sign in", "log in", "login",
        "sign up", "register", "sign in with email", "continue with email",
    }
)

_GOOGLE_SIGNIN_LABEL_RE = re.compile(
    r"^(?:(?:sign|log) ?in|login|continue|sign ?up|register|create (?:an )?account)? ?(?:with|using|via) google$"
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

    # Signing in / creating an account / Google sign-in send no application:
    # never blocked, even when a progress bar mentions "Review".
    if norm_label in _ACCOUNT_LABELS or _GOOGLE_SIGNIN_LABEL_RE.match(norm_label):
        return False

    if any(pattern.search(norm_label) for pattern in _SUBMIT_LABEL_PATTERNS):
        return True

    if norm_auto_id == "bottom-navigation-next-button":
        if is_review_step:
            return True
        # Unknown step: only a final-sounding submit-type control is blocked.
        return (
            norm_type == "submit"
            and norm_label not in _NON_FINAL_WIZARD_LABELS
            and bool(_FINALISH_LABEL_RE.search(norm_label))
        )


    if norm_type == "submit":
        if is_review_step:
            return True
        return norm_label not in _NON_FINAL_WIZARD_LABELS and bool(
            _FINALISH_LABEL_RE.search(norm_label)
        )

    return False


# Buttons that OPEN an application (on a job-description page), as opposed to
# sending one. "Apply now" is in both camps, so it is only treated as an entry
# control when the page has no form fields and isn't a review step.
_ENTRY_APPLY_LABEL_RE = re.compile(
    r"^(?:apply|apply now|apply online|apply here|apply today|apply for (?:this|the) "
    r"(?:job|position|role|opportunity)|apply to (?:this|the) (?:job|position|role)|"
    r"apply for job|start (?:your |my )?application|begin (?:your )?application|"
    r"apply with (?:your )?(?:resume|cv)|i'?m interested|apply manually)$"
)

# Wizard buttons that move forward without sending anything.
FORWARD_WIZARD_LABELS = frozenset(
    {
        "next",
        "next step",
        "continue",
        "save and continue",
        "save & continue",
        "save and next",
        "save & next",
        "proceed",
        "continue to next step",
    }
)


# Icon-font ligatures (Material Icons render the word as a glyph, but it is
# still in the button's text, e.g. "list_alt Apply now").
_ICON_WORDS = frozenset(
    {"description", "assignment", "list_alt", "edit_note", "launch", "open_in_new",
     "arrow_forward", "arrow_right", "chevron_right", "work", "work_outline", "how_to_reg",
     "article", "note_add", "post_add", "add", "east"}
)


def _strip_icon_tokens(label: str) -> str:
    words = label.split()
    for _ in range(2):
        if len(words) > 1 and ("_" in words[0] or words[0] in _ICON_WORDS):
            words = words[1:]
    return " ".join(words)


def is_entry_apply_control(
    label: str,
    page_has_form_fields: bool,
    step_name: str | None = None,
) -> bool:
    """True for an Apply/Start-application button that only opens the form.

    Safe to click only on a page with no application fields (a job description)
    and never on a review/summary step, where the same words could submit.
    """
    if page_has_form_fields:
        return False
    norm_step = " ".join((step_name or "").strip().lower().split())
    if any(token in norm_step for token in _REVIEW_STEP_TOKENS):
        return False
    norm_label = " ".join((label or "").strip().lower().replace("\u2019", "'").split())
    norm_label = _strip_icon_tokens(norm_label.rstrip(" >\u203a\u2192"))
    return bool(_ENTRY_APPLY_LABEL_RE.match(norm_label))


# Creating a job-site ACCOUNT (user-approved) is not submitting an application.
_ACCOUNT_CREATE_LABEL_RE = re.compile(
    r"^(?:create (?:an |my |your |new )?account|create profile|register|"
    r"register now|sign up|sign up now|create login|join now)$"
)
_VERIFY_LABEL_RE = re.compile(
    r"^(?:verify|verify (?:email|code|account)|confirm (?:email|code)|"
    r"activate(?: account)?|continue|next|submit code)$"
)


def _norm_label(label: str) -> str:
    out = " ".join((label or "").strip().lower().replace("\u2019", "'").split())
    return out.rstrip(" >\u203a\u2192")


def is_account_create_control(label: str, page_has_password_field: bool) -> bool:
    """True for "Create account" / "Register" on a signup form (has a password box)."""
    return page_has_password_field and bool(_ACCOUNT_CREATE_LABEL_RE.match(_norm_label(label)))


def is_verification_control(label: str, page_has_code_field: bool) -> bool:
    """True for "Verify" / "Continue" on an email-code page (has a code box)."""
    return page_has_code_field and bool(_VERIFY_LABEL_RE.match(_norm_label(label)))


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
  // A widget the human (or the site) already solved leaves its token in a
  // hidden response field: Turnstile's green "Success!", reCAPTCHA's tick.
  const tokenFields = Array.from(document.querySelectorAll(
    'input[name="cf-turnstile-response"], textarea[name="g-recaptcha-response"], ' +
    'textarea[name="h-captcha-response"], input[name="h-captcha-response"]'
  ));
  const captchaSolved = tokenFields.length > 0 &&
    tokenFields.every((el) => (el.value || '').trim().length > 0);

  const explicitCaptchaSelectors = captchaSolved ? [] : [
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
  const genericCaptchaSelectors = captchaSolved ? [] : [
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
  // Some ATSs (Eightfold) put autocomplete="one-time-code" on ordinary fields
  // (phone, school...) just to stop browser autofill. It only means a code box
  // when the field isn't named like a normal field and the page is small
  // (a code screen has 1-3 inputs, an application form has many).
  const regularFieldRe = /(phone|mobile|name|email|mail|address|city|state|zip|postal|country|school|university|degree|major|question|contact|location|linkedin|website|salary)/i;
  const visibleTextInputs = Array.from(document.querySelectorAll('input')).filter((el) => {
    const t = (el.getAttribute('type') || 'text').toLowerCase();
    return isVisible(el) && ['text', 'tel', 'number', 'email', 'password'].includes(t);
  });
  for (const input of document.querySelectorAll('input')) {
    if (!isVisible(input)) continue;
    const ac = (input.getAttribute('autocomplete') || '').toLowerCase();
    const hint = [input.name || '', input.id || '', input.placeholder || '', input.getAttribute('aria-label') || ''].join(' ');
    if (ac === 'one-time-code' && !regularFieldRe.test(hint) && visibleTextInputs.length <= 3) {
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
                # A cross-site widget frame (Workday's Apply-with-LinkedIn) may never
                # give an execution context: don't let it hang the whole fill.
                frame_res = await asyncio.wait_for(frame.evaluate(_DETECT_AUTH_GATE_JS), 3)
            except (PlaywrightError, asyncio.TimeoutError):
                continue
            if frame_res in ("otp", "captcha"):
                return frame_res
    except PlaywrightError:
        return None
    return None
