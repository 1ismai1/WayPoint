from __future__ import annotations

import asyncio
import logging
import re
import secrets
import string
import time
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

from playwright.async_api import Error as PlaywrightError
from playwright.async_api import Frame, Page, async_playwright
from pydantic import BaseModel, Field

from app.db.models import LearnedAnswer
from app.services.ats_detector import ATSType
from app.services.auto_apply.page_picker import page_target_id, pick_work_page
from app.services.auto_apply.guardrails import (
    FORWARD_WIZARD_LABELS,
    detect_otp_or_captcha,
    is_account_create_control,
    is_entry_apply_control,
    is_submit_control,
    is_verification_control,
)
from app.services.credential_store import CATCH_ALL_SCOPES, CredentialStore
from app.services.inbox_verifier import InboxVerifier
from app.services.auto_apply.choice_answers import answer_choice, match_option
from app.services.memory_store import MemoryStore
from app.services.profile_store import CandidateProfile


logger = logging.getLogger(__name__)

_NON_RESUME_FILE_TOKENS = (
    "cover letter",
    "cover_letter",
    "coverletter",
    "transcript",
    "portfolio",
    "writing sample",
    "reference",
    "photo",
    "headshot",
    "diploma",
    "certificate",
    "other document",
)


def _is_non_resume_file_slot(meta: str) -> bool:
    """Return True if a file upload input is for a non-resume document (e.g. cover letter)."""
    low = (meta or "").lower()
    if any(tok in low for tok in _NON_RESUME_FILE_TOKENS):
        return not ("resume" in low or "cv" in low)
    return False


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


