"""Read and rewrite the screening questions on the live application form.

After auto-fill, the questions the form *actually* asks (and what WayPoint put
in them) are read back from the open tab and shown to the human. When they
edit an answer and press Update, it is written straight into the form field.
Nothing here clicks anything, so the Submit guardrail is never in play.
"""
from __future__ import annotations

import logging
import re
from typing import Any

from playwright.async_api import Error as PlaywrightError
from playwright.async_api import Page, async_playwright

from app.services.auto_apply.page_picker import pick_work_page_sync
from app.services.auto_apply.tier1_playwright import _INSPECT_CONTROLS_JS
from app.services.auto_apply.frames import readable_frames

logger = logging.getLogger(__name__)

# Contact/profile fields: filled from the profile, not screening questions.
_STANDARD_FIELD_RE = re.compile(
    r"\b(first|last|middle|full|legal|preferred)\s*name\b|^name$|e-?mail|phone|mobile|"
    r"address|street|city|state|province|zip|postal|country|linkedin|github|website|"
    r"portfolio|resume|cv\b|cover\s*letter|pronoun|^school$|^degree$|discipline|gpa",
    re.IGNORECASE,
)

_APPLY_ANSWERS_JS = """
(answers) => {
  const labelOf = (el) => {
    if (el.id) {
      const l = document.querySelector(`label[for="${CSS.escape(el.id)}"]`);
      if (l && l.textContent) return l.textContent.trim();
    }
    const p = el.closest('label');
    if (p && p.textContent) return p.textContent.trim();
    return (el.getAttribute('aria-label') || el.getAttribute('placeholder') || '').trim();
  };
  const norm = (s) => (s || '').replace(/\\s*\\*\\s*$/, '').replace(/\\s+/g, ' ').trim().toLowerCase();
  const find = (a) => {
    const f = a.field || {};
    if (f.id) { const el = document.getElementById(f.id); if (el) return el; }
    if (f.name) { const el = document.querySelector(`[name="${CSS.escape(f.name)}"]`); if (el) return el; }
    const want = norm(a.question);
    for (const el of document.querySelectorAll('input, textarea, select')) {
      if (norm(labelOf(el)) === want) return el;
    }
    return null;
  };
  const applied = [];
  for (const a of answers) {
    const el = find(a);
    if (!el) continue;
    if (el.tagName.toLowerCase() === 'select') {
      const want = norm(a.answer);
      const opt = Array.from(el.options).find((o) => norm(o.textContent) === want || norm(o.value) === want);
      if (!opt) continue;
      el.value = opt.value;
    } else {
      const setter = Object.getOwnPropertyDescriptor(Object.getPrototypeOf(el), 'value').set;
      setter.call(el, a.answer);
    }
    el.dispatchEvent(new Event('input', { bubbles: true }));
    el.dispatchEvent(new Event('change', { bubbles: true }));
    el.dispatchEvent(new Event('blur', { bubbles: true }));
    applied.push(a.question);
  }
  return applied;
}
"""


def _is_screening_question(item: dict[str, Any], remaining_labels: set[str]) -> bool:
    label = (item.get("label") or "").strip()
    if not label or item.get("field_type") in {"file", "checkbox", "radio", "password"}:
        return False
    if _STANDARD_FIELD_RE.search(label) and not label.endswith("?"):
        return False
    return (
        item.get("tag") == "textarea"
        or label.endswith("?")
        or label.lower() in remaining_labels
        or len(label) >= 35
    )


def _pick_page(pages: list[Page], page_url: str | None) -> Page | None:
    # Skips blank, chrome:// (New Tab) and WayPoint's own tabs.
    return pick_work_page_sync(pages, page_url)


async def read_screening_answers(
    cdp_url: str, page_url: str | None, remaining_labels: list[str] | None = None
) -> list[dict[str, Any]]:
    """Questions on the open form (all frames) with their current answers."""
    wanted = {lbl.strip().lower() for lbl in (remaining_labels or []) if lbl}
    found: list[dict[str, Any]] = []
    seen: set[str] = set()
    async with async_playwright() as p:
        browser = await p.chromium.connect_over_cdp(cdp_url)
        try:
            pages = [pg for ctx in browser.contexts for pg in ctx.pages]
            page = _pick_page(pages, page_url)
            if page is None:
                return []
            for frame in readable_frames(page):
                try:
                    items = await frame.evaluate(_INSPECT_CONTROLS_JS)
                except PlaywrightError:
                    continue
                for item in items:
                    if not _is_screening_question(item, wanted):
                        continue
                    question = item["label"].strip()
                    if question.lower() in seen:
                        continue
                    seen.add(question.lower())
                    answer = item.get("selected_text") if item.get("tag") == "select" else item.get("value")
                    found.append(
                        {
                            "question": question,
                            "answer": answer or "",
                            "source": "form",
                            "field": {
                                "id": item.get("id") or "",
                                "name": item.get("name") or "",
                                "tag": item.get("tag"),
                                "required": bool(item.get("required")),
                            },
                        }
                    )
        finally:
            await browser.close()  # disconnects only; Chromium stays open
    return found


