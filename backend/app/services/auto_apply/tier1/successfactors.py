"""SAP SuccessFactors career sites (career2.successfactors.eu, career55.sapsf.eu ...).

What is special there, and handled here or in the shared code:
- Dropdowns are text boxes (role=combobox) whose list ([role=option] items) is
  drawn later in a floating popover; the list is found through aria-controls
  (field_fill._visible_options), never by reading whatever list is on screen.
- "No Selection" is the empty value of every dropdown (page_inspect).
- The resume is not an <input type=file>: an "Upload a Resume" tile opens a
  small menu ("Upload from my device" ...) that then opens the file picker.
  That last part is also how several other ATSs work, so the upload helper
  here is used for any page without a resume file box.
"""

from __future__ import annotations

import logging
import re
from pathlib import Path
from typing import Any

from playwright.async_api import Error as PlaywrightError
from playwright.async_api import Frame, Page

logger = logging.getLogger(__name__)

SF_HOST_RE = re.compile(r"(successfactors\.(eu|com)|sapsf\.(eu|com|cn)|\.jobs2web\.com)", re.I)


def is_successfactors(url: str | None) -> bool:
    return bool(url and SF_HOST_RE.search(url))


# Find the "Upload a Resume" control (SuccessFactors tile, or any button/link
# that says upload/attach resume) and mark it data-wp-resume-upload="1".
_FIND_RESUME_UPLOAD_JS = r"""
() => {
  const vis = (el) => { const s = getComputedStyle(el); const r = el.getBoundingClientRect();
    return s.display !== 'none' && s.visibility !== 'hidden' && r.width > 0 && r.height > 0; };
  const txt = (el) => (el.innerText || el.textContent || '').replace(/\s+/g, ' ').trim();
  document.querySelectorAll('[data-wp-resume-upload]').forEach((n) => n.removeAttribute('data-wp-resume-upload'));
  const mark = (el, how) => { el.setAttribute('data-wp-resume-upload', '1'); return how; };

  // SuccessFactors: <div class="attachmentField"><label>Resume</label> ... <span class="addAttachments" role="button">
  for (const field of document.querySelectorAll('.attachmentField, [class*="attachment" i]')) {
    const label = field.querySelector('label');
    const name = label ? txt(label) : '';
    if (!/^(\*\s*)?(resume|cv|résumé|resume\/cv|cv\/resume)\b/i.test(name)) continue;
    const done = field.querySelector('[id$="_attachDownloadLabel"]:not(.displayNone)');
    if (done && !/upload a resume/i.test(txt(done))) return null;  // already attached
    const btn = field.querySelector('.addAttachments, [role="button"][id$="_attachIcon"], .attachActions [role="button"]');
    if (btn && vis(btn)) return mark(btn, 'successfactors resume tile');
  }
  const re = /^(\+\s*)?(upload|attach|add|choose|select)( a| your| my)? (resume|cv|résumé)( file)?$/i;
  for (const el of document.querySelectorAll('button, a, [role="button"], label, div, span')) {
    if (!vis(el)) continue;
    const t = txt(el);
    if (!t || t.length > 40 || !re.test(t)) continue;
    if (el.querySelector('button, a, [role="button"]') && el.tagName !== 'LABEL') continue;  // the innermost one
    return mark(el, t);
  }
  return null;
}
"""

# In the menu / dialog that the upload control opened: the "from my device" choice.
_FIND_DEVICE_OPTION_JS = r"""
() => {
  const vis = (el) => { const s = getComputedStyle(el); const r = el.getBoundingClientRect();
    return s.display !== 'none' && s.visibility !== 'hidden' && r.width > 0 && r.height > 0; };
  document.querySelectorAll('[data-wp-device-upload]').forEach((n) => n.removeAttribute('data-wp-device-upload'));
  const good = /(my (computer|device|desktop)|from (this |your )?(computer|device|desktop)|local (file|drive)|^browse|^choose (a )?file|^select (a )?file|^upload( a)? file|^upload$|^upload from (my )?device)/i;
  const bad = /(dropbox|google|drive|onedrive|linkedin|indeed|cloud|paste|url|link|cancel|close)/i;
  for (const el of document.querySelectorAll('button, a, [role="button"], [role="menuitem"], [role="option"], li, label')) {
    if (!vis(el)) continue;
    const t = (el.innerText || el.getAttribute('aria-label') || el.title || '').replace(/\s+/g, ' ').trim();
    if (!t || t.length > 50 || !good.test(t) || bad.test(t)) continue;
    el.setAttribute('data-wp-device-upload', '1');
    return t;
  }
  return null;
}
"""


async def upload_resume_via_widget(root: Page | Frame, page: Page, resume_path: Path) -> str | None:
    """Upload the resume through an upload button / menu (no visible file box).

    Returns a short note of what was clicked when the file was handed over,
    else None. Never clicks Submit-like controls: only upload / browse ones.
    """
    if not resume_path.is_file():
        return None
    try:
        how = await root.evaluate(_FIND_RESUME_UPLOAD_JS)
    except PlaywrightError:
        return None
    if not how:
        return None
    target = root.locator('[data-wp-resume-upload="1"]').first
    for level in range(3):
        try:
            async with page.expect_file_chooser(timeout=3500) as chooser_info:
                try:
                    await target.click(timeout=3000)
                except PlaywrightError:
                    await target.evaluate("(el) => el.click()")
            chooser = await chooser_info.value
            await chooser.set_files(str(resume_path))
            await page.wait_for_timeout(1500)  # the site uploads / parses it
            return f"uploaded the resume via {how!r}"
        except PlaywrightError:
            pass  # no file picker: a menu or dialog opened instead
        try:
            # A file box may have appeared in the dialog.
            box = root.locator('input[type="file"]').last
            if await box.count():
                await box.set_input_files(str(resume_path))
                await page.wait_for_timeout(1500)
                return f"uploaded the resume via {how!r} (file box in its dialog)"
            nxt = await root.evaluate(_FIND_DEVICE_OPTION_JS)
        except PlaywrightError:
            nxt = None
        if not nxt:
            logger.info("Resume upload: %r opened nothing usable (level %s)", how, level)
            try:
                await page.keyboard.press("Escape")
            except PlaywrightError:
                pass
            return None
        how = f"{how} > {nxt}"
        target = root.locator('[data-wp-device-upload="1"]').first
    return None