_INSPECT_CONTROLS_JS = """
() => {
  const isVisible = (el) => {
    if (!el) return false;
    const style = window.getComputedStyle(el);
    if (style.display === 'none' || style.visibility === 'hidden') return false;
    if (el.offsetParent === null && style.position !== 'fixed') return false;
    const rect = el.getBoundingClientRect();
    return rect.width > 0 && rect.height > 0;
  };

  const getLabelText = (el) => {
    if (el.id) {
      const explicit = document.querySelector(`label[for="${CSS.escape(el.id)}"]`);
      if (explicit && explicit.textContent) return explicit.textContent.trim();
    }
    const parentLabel = el.closest('label');
    if (parentLabel) {
      const clone = parentLabel.cloneNode(true);
      clone.querySelectorAll('input, select, textarea').forEach((n) => n.remove());
      const txt = (clone.textContent || '').trim();
      if (txt) return txt;
    }
    const ariaLabel = el.getAttribute('aria-label');
    if (ariaLabel) return ariaLabel.trim();
    const labelledBy = el.getAttribute('aria-labelledby');
    if (labelledBy) {
      const parts = labelledBy.split(/\\s+/)
        .map((id) => document.getElementById(id)?.textContent?.trim() || '')
        .filter(Boolean);
      if (parts.length) return parts.join(' ');
    }
    if (el.getAttribute('placeholder')) return el.getAttribute('placeholder').trim();
    return (el.getAttribute('data-automation-id') || el.name || el.id || '').trim();
  };

  // Custom dropdowns keep the chosen option in a div, not in the input.
  const shownChoice = (el) => {
    const ctl = el.closest('[class*="__control"], [class*="-control"], .v-field, .v-select, .select2-container');
    if (!ctl) return '';
    const sv = ctl.querySelector('[class*="single-value"], [class*="singleValue"], .v-select__selection, .select2-selection__rendered');
    let shown = ((sv ? sv.textContent : ctl.innerText) || '').replace(/\\s+/g, ' ').trim();
    if (!shown || /^(select|choose|please select)\\b[\\s.…]*$/i.test(shown) || shown === (el.getAttribute('placeholder') || '').trim()) return '';
    return shown;
  };
  // Nearest section heading above a field ("Education", "Employment").
  const sectionOf = (el) => {
    for (let n = el, i = 0; n && n !== document.body && i < 12; n = n.parentElement, i++) {
      for (let s = n.previousElementSibling, j = 0; s && j < 20; s = s.previousElementSibling, j++) {
        if (/^(H[1-4]|LEGEND)$/.test(s.tagName)) return s.textContent.replace(/\\s+/g, ' ').trim().slice(0, 60);
        const h = s.querySelector && s.querySelector('h1, h2, h3, h4, legend');
        if (h && s.querySelectorAll('input, select, textarea').length === 0) return h.textContent.replace(/\\s+/g, ' ').trim().slice(0, 60);
      }
    }
    return '';
  };
  // Job-alert / saved-search / site-search widgets that sit on a job posting
  // (SuccessFactors "Create Alert", Radancy search bar) are not the application.
  const sideWidgetRe = /(save-?search|job-?alerts?|jobalert|search-?form|searchwell|keywordsearch|newsletter|subscribe-frequency)/i;
  const inSideWidget = (el) => {
    const lab = ((el.labels && el.labels[0] && el.labels[0].textContent) || el.getAttribute('aria-label') || '').toLowerCase();
    if (/(receive (an |job )?alerts?|how often|alert frequency|job alerts?\\b)/.test(lab)) return true;
    const form = el.closest('form');
    if (form) {
      const act = (form.getAttribute('action') || '').split('?')[0].split('/').filter(Boolean).pop() || '';
      if (form.getAttribute('role') === 'search' || act === 'search') return true;
    }
    for (let n = el.parentElement, i = 0; n && n !== document.body && i < 10; n = n.parentElement, i++) {
      const hint = (n.id || '') + ' ' + (typeof n.className === 'string' ? n.className : '');
      if (sideWidgetRe.test(hint)) return true;
    }
    return false;
  };
  const results = [];
  const controls = document.querySelectorAll('input, select, textarea');
  let idx = 0;
  for (const el of controls) {
    if (el.disabled) continue;
    const tag = el.tagName.toLowerCase();
    let inputType = tag === 'input'
      ? (el.getAttribute('type') || 'text').toLowerCase()
      : tag;
    // readonly means nothing for radios/checkboxes (Eightfold marks them readonly).
    if (el.readOnly && !['radio', 'checkbox'].includes(inputType)) continue;
    // Custom dropdowns (Vuetify, react-select...): a text box that opens a list.
    // Typing into them doesn't pick an option, so Tier 2 clicks them instead.
    if (tag === 'input' && ['text', 'search', ''].includes(inputType) && (
      el.getAttribute('role') === 'combobox' ||
      el.getAttribute('aria-haspopup') === 'listbox' ||
      el.getAttribute('aria-autocomplete') === 'list'
    )) inputType = 'dropdown';
    // ATS upload widgets hide the real <input type="file"> behind a styled button.
    if (inputType !== 'file' && !isVisible(el)) continue;
    if (['hidden', 'submit', 'button', 'reset', 'image'].includes(inputType)) {
      continue;
    }
    if (inSideWidget(el)) continue;

    const token = `wp-f-${idx++}`;
    el.setAttribute('data-wp-field-id', token);

    const rawLabel = getLabelText(el);
    const cleanLabel = rawLabel.replace(/\\s*\\*\\s*$/, '').trim();
    const required = Boolean(
      el.required ||
      el.getAttribute('aria-required') === 'true' ||
      rawLabel.includes('*')
    );

    const item = {
      token,
      tag,
      field_type: inputType,
      label: cleanLabel,
      name: el.getAttribute('name') || '',
      id: el.getAttribute('id') || '',
      automation_id: el.getAttribute('data-automation-id') || '',
      placeholder: el.getAttribute('placeholder') || '',
      required,
      value: '',
      selected_text: '',
      checked: false,
      has_file: false,
      options: [],
    };

    if (tag === 'select') {
      item.value = el.value || '';
      const selOpt = el.selectedOptions && el.selectedOptions[0];
      item.selected_text = selOpt ? (selOpt.textContent || '').trim() : '';
      item.options = Array.from(el.options).map((o) => ({
        value: o.value,
        text: (o.textContent || '').trim(),
      }));
    } else if (inputType === 'file') {
      item.has_file = Boolean(el.files && el.files.length > 0);
    } else if (inputType === 'checkbox' || inputType === 'radio') {
      item.checked = Boolean(el.checked);
      item.value = el.value || '';
      if (inputType === 'radio') {
        // The question a Yes/No radio answers: legend / radiogroup label, or the
        // first line of the smallest container holding the whole group.
        const sameGroup = (n) => el.name
          ? n.querySelectorAll(`input[type="radio"][name="${CSS.escape(el.name)}"]`).length
          : n.querySelectorAll('input[type="radio"]').length;
        let question = '';
        // Eightfold: aria-label="Yes, Are you willing to relocate?" (most specific).
        const al0 = el.getAttribute('aria-label') || '';
        if (item.label && al0.startsWith(item.label + ', ')) question = al0.slice(item.label.length + 2);
        // A legend only names this question when its fieldset holds just this
        // group (Eightfold wraps a whole section in one fieldset).
        const fs = !question && el.closest('fieldset');
        const legend = fs && fs.querySelector('legend');
        if (legend && el.name) {
          const names = new Set(Array.from(fs.querySelectorAll('input[type="radio"]')).map((r) => r.name));
          if (names.size === 1) question = legend.textContent.trim();
        }
        const rg = !question && el.closest('[role="radiogroup"]');
        if (rg) {
          const by = rg.getAttribute('aria-labelledby');
          question = (rg.getAttribute('aria-label') ||
            (by ? by.split(/\\s+/).map((id) => document.getElementById(id)?.textContent?.trim() || '').join(' ') : '')).trim();
        }
        if (!question) {
          for (let n = el.parentElement, i = 0; n && n !== document.body && i < 8; n = n.parentElement, i++) {
            if (sameGroup(n) >= 2) {
              // First line of the container once the options ("Yes", "No") are gone.
              const clone = n.cloneNode(true);
              clone.querySelectorAll('input[type="radio"]').forEach((r) => {
                const lab = (r.id && clone.querySelector(`label[for="${CSS.escape(r.id)}"]`)) || r.closest('label');
                (lab || r).remove();
              });
              const line = (clone.textContent || '').split("\\n").map((t) => t.replace(/\\s+/g, ' ').trim())
                .find((t) => t);
              if (line) { question = line; break; }
            }
          }
        }
        if (!question) {
          // Eightfold: aria-label="Yes, Are you willing to relocate?"
          const al = el.getAttribute('aria-label') || '';
          const opt = item.label || '';
          if (opt && al.startsWith(opt + ', ')) question = al.slice(opt.length + 2);
        }
        const rgReq = el.closest('[role="radiogroup"]');
        if (/\\*\\s*$/.test(question) || (rgReq && rgReq.getAttribute('aria-required') === 'true')) {
          item.required = true;
        }
        if (question && question !== item.label) item.question = question.replace(/\\s*\\*\\s*$/, '').trim();
        const groupRoot = el.name ? document : (el.closest('fieldset, [role="radiogroup"]') || el.parentElement);
        item.group_checked = Array.from(groupRoot.querySelectorAll(
          el.name ? `input[type="radio"][name="${CSS.escape(el.name)}"]` : 'input[type="radio"]'
        )).some((r) => r.checked);
      }
    } else {
      item.value = el.value || '';
      if (inputType === 'dropdown' && !item.value.trim()) item.value = shownChoice(el);
    }
    item.section = sectionOf(el);

    results.push(item);
  }
  return results;
}
"""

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


def _norm(value: str) -> str:
    return re.sub(r"\s+", " ", (value or "").strip().lower())