async def apply_screening_answers(
    cdp_url: str, page_url: str | None, answers: list[dict[str, Any]]
) -> list[str]:
    """Write answers into the open form. Returns the questions that were updated."""
    applied: set[str] = set()
    async with async_playwright() as p:
        browser = await p.chromium.connect_over_cdp(cdp_url)
        try:
            pages = [pg for ctx in browser.contexts for pg in ctx.pages]
            page = _pick_page(pages, page_url)
            if page is None:
                raise RuntimeError("The application tab is closed. Run auto-fill again.")
            for frame in readable_frames(page):
                try:
                    applied.update(await frame.evaluate(_APPLY_ANSWERS_JS, answers))
                except PlaywrightError as exc:
                    logger.debug("Frame skipped while applying answers: %s", exc)
        finally:
            await browser.close()
    return sorted(applied)


def empty_required(items: list[dict[str, Any]]) -> list[str]:
    """Labels of required fields still empty (one per radio question)."""
    missing: list[str] = []
    seen: set[str] = set()
    for item in items:
        if not item.get("required"):
            continue
        kind = item.get("field_type")
        label = (item.get("question") or item.get("label") or item.get("name") or "").strip()
        if kind == "radio":
            empty = not item.get("group_checked") and not item.get("checked")
        elif kind == "checkbox":
            empty = not item.get("checked")
        elif kind == "file":
            empty = not item.get("has_file")
        elif item.get("tag") == "select":
            empty = not (item.get("value") or "").strip()
        else:
            empty = not (item.get("value") or "").strip()
        if empty and label and label.lower() not in seen:
            seen.add(label.lower())
            missing.append(label)
    return missing


async def list_empty_required(cdp_url: str, page_url: str | None) -> list[str]:
    """Required fields still empty on the open form (all frames)."""
    missing: list[str] = []
    async with async_playwright() as p:
        browser = await p.chromium.connect_over_cdp(cdp_url)
        try:
            pages = [pg for ctx in browser.contexts for pg in ctx.pages]
            page = _pick_page(pages, page_url)
            if page is None:
                return []
            for frame in readable_frames(page):
                try:
                    items = await frame.evaluate(_INSPECT_CONTROLS_JS)
                except PlaywrightError:
                    continue
                for label in empty_required(items):
                    if label not in missing:
                        missing.append(label)
        finally:
            await browser.close()
    return missing


_LOGIN_WALL_JS = r"""
() => {
  const vis = (el) => {
    const st = window.getComputedStyle(el);
    if (st.display === 'none' || st.visibility === 'hidden') return false;
    const r = el.getBoundingClientRect();
    return r.width > 0 && r.height > 0;
  };
  if (!Array.from(document.querySelectorAll('input[type="password"]')).some(vis)) return false;
  // A real application form can carry an optional password/PIN box: only call it a
  // login wall when the page is small and has no file upload or long-answer box.
  if (Array.from(document.querySelectorAll('textarea, input[type="file"]')).some(vis)) return false;
  const inputs = Array.from(document.querySelectorAll(
    'input:not([type="hidden"]):not([type="checkbox"]):not([type="radio"]):not([type="submit"]):not([type="button"]), select'
  )).filter(vis);
  return inputs.length <= 6;
}
"""


async def page_wants_login(cdp_url: str, page_url: str | None) -> bool:
    """True when the open tab still shows a visible password box (sign-in or
    create-account page), i.e. the fill is not really done."""
    async with async_playwright() as p:
        browser = await p.chromium.connect_over_cdp(cdp_url)
        try:
            pages = [pg for ctx in browser.contexts for pg in ctx.pages]
            page = _pick_page(pages, page_url)
            if page is None:
                return False
            for frame in readable_frames(page):
                try:
                    if await frame.evaluate(_LOGIN_WALL_JS):
                        return True
                except PlaywrightError:
                    continue
        finally:
            await browser.close()
    return False
