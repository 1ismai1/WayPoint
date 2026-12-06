from __future__ import annotations

import re
import time
from pathlib import Path
from typing import Any

from playwright.async_api import Error as PlaywrightError
from playwright.async_api import Frame, Page, async_playwright
from pydantic import BaseModel, Field

from app.db.models import LearnedAnswer
from app.services.ats_detector import ATSType
from app.services.auto_apply.guardrails import detect_otp_or_captcha, is_submit_control
from app.services.credential_store import CredentialStore
from app.services.memory_store import MemoryStore
from app.services.profile_store import CandidateProfile


class Tier1Result(BaseModel):
    """Structured outcome from deterministic Tier 1 Playwright form filling."""

    filled_count: int = 0
    remaining_fields: list[dict[str, Any]] = Field(default_factory=list)
    reached_review_step: bool = False
    auth_pause_reason: str | None = None
    elapsed_ms: int = 0
    page_url: str | None = None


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

  const results = [];
  const controls = document.querySelectorAll('input, select, textarea');
  let idx = 0;
  for (const el of controls) {
    if (el.disabled || el.readOnly) continue;
    const tag = el.tagName.toLowerCase();
    const inputType = tag === 'input'
      ? (el.getAttribute('type') || 'text').toLowerCase()
      : tag;
    // ATS upload widgets hide the real <input type="file"> behind a styled button.
    if (inputType !== 'file' && !isVisible(el)) continue;
    if (['hidden', 'submit', 'button', 'reset', 'image'].includes(inputType)) {
      continue;
    }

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
    } else {
      item.value = el.value || '';
    }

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


def _resolve_profile_value(field: dict[str, Any], profile: CandidateProfile) -> str | None:
    label = _norm(field.get("label", ""))
    raw_attrs = [field.get("name", ""), field.get("id", ""), field.get("automation_id", "")]
    meta = " ".join(
        [label]
        + [_norm(v) for v in raw_attrs]
        + [_split_identifier(v) for v in raw_attrs]
        + [_norm(field.get("placeholder", ""))]
    )

    if any(tok in meta for tok in ("first name", "first_name", "firstname", "fname")):
        return profile.first_name or None
    if any(tok in meta for tok in ("last name", "last_name", "lastname", "lname")):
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
        return (
            "Yes"
            if (profile.work_authorization_canada or profile.work_authorization_us)
            else "No"
        )

    if "sponsorship" in meta or "sponsor" in meta:
        if "canada" in meta:
            return "Yes" if profile.requires_sponsorship_canada else "No"
        if _mentions_us(meta):
            return "Yes" if profile.requires_sponsorship_us else "No"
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


class Tier1PlaywrightFiller:
    """Deterministic sub-3s Playwright fast-filler for known ATS forms."""

    def __init__(
        self,
        memory_store: MemoryStore,
        credential_store: CredentialStore,
    ) -> None:
        self.memory_store = memory_store
        self.credential_store = credential_store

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
        self, root: Page | Frame, page: Page, tenant_host: str
    ) -> str | None:
        info = await root.evaluate(_DETECT_SIGNIN_FORM_JS)
        if not isinstance(info, dict) or not info.get("found"):
            return None

        creds = self.credential_store.get_credentials(tenant_host)
        if creds is None:
            return None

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

        return await detect_otp_or_captcha(page)

    async def _fill_visible_fields(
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

        for field in fields:
            field_type = field.get("field_type", "")
            token = field["token"]
            locator = root.locator(f'[data-wp-field-id="{token}"]')

            if field_type == "password":
                continue

            if field_type == "file":
                if not field.get("has_file") and resume_path.is_file():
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
                bool(field.get("checked"))
                if field_type in ("checkbox", "radio")
                else bool(field.get("value", "").strip())
            )
            if already_filled:
                continue

            resolved = _resolve_profile_value(field, profile)
            if not resolved and field.get("label"):
                resolved = self.memory_store.lookup_best(
                    field["label"], ats_scope=tenant_host
                ) or self.memory_store.lookup_best(field["label"], ats_scope=ats_type)

            did_fill = False
            if resolved:
                if field.get("tag") == "select":
                    option_val = _match_select_option(
                        field.get("options", []), resolved
                    )
                    if option_val is not None:
                        await locator.select_option(value=option_val)
                        did_fill = True
                elif field_type == "checkbox":
                    if _norm(resolved) in {"yes", "true", "1", "checked"}:
                        await locator.check()
                        did_fill = True
                elif field_type == "radio":
                    if _norm(field.get("value", "")) == _norm(resolved) or _norm(
                        field.get("label", "")
                    ) == _norm(resolved):
                        await locator.check()
                        did_fill = True
                else:
                    await locator.fill(str(resolved))
                    did_fill = True

            if did_fill:
                filled_count += 1
            elif field.get("required"):
                remaining.append(
                    {
                        "label": field.get("label", ""),
                        "field_type": field_type,
                        "name": field.get("name", ""),
                        "id": field.get("id", ""),
                        "required": True,
                    }
                )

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
    ) -> Tier1Result:
        """Connect over CDP, fill deterministic fields, respect Submit guardrails, and disconnect.

        reuse_open_page: on Resume, keep working in the tab the human left open
        (they may have clicked Apply onto another page or site) instead of
        reloading the original job URL.
        """
        started = time.monotonic()
        final_page_url: str | None = None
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
                page = next(
                    (pg for pg in context.pages if pg.url.startswith(job_url)),
                    None,
                )
                if reuse_open_page:
                    open_pages = [
                        pg for pg in context.pages
                        if not pg.is_closed() and pg.url not in ("", "about:blank")
                    ]
                    if open_pages:
                        page = open_pages[-1]  # most recently opened tab
                if page is None:
                    blank = next(
                        (pg for pg in context.pages if pg.url == "about:blank"), None
                    )
                    page = blank if blank is not None else await context.new_page()
                    await page.goto(job_url, wait_until="domcontentloaded")

                auth_pause_reason = await detect_otp_or_captcha(page)
                if auth_pause_reason is None:
                    root = await self._resolve_target_root(page, ats_type)
                    auth_pause_reason = await self._handle_sign_in(
                        root, page, tenant_host
                    )

                if auth_pause_reason is None:
                    max_steps = 10 if ats_type == "workday" else 1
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