def _resolve_last_name(profile: CandidateProfile) -> str:
    if profile.last_name.strip():
        return profile.last_name.strip()
    parts = profile.full_name.strip().split()
    return parts[-1] if len(parts) > 1 else ""


def _split_identifier(value: str) -> str:
    """Turn addressSection_city / first-name / legalName.lastName into spaced words."""
    spaced = re.sub(r"([a-z0-9])([A-Z])", r"\1 \2", value or "")
    return _norm(re.sub(r"[_\-.:\[\]]+", " ", spaced))


_US_MENTION_RE = re.compile(
    r"united states|\busa\b|\bu\.s\.?(?:a\.?)?(?=\W|$)|\bus\s+(?:citizen|work|employ|based|person)"
    r"|\b(?:in|within|the)\s+(?:the\s+)?us\b|\(us\)"
)


def _mentions_us(meta: str) -> bool:
    """True when a question is about the United States (not the pronoun "us")."""
    return bool(_US_MENTION_RE.search(meta))


_NOT_JOB = object()
_MONTH_NAMES = [
    "January", "February", "March", "April", "May", "June", "July",
    "August", "September", "October", "November", "December",
]


def _is_employment_field(field: dict[str, Any], meta: str) -> bool:
    section = _norm(field.get("section", ""))
    return bool(
        re.search(r"employ|experience|work history|current job|professional", section)
        or re.search(r"\b(employer|company name|job title|current (role|job|employer))\b", meta)
    )


def _is_current_job_end(field: dict[str, Any], profile: CandidateProfile) -> bool:
    """An Employment "End date" while you still work there: leave it empty."""
    if not (profile.currently_employed and profile.current_employer):
        return False
    meta = _norm(" ".join(str(field.get(k, "")) for k in ("label", "name", "id")))
    return bool(re.search(r"\bend\b", meta)) and _is_employment_field(field, meta)


def _employment_value(field: dict[str, Any], meta: str, profile: CandidateProfile) -> Any:
    """Answer from the current job, or _NOT_JOB when the field isn't about employment."""
    if not profile.current_employer or not _is_employment_field(field, meta):
        return _NOT_JOB
    if field.get("field_type") == "checkbox" and re.search(r"current|present|still work", meta):
        return "Yes" if profile.currently_employed else None
    if re.search(r"describ|responsibilit|duties|summary|what did you do|accomplish", meta):
        return profile.current_job_description or None
    if re.search(r"company|employer|organi[sz]ation", meta):
        return profile.current_employer
    if re.search(r"\btitle\b|\brole\b|position", meta):
        return profile.current_job_title or None
    m = re.match(r"(\d{4})-(\d{1,2})", profile.current_job_start or "")
    if m and re.search(r"\b(start|from)\b", meta):
        year, month = m.group(1), int(m.group(2))
        if "month" in meta:
            return _MONTH_NAMES[month - 1]
        if "year" in meta:
            return year
        return f"{month:02d}/{year}"
    if re.search(r"\b(end|to)\b", meta) and profile.currently_employed:
        return None
    return _NOT_JOB


def _resolve_profile_value(field: dict[str, Any], profile: CandidateProfile) -> str | None:
    label = _norm(field.get("label", ""))
    raw_attrs = [field.get("name", ""), field.get("id", ""), field.get("automation_id", "")]
    meta = " ".join(
        [label]
        + [_norm(v) for v in raw_attrs]
        + [_split_identifier(v) for v in raw_attrs]
        + [_norm(field.get("placeholder", ""))]
    )

    # School/company "name" questions are not your name (ids like ...SchoolName
    # used to match "lname").
    if any(tok in meta for tok in ("school", "university", "college", "institution")):
        return profile.university or None
    job = _employment_value(field, meta, profile)
    if job is not _NOT_JOB:
        return job
    if re.search(r"\b(first[ _]?name|fname|given[ _-]?name)\b", meta):
        return profile.first_name or None
    if re.search(r"\b(last[ _]?name|lname|surname|family[ _-]?name)\b", meta):
        return _resolve_last_name(profile) or None
    if "full name" in meta or (
        re.search(r"\bname\b", meta)
        and not any(
            ex in meta
            for ex in ("first", "last", "company", "school", "university", "user", "file")
        )
    ):
        return profile.full_name or None
    if "email" in meta or "e-mail" in meta:
        return profile.email or None
    if any(tok in meta for tok in ("phone", "telephone", "mobile")):
        return profile.phone or None
    if "linkedin" in meta:
        return profile.linkedin_url or None
    if "github" in meta:
        return profile.github_url or profile.portfolio_url or None
    if any(tok in meta for tok in ("portfolio", "website", "personal site")):
        return profile.portfolio_url or None
    if any(tok in meta for tok in ("authorized", "work auth", "eligible to work", "legally")):
        if "canada" in meta:
            return "Yes" if profile.work_authorization_canada else "No"
        if _mentions_us(meta):
            return "Yes" if profile.work_authorization_us else "No"
        country = getattr(profile, "job_country", None)
        if country == "US":
            return "Yes" if profile.work_authorization_us else "No"
        if country == "Canada":
            return "Yes" if profile.work_authorization_canada else "No"
        if profile.work_authorization_canada == profile.work_authorization_us:
            return "Yes" if profile.work_authorization_canada else "No"
        return None

    if "sponsorship" in meta or "sponsor" in meta:
        if "canada" in meta:
            return "Yes" if profile.requires_sponsorship_canada else "No"
        if _mentions_us(meta):
            return "Yes" if profile.requires_sponsorship_us else "No"
        country = getattr(profile, "job_country", None)
        if country == "US":
            return "Yes" if profile.requires_sponsorship_us else "No"
        if country == "Canada":
            return "Yes" if profile.requires_sponsorship_canada else "No"
        return "Yes" if profile.requires_sponsorship else "No"

    if any(tok in meta for tok in ("co-op", "coop", "internship program")):
        return "Yes" if profile.enrolled_in_coop else "No"

    if "gender" in meta:
        return profile.gender or None
    if "ethnicity" in meta or re.search(r"\brace\b", meta):
        return profile.ethnicity or None
    if "veteran" in meta:
        return profile.veteran_status or None
    if "disability" in meta:
        return profile.disability_status or None

    # Specific address parts first: Workday ids look like addressSection_city.
    if re.search(r"\bcity\b", meta):
        return profile.city or None
    if re.search(r"\b(province|state|region)\b", meta) and "united states" not in meta:
        return profile.province_state or None
    if re.search(r"\b(postal|zip)\b", meta):
        return profile.postal_code or None
    if re.search(r"\bcountry\b", meta):
        return profile.country or None
    if re.search(r"\b(street|address)\b", meta):
        return profile.address or None
    if re.search(r"\blocation\b", meta):
        return profile.location or None
    if any(tok in meta for tok in ("university", "school", "college")):
        return profile.university or None
    if re.search(r"\bdegree\b", meta):
        return profile.degree or None
    if any(tok in meta for tok in ("major", "field of study", "discipline")):
        return profile.major or None
    if "graduation" in meta or "grad date" in meta:
        return profile.graduation_date or None
    if re.search(r"\bgpa\b", meta):
        return profile.gpa or None

    return None


def _match_select_option(options: list[dict[str, str]], target: str) -> str | None:
    target_norm = _norm(target)
    if not target_norm:
        return None
    for opt in options:
        if _norm(opt.get("value", "")) == target_norm or _norm(opt.get("text", "")) == target_norm:
            return opt["value"]
    for opt in options:
        opt_text = _norm(opt.get("text", ""))
        opt_val = _norm(opt.get("value", ""))
        if target_norm in opt_text or (opt_val and target_norm in opt_val):
            return opt["value"]
    return None



# Snapshot of a generic (non-Workday) page: how many real application fields it
# has, whether it looks like a review step, and the clickable controls that
# could open the form (Apply...) or move the wizard forward (Next/Continue).
_PAGE_STATE_JS = """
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
  // Visible words only: drop icon glyphs / icon-font ligatures ("list_alt").
  const cleanLabel = (el) => {
    const clone = el.cloneNode(true);
    clone.querySelectorAll('svg, i, img, [aria-hidden="true"], .material-icons, .material-icons-outlined, .material-symbols-outlined, [class*="icon" i]')
      .forEach((n) => n.remove());
    return norm(clone.textContent || '') ||
      norm(el.innerText || el.value || el.getAttribute('aria-label') || el.getAttribute('title') || '');
  };
  const chrome = 'header, nav, footer, [role="search"], [role="navigation"], [role="banner"], [role="contentinfo"]';
  const cookieRe = /(cookie|consent|onetrust|gdpr|truste|privacy-banner)/i;
  const inCookieBanner = (el, includeSelf) => {
    for (let n = includeSelf ? el : el.parentElement; n && n !== document.body; n = n.parentElement) {
      const hint = [n.id || '', typeof n.className === 'string' ? n.className : '', n.getAttribute('aria-label') || ''].join(' ');
      if (cookieRe.test(hint)) return true;
    }
    return false;
  };

  // Job-alert / saved-search / site-search widgets that sit on a job posting
  // (SuccessFactors "Create Alert", Radancy search bar) are not the application.
  const sideWidgetRe = /(save-?search|job-?alerts?|jobalert|search-?form|searchwell|keywordsearch|newsletter|subscribe-frequency)/i;
  const inSideWidget = (el) => {
    const lab = ((el.labels && el.labels[0] && el.labels[0].textContent) || el.getAttribute('aria-label') || '').toLowerCase();
    if (/(receive (an |job )?alerts?|how often|alert frequency|job alerts?\\b)/.test(lab)) return true;
    const form = el.closest('form');
    if (form) {
      const act = (form.getAttribute('action') || '').split('?')[0].split('/').filter(Boolean).pop() || '';
      if (form.getAttribute('role') === 'search' || act === 'search') return true;
    }
    for (let n = el.parentElement, i = 0; n && n !== document.body && i < 10; n = n.parentElement, i++) {
      const hint = (n.id || '') + ' ' + (typeof n.className === 'string' ? n.className : '');
      if (sideWidgetRe.test(hint)) return true;
    }
    return false;
  };
  document.querySelectorAll('[data-wp-cand]').forEach((n) => n.removeAttribute('data-wp-cand'));

  let fieldCount = 0;
  let hasFile = false;
  let hasTextarea = false;
  for (const el of document.querySelectorAll('input, select, textarea')) {
    if (el.disabled) continue;
    const tag = el.tagName.toLowerCase();
    const type = tag === 'input' ? (el.getAttribute('type') || 'text').toLowerCase() : tag;
    if (['hidden', 'submit', 'button', 'reset', 'image', 'search', 'password'].includes(type)) continue;
    if (type === 'file') {
      if (el.closest('form') || isVisible(el)) { hasFile = true; fieldCount += 1; }
      continue;
    }
    if (!isVisible(el)) continue;
    if (el.closest(chrome) || inCookieBanner(el, false)) continue;
    const hint = [el.name, el.id, el.placeholder, el.getAttribute('aria-label') || ''].join(' ').toLowerCase();
    if (/(search|keyword|query|filter|newsletter|subscribe)/.test(hint)) continue;
    if (inSideWidget(el)) continue;
    if (tag === 'textarea') hasTextarea = true;
    fieldCount += 1;
  }

  const headingText = Array.from(document.querySelectorAll(
    'h1, h2, h3, legend, [role="heading"], [aria-current="step"], [data-automation-id="stepTitle"]'
  )).filter(isVisible).map((n) => norm(n.textContent)).join(' | ').toLowerCase();
  const review = /(review (your|my|and|&) ?(application|submit)?|^review$|\\| review|review \\||application summary|confirm (your )?submission|review & submit|review and submit)/.test(headingText);

  // Something else (a popup's glass, an overlay) is on top of the control.
  const isCovered = (el) => {
    const r = el.getBoundingClientRect();
    const x = r.left + r.width / 2;
    const y = r.top + r.height / 2;
    if (x < 0 || y < 0 || x >= window.innerWidth || y >= window.innerHeight) return false;
    const hit = document.elementFromPoint(x, y);
    return Boolean(hit) && hit !== el && !el.contains(hit) && !hit.contains(el);
  };
  const controls = [];
  let idx = 0;
  for (const el of document.querySelectorAll('button, a, [role="button"], input[type="button"], input[type="submit"]')) {
    if (!isVisible(el)) continue;
    const label = cleanLabel(el);
    if (!label || label.length > 60) continue;
    const low = label.toLowerCase();
    const href = (el.getAttribute('href') || '').toLowerCase();
    if (href.startsWith('mailto:') || href.startsWith('tel:') || href.startsWith('javascript:alert')) continue;
    let kind = null;
    if (/(apply|application|interested)/.test(low)) kind = 'entry';
    else if (/^(next|continue|proceed|save (and|&) (continue|next)|next step|continue to next step)\\b/.test(low)) kind = 'forward';
    else if (/^(accept|allow|i accept|agree)/.test(low) && inCookieBanner(el, true)) kind = 'cookie';
    if (!kind) continue;
    const token = String(idx++);
    el.setAttribute('data-wp-cand', token);
    controls.push({
      token,
      kind,
      label,
      control_type: (el.getAttribute('type') || el.tagName || '').toLowerCase(),
      automation_id: el.getAttribute('data-automation-id') || null,
      external_oauth: /(linkedin|indeed|glassdoor|facebook|google)\\./.test(href)
        || /(linkedin|indeed|glassdoor|facebook|google|seek|xing)/.test(low),
      // "Apply now ▾": opens a menu (Apply Now / Apply with LinkedIn) instead of the form.
      menu_toggle: ['true', 'menu'].includes((el.getAttribute('aria-haspopup') || '').toLowerCase())
        || /dropdown/i.test(el.getAttribute('data-toggle') || el.getAttribute('data-bs-toggle') || ''),
      in_menu: Boolean(el.closest('[role="menu"], .dropdown-menu')) || el.getAttribute('role') === 'menuitem',
      // Workday "Start Your Application" popup: the posting's Apply button stays
      // visible under the popup's glass, so it must not be clicked again.
      in_dialog: Boolean(el.closest('[role="dialog"], [aria-modal="true"], [data-automation-activepopup="true"]')),
      covered: isCovered(el),
    });
  }
  return { fieldCount, hasFile, hasTextarea, review, headingText: headingText.slice(0, 300), controls };
}
"""

# Cheap fingerprint used to notice an SPA re-render after a click.
_PAGE_SIGNATURE_JS = """
() => {
  const parts = [location.href];
  document.querySelectorAll('h1, h2, h3, legend').forEach((n) => parts.push((n.textContent || '').trim().slice(0, 60)));
  document.querySelectorAll('input, select, textarea').forEach((n) => parts.push(n.name || n.id || n.type || ''));
  return parts.join('|').slice(0, 4000);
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

# "Apply as guest" / "Continue without an account": no login needed at all.
_FIND_GUEST_OPTION_JS = """
() => {
  const isVisible = (el) => {
    const style = window.getComputedStyle(el);
    if (style.display === 'none' || style.visibility === 'hidden') return false;
    const rect = el.getBoundingClientRect();
    return rect.width > 0 && rect.height > 0;
  };
  document.querySelectorAll('[data-wp-guest]').forEach((n) => n.removeAttribute('data-wp-guest'));
  const re = /^(apply|continue|proceed)( as (a )?guest| without (an |creating an |signing in|logging in|account)( account)?)$|^guest (apply|application|checkout)$/;
  for (const el of document.querySelectorAll('a, button, [role="button"], input[type="button"]')) {
    if (!isVisible(el)) continue;
    const label = (el.innerText || el.value || el.getAttribute('aria-label') || '').replace(/\\s+/g, ' ').trim().toLowerCase();
    if (label.length <= 50 && re.test(label)) {
      el.setAttribute('data-wp-guest', '1');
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

_FIND_EMAIL_SIGNIN_OPTION_JS = """
() => {
  const isVisible = (el) => {
    const style = window.getComputedStyle(el);
    if (style.display === 'none' || style.visibility === 'hidden') return false;
    const rect = el.getBoundingClientRect();
    return rect.width > 0 && rect.height > 0;
  };
  document.querySelectorAll('[data-wp-email-signin]').forEach((n) => n.removeAttribute('data-wp-email-signin'));
  const re = /^((sign|log) ?in|login|continue|sign up|create (an )?account) (with|using|via) (your )?(email|e-mail)( address)?$|^(use|continue with) (your )?(email|e-mail)( address)?$/;
  for (const el of document.querySelectorAll('a, button, [role="button"], input[type="button"]')) {
    if (!isVisible(el)) continue;
    const label = (el.innerText || el.value || el.getAttribute('aria-label') || '').replace(/\\s+/g, ' ').trim().toLowerCase();
    if (label.length <= 50 && re.test(label)) {
      el.setAttribute('data-wp-email-signin', '1');
      return label;
    }
  }
  return null;
}
"""

# Cookie banners: prefer Decline / Reject (fewest cookies), else Accept. A
# button counts when a nearby container talks about cookies.
_DISMISS_COOKIE_JS = """
() => {
  const isVisible = (el) => {
    const style = window.getComputedStyle(el);
    if (style.display === 'none' || style.visibility === 'hidden') return false;
    const rect = el.getBoundingClientRect();
    return rect.width > 0 && rect.height > 0;
  };
  const inBanner = (el) => {
    for (let n = el.parentElement, i = 0; n && n !== document.body && i < 6; n = n.parentElement, i++) {
      const hint = [n.id || '', typeof n.className === 'string' ? n.className : '', n.getAttribute('aria-label') || ''].join(' ');
      if (/(cookie|consent|onetrust|gdpr|truste)/i.test(hint)) return true;
      const text = (n.innerText || '');
      if (text.length < 1500 && /cookie/i.test(text)) return true;
    }
    return false;
  };
  const rank = [/^(decline|reject|reject all|decline all|necessary only|only necessary|accept (only )?(necessary|essential)( cookies)?|refuse)/, /^(accept|accept all|allow|allow all|i accept|agree|ok|got it)( cookies)?$/];
  const buttons = Array.from(document.querySelectorAll('button, a, [role="button"]')).filter(isVisible);
  for (const re of rank) {
    for (const el of buttons) {
      const label = (el.innerText || el.getAttribute('aria-label') || '').replace(/\\s+/g, ' ').trim().toLowerCase();
      if (label && label.length <= 40 && re.test(label) && inBanner(el)) {
        el.click();
        return label;
      }
    }
  }
  return null;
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


GENERIC_MAX_STEPS = 12
ENTRY_MAX_HOPS = 3


class Tier1PlaywrightFiller:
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
            page = await self._click_and_settle(
                context, page, root, f'[data-wp-cand="{forward["token"]}"]', ats_type
            )
            advanced = True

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

    async def apply_answers(
        self, cdp_url: str, page_url: str | None, answers: list[tuple[dict[str, Any], str]]
    ) -> list[int]:
        """Put model-picked answers into the open form. Returns the indexes applied.

        Clicks only options/fields named by the answers: never a button, so the
        Submit guardrail isn't in play.
        """
        from app.services.auto_apply.screening import _pick_page

        done: list[int] = []
        if not answers:
            return done
        async with async_playwright() as p:
            browser = await p.chromium.connect_over_cdp(cdp_url)
            try:
                pages = [pg for ctx in browser.contexts for pg in ctx.pages]
                page = _pick_page(pages, page_url)
                if page is None:
                    return done
                for idx, (field, value) in enumerate(answers):
                    for frame in page.frames:
                        try:
                            if await self._apply_one(frame, page, field, value):
                                done.append(idx)
                                break
                        except PlaywrightError as exc:
                            logger.debug("apply %r failed: %r", field.get("label"), exc)
            finally:
                await browser.close()  # disconnect only
        return done

    async def _apply_one(self, frame: Any, page: Page, field: dict[str, Any], value: str) -> bool:
        kind = field.get("field_type", "text")
        fid, name = field.get("id") or "", field.get("name") or ""
        if kind == "radio":
            return bool(await frame.evaluate(
                """([name, want]) => {
                  const norm = (s) => (s || '').replace(/\\s+/g, ' ').trim().toLowerCase();
                  const radios = Array.from(document.querySelectorAll(`input[type="radio"][name="${CSS.escape(name)}"]`));
                  for (const r of radios) {
                    const lab = r.id && document.querySelector(`label[for="${CSS.escape(r.id)}"]`);
                    const text = lab ? lab.textContent : (r.closest('label')?.textContent || r.getAttribute('aria-label') || r.value);
                    if (norm(text) === norm(want) || norm(r.getAttribute('aria-label')).startsWith(norm(want) + ',')) {
                      (lab || r).click();
                      if (!r.checked) r.click();
                      return r.checked;
                    }
                  }
                  return false;
                }""",
                [name, value],
            ))
        sel = f'[id="{fid}"]' if fid else (f'[name="{name}"]' if name else "")
        if not sel:
            return False
        loc = frame.locator(sel).first
        if await loc.count() == 0:
            return False
        if field.get("tag") == "select" or kind == "select":
            await loc.select_option(label=value, timeout=3000)
            return True
        if kind == "checkbox":
            if _norm(value) in {"yes", "true", "1", "checked", "i agree", "agree"}:
                await loc.evaluate("(el) => { if (!el.checked) el.click(); return el.checked; }")
                return True
            return False
        if kind == "dropdown":
            return await self._choose_dropdown(frame, loc, value)
        await loc.fill(value, timeout=3000)
        return True

    async def _visible_options(self, root: Any) -> tuple[Any, list[str]]:
        options = root.locator('[role="option"]:visible')
        n = min(await options.count(), 80)
        texts = [re.sub(r"\s+", " ", (await options.nth(k).inner_text()) or "").strip() for k in range(n)]
        return options, texts

    async def _dropdown_options(self, root: Any, locator: Any) -> list[str]:
        """Open a custom dropdown, read its options, close it. [] for search-as-you-type lists."""
        try:
            await locator.click(timeout=2000)
            await locator.page.wait_for_timeout(400)
            _, texts = await self._visible_options(root)
            await locator.press("Escape")
        except PlaywrightError:
            return []
        return [t for t in texts if t and not re.match(r"^(no options|loading)", t, re.I)]

    async def _shown_choice(self, locator: Any) -> str:
        return str(await locator.evaluate(
            """(el) => {
              const ctl = el.closest('[class*="__control"], [class*="-control"], .v-field, .v-select, .select2-container');
              if (!ctl) return el.value || '';
              const sv = ctl.querySelector('[class*="single-value"], [class*="singleValue"], .v-select__selection, .select2-selection__rendered');
              return ((sv ? sv.textContent : ctl.innerText) || el.value || '').replace(/\\s+/g, ' ').trim();
            }"""
        ) or "")

    async def _choose_dropdown(self, root: Any, locator: Any, value: str) -> bool:
        """Open, pick the matching option (typing to search if needed), and check it stuck."""
        try:
            await locator.click(timeout=3000)
            await locator.page.wait_for_timeout(400)
            options, texts = await self._visible_options(root)
            hit = match_option(texts, value)
            if hit is None:
                # Long or async lists (schools): type to filter, then match again.
                await locator.fill("")
                await locator.type(value[:30], delay=25)
                await locator.page.wait_for_timeout(1000)
                options, texts = await self._visible_options(root)
                hit = match_option(texts, value)
            if hit is None:
                await locator.fill("")
                await locator.press("Escape")
                return False
            await options.nth(texts.index(hit)).click(timeout=3000)
            await locator.page.wait_for_timeout(250)
            shown = _norm(await self._shown_choice(locator))
            ok = bool(shown) and (_norm(hit) in shown or shown in _norm(hit))
            if not ok:
                logger.info("Dropdown %r: picked %r but it shows %r", value, hit, shown)
            return ok
        except PlaywrightError as exc:
            logger.debug("Dropdown pick %r failed: %r", value, exc)
            return False

    async def _click_radio(self, locator: Any) -> bool:
        """Pick a radio; styled widgets (Eightfold) cover the input, so fall back
        to its label, then a DOM click. True once the input reads checked."""
        try:
            await locator.check(timeout=1500)
            return True
        except PlaywrightError:
            pass
        try:
            return bool(await locator.evaluate(
                """(el) => {
                  const lab = el.id && document.querySelector(`label[for="${CSS.escape(el.id)}"]`);
                  (lab || el).click();
                  if (!el.checked) el.click();
                  return el.checked;
                }"""
            ))
        except PlaywrightError:
            return False

    async def _fill_visible_fields(
        self,
        root: Page | Frame,
        ats_type: ATSType,
        resume_path: Path,
        profile: CandidateProfile,
        tenant_host: str,
    ) -> tuple[int, list[dict[str, Any]]]:
        """Fill, then look again: answers can reveal new fields (Eightfold shows
        Legal Name / Address only after earlier questions are answered)."""
        total = 0
        remaining: list[dict[str, Any]] = []
        for _ in range(3):
            filled, remaining = await self._fill_visible_fields_once(
                root, ats_type, resume_path, profile, tenant_host
            )
            total += filled
            if filled == 0:
                break
            await asyncio.sleep(0.4)  # let the page render what the answers revealed
        return total, remaining

    async def _fill_visible_fields_once(
        self,
        root: Page | Frame,
        ats_type: ATSType,
        resume_path: Path,
        profile: CandidateProfile,
        tenant_host: str,
    ) -> tuple[int, list[dict[str, Any]]]:
        fields: list[dict[str, Any]] = await root.evaluate(_INSPECT_CONTROLS_JS)
        filled_count = 0
        remaining: list[dict[str, Any]] = []
        radio_groups: dict[str, dict[str, Any]] = {}
        answered_groups: set[str] = set()

        # Radio questions: pick the option from the profile first (no LLM).
        by_group: dict[str, list[dict[str, Any]]] = {}
        for f in fields:
            if f.get("field_type") == "radio":
                key = f.get("name") or f.get("question") or f.get("id", "")
                by_group.setdefault(key, []).append(f)
        radio_pick: dict[str, str | None] = {}
        for key, group in by_group.items():
            question = group[0].get("question") or ""
            labels = [g.get("label", "") for g in group]
            pick = answer_choice(question, labels, profile) if question else None
            if pick is None and question:
                hint = _resolve_profile_value({**group[0], "label": question}, profile) or (
                    self.memory_store.lookup_best(question, ats_scope=tenant_host)
                    or self.memory_store.lookup_best(question, ats_scope=ats_type)
                )
                if hint:
                    pick = match_option(labels, str(hint))
            radio_pick[key] = pick

        for field in fields:
            field_type = field.get("field_type", "")
            token = field["token"]
            if _is_current_job_end(field, profile):
                continue  # still working there: no end date
            locator = root.locator(f'[data-wp-field-id="{token}"]')

            if field_type == "password":
                continue

            if field_type == "dropdown":
                if not field.get("value", "").strip():
                    hint = _resolve_profile_value(field, profile)
                    question = " ".join(
                        x for x in (field.get("section", ""), field.get("label", "")) if x
                    )
                    options = await self._dropdown_options(root, locator)
                    pick = answer_choice(question, options, profile) if options else None
                    if pick is None and hint:
                        pick = match_option(options, str(hint)) if options else str(hint)
                    if pick and await self._choose_dropdown(root, locator, pick):
                        filled_count += 1
                        continue
                    if field.get("required") or hint:
                        remaining.append(
                            {
                                "label": field.get("label", ""),
                                "question": question,
                                "field_type": "dropdown",
                                "name": field.get("name", ""),
                                "id": field.get("id", ""),
                                "required": bool(field.get("required")),
                                "suggested_answer": hint or "",
                                "options": options[:60],
                            }
                        )
                continue

            if field_type == "file":
                file_meta = " ".join(
                    [
                        str(field.get("label") or ""),
                        str(field.get("question") or ""),
                        str(field.get("name") or ""),
                        str(field.get("id") or ""),
                    ]
                ).lower()
                is_non_resume_upload = _is_non_resume_file_slot(file_meta)
                if not is_non_resume_upload and not field.get("has_file") and resume_path.is_file():
                    await locator.set_input_files(str(resume_path))
                    filled_count += 1
                elif field.get("required") and not field.get("has_file"):
                    remaining.append(
                        {
                            "label": field.get("label", ""),
                            "field_type": "file",
                            "name": field.get("name", ""),
                            "id": field.get("id", ""),
                            "required": True,
                        }
                    )
                continue

            already_filled = (
                bool(field.get("checked") or field.get("group_checked"))
                if field_type in ("checkbox", "radio")
                else bool(field.get("value", "").strip())
            )
            if already_filled:
                continue

            group_key = field.get("name") or field.get("question") or field.get("id", "")
            if field_type == "radio" and group_key in answered_groups:
                continue
            # A Yes/No radio is answered from its question, not its "Yes" label.
            ask = field
            if field_type == "radio" and field.get("question"):
                ask = {**field, "label": field["question"]}
            if field_type == "radio":
                resolved = radio_pick.get(group_key)
            else:
                resolved = _resolve_profile_value(ask, profile)
            if not resolved and field_type != "radio" and ask.get("label"):
                resolved = self.memory_store.lookup_best(
                    ask["label"], ats_scope=tenant_host
                ) or self.memory_store.lookup_best(ask["label"], ats_scope=ats_type)
            if not resolved and field.get("tag") == "select" and ask.get("label"):
                resolved = answer_choice(
                    ask["label"],
                    [o.get("text", "") for o in field.get("options", []) if o.get("value")],
                    profile,
                )

            did_fill = False
            if resolved:
                if field.get("tag") == "select":
                    option_val = _match_select_option(
                        field.get("options", []), resolved
                    )
                    if option_val is None:
                        texts = [o.get("text", "") for o in field.get("options", [])]
                        hit = match_option(texts, str(resolved))
                        if hit is not None:
                            option_val = next(
                                o["value"] for o in field["options"] if o.get("text") == hit
                            )
                    if option_val is not None:
                        await locator.select_option(value=option_val)
                        did_fill = True
                elif field_type == "checkbox":
                    if _norm(resolved) in {"yes", "true", "1", "checked"}:
                        await locator.check()
                        did_fill = True
                elif field_type == "radio":
                    if field.get("label", "") == resolved:
                        if await self._click_radio(locator):
                            did_fill = True
                            answered_groups.add(group_key)
                else:
                    await locator.fill(str(resolved))
                    did_fill = True

            if did_fill:
                filled_count += 1
            elif field_type == "radio":
                # One entry per unanswered question, with its options, for Tier 2.
                if field.get("required") or resolved:
                    radio_groups.setdefault(group_key, {
                        "label": ask.get("label", ""),
                        "field_type": "radio",
                        "name": field.get("name", ""),
                        "id": field.get("id", ""),
                        "required": bool(field.get("required")),
                        "suggested_answer": resolved or "",
                        "options": [],
                    })["options"].append(field.get("label", ""))
            elif field.get("required"):
                remaining.append(
                    {
                        "label": ask.get("label", ""),
                        "field_type": field_type,
                        "name": field.get("name", ""),
                        "id": field.get("id", ""),
                        "required": True,
                    }
                )

        remaining.extend(g for k, g in radio_groups.items() if k not in answered_groups)
        return filled_count, remaining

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
                    page = next(
                        (pg for pg in context.pages if pg.url.startswith(job_url)),
                        None,
                    )
                if page is None:
                    blank = next(
                        (pg for pg in context.pages if pg.url == "about:blank"), None
                    )
                    page = blank if blank is not None else await context.new_page()
                    await page.goto(job_url, wait_until="domcontentloaded")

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

                if ats_type == "workday" and auth_pause_reason is None:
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


async def capture_user_interventions(
    cdp_url: str,
    job_url_prefix: str,
    memory_store: MemoryStore,
    ats_scope: str,
) -> list[LearnedAnswer]:
    """Read manually entered/changed visible form answers via CDP; return [] if tab closed."""
    captured: list[LearnedAnswer] = []
    try:
        async with async_playwright() as p:
            try:
                browser = await p.chromium.connect_over_cdp(cdp_url)
            except (PlaywrightError, OSError, TimeoutError):
                return []

            try:
                target_page: Page | None = None
                for ctx in browser.contexts:
                    for pg in ctx.pages:
                        if not pg.is_closed() and pg.url.startswith(job_url_prefix):
                            target_page = pg
                            break
                    if target_page is not None:
                        break

                if target_page is None:
                    return []

                roots: list[Page | Frame] = [target_page]
                for frame in target_page.frames:
                    if frame != target_page.main_frame:
                        roots.append(frame)

                for root in roots:
                    try:
                        fields: list[dict[str, Any]] = await root.evaluate(
                            _INSPECT_CONTROLS_JS
                        )
                    except PlaywrightError:
                        continue

                    for field in fields:
                        field_type = field.get("field_type", "")
                        if field_type in ("password", "hidden", "file"):
                            continue

                        label = (field.get("label") or "").strip()
                        if not label:
                            continue

                        if field.get("tag") == "select":
                            raw_val = (field.get("value") or "").strip()
                            if not raw_val:
                                continue
                            answer = (field.get("selected_text") or raw_val).strip()
                        elif field_type in ("checkbox", "radio"):
                            if not field.get("checked"):
                                continue
                            answer = (
                                (field.get("value") or "Yes").strip()
                                if field_type == "radio"
                                else "Yes"
                            )
                        else:
                            answer = (field.get("value") or "").strip()

                        if not answer:
                            continue

                        existing = memory_store.lookup_best(label, ats_scope=ats_scope)
                        if existing == answer:
                            continue

                        entry = memory_store.record_answer(
                            question_text=label,
                            field_type=field_type,
                            answer=answer,
                            ats_scope=ats_scope,
                        )
                        captured.append(entry)
            except (PlaywrightError, OSError, TimeoutError):
                return []
            finally:
                try:
                    await browser.close()
                except (PlaywrightError, OSError, TimeoutError):
                    pass
    except (PlaywrightError, OSError, TimeoutError):
        return []

    return captured
