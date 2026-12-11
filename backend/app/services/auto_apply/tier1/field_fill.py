"""Fill form fields: text, selects, custom dropdowns, radios, checkboxes and resume uploads."""

from __future__ import annotations

import asyncio
import logging
import re
from pathlib import Path
from typing import Any

from playwright.async_api import Error as PlaywrightError
from playwright.async_api import Frame, Page, async_playwright

from app.services.ats_detector import ATSType
from app.services.auto_apply.choice_answers import (
    SOURCE_PREFERENCE,
    answer_choice,
    expand_region,
    match_option,
)
from app.services.auto_apply.tier1.page_inspect import _INSPECT_CONTROLS_JS
from app.services.auto_apply.tier1.successfactors import upload_resume_via_widget
from app.services.auto_apply.tier1.profile_values import (
    _is_bot_trap,
    _is_current_job_end,
    _is_non_resume_file_slot,
    _match_select_option,
    _norm,
    _resolve_profile_value,
)
from app.services.profile_store import CandidateProfile
from app.services import training_data
from app.services.auto_apply.frames import readable_frames

logger = logging.getLogger(__name__)


class FieldFillMixin:
    """Put profile / memory / model answers into the visible form fields."""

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
                    for frame in readable_frames(page):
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

    async def _visible_options(
        self, root: Any, locator: Any | None = None, wait_ms: int = 0
    ) -> tuple[Any, list[str]]:
        """Visible [role=option]s. With a locator: only the list the field
        controls (aria-controls / aria-owns), so another dropdown's late popup
        (SuccessFactors draws them asynchronously) is never read by mistake.
        wait_ms: keep looking that long for the list to render."""
        scope = root
        scoped = False
        if locator is not None:
            try:
                list_id = await locator.evaluate(
                    "(el) => el.getAttribute('aria-controls') || el.getAttribute('aria-owns') || ''"
                )
            except PlaywrightError:
                list_id = ""
            if list_id and " " not in list_id:
                scope = root.locator(f'[id="{list_id}"]')
                scoped = True
        if not scoped:
            # Workday has one "active list" at a time: never read another
            # dropdown's leftover popup (ADI: How-did-you-hear read the
            # province list, Province read the phone-code list).
            active = root.locator('[data-automation-id="activeListContainer"]:visible').last
            try:
                if await active.count():
                    scope = active
            except PlaywrightError:
                pass
        options = scope.locator('[role="option"]:visible')
        waited = 0
        while True:
            n = min(await options.count(), 80)
            if n or waited >= wait_ms:
                break
            await (locator.page if locator is not None else root).wait_for_timeout(150)
            waited += 150
        texts = [re.sub(r"\s+", " ", (await options.nth(k).inner_text()) or "").strip() for k in range(n)]
        return options, texts

    async def _close_open_lists(self, page: Any) -> None:
        """Escape any dropdown popup left open by the previous field."""
        try:
            for _ in range(2):
                if not await page.locator('[role="option"]:visible').count():
                    return
                await page.keyboard.press("Escape")
                await page.wait_for_timeout(150)
        except PlaywrightError:
            pass

    async def _dropdown_options(self, root: Any, locator: Any) -> list[str]:
        """Open a custom dropdown, read its options, close it. [] for search-as-you-type lists."""
        try:
            await self._close_open_lists(locator.page)
            await locator.click(timeout=2000)
            await locator.page.wait_for_timeout(300)
            _, texts = await self._visible_options(root, locator, wait_ms=2500)
            await locator.press("Escape")
        except PlaywrightError:
            return []
        return [
            t for t in texts
            if t and not re.match(r"^(no options|loading|no selection|select one|please select)", t, re.I)
        ]

    async def _shown_choice(self, locator: Any) -> str:
        return str(await locator.evaluate(
            """(el) => {
              if (el.tagName === 'BUTTON') return (el.innerText || '').replace(/\\s+/g, ' ').trim();
              const ms = el.closest('[data-automation-id="multiSelectContainer"]');
              if (ms) {
                return Array.from(ms.querySelectorAll('[data-automation-id="selectedItem"]'))
                  .map((c) => (c.textContent || '').replace(/\\s+/g, ' ').trim()).join(', ');
              }
              const ctl = el.closest('[class*="__control"], [class*="-control"], .v-field, .v-select, .select2-container');
              if (!ctl) return el.value || '';
              const sv = ctl.querySelector('[class*="single-value"], [class*="singleValue"], .v-select__selection, .select2-selection__rendered');
              return ((sv ? sv.textContent : ctl.innerText) || el.value || '').replace(/\\s+/g, ' ').trim();
            }"""
        ) or "")

    async def _choose_dropdown(self, root: Any, locator: Any, value: str) -> bool:
        """Open, pick the matching option (typing to search if needed), and check it stuck.

        Works for input comboboxes (react-select, SuccessFactors), Workday's
        <button> listboxes (type-ahead) and Workday search prompts (Enter to
        search; a category like "Job Board" opens a second list)."""
        try:
            page = locator.page
            kind = await locator.evaluate(
                "(el) => el.tagName === 'BUTTON' ? 'button' : (el.getAttribute('data-automation-id') === 'searchBox' ? 'prompt' : 'input')"
            )
            chips_before = await _prompt_chips(locator) if kind == "prompt" else []
            await self._close_open_lists(page)
            await locator.click(timeout=3000)
            await page.wait_for_timeout(300)
            options, texts = await self._visible_options(root, locator, wait_ms=2500)
            hit = match_option(texts, value)
            if hit is None:
                # Long or async lists (countries, schools): type to filter, then match again.
                if kind == "button":
                    await page.keyboard.type(value[:4], delay=60)  # listbox type-ahead
                else:
                    await locator.fill("")
                    await locator.type(value[:30], delay=25)
                await page.wait_for_timeout(600)
                options, texts = await self._visible_options(root, locator, wait_ms=3000)
                hit = match_option(texts, value)
                if hit is None and kind == "prompt":
                    # Search-as-you-type lists can be slow: look again before Enter.
                    await page.wait_for_timeout(900)
                    options, texts = await self._visible_options(root, locator, wait_ms=1500)
                    hit = match_option(texts, value)
                if hit is None and kind == "prompt":
                    await locator.press("Enter")  # Workday prompts search on Enter
                    await page.wait_for_timeout(600)
                    options, texts = await self._visible_options(root, locator, wait_ms=3000)
                    hit = match_option(texts, value)
            if hit is None:
                if kind != "button":
                    await locator.fill("")
                await locator.press("Escape")
                if kind == "prompt":
                    # Enter can pick the first search result by itself
                    # (NVIDIA: "Applied Electronics"): take back what we added.
                    await _remove_new_chips(locator, chips_before)
                return False
            want = _norm(value)
            shown = ""
            for _level in range(2):
                await options.nth(texts.index(hit)).click(timeout=3000)
                await page.wait_for_timeout(350)
                shown = _norm(await self._shown_choice(locator))
                if shown and (_norm(hit) in shown or shown in _norm(hit) or want in shown):
                    return True
                options, texts = await self._visible_options(root, locator)
                nxt = match_option(texts, value)
                if nxt is None or nxt == hit:
                    break
                hit = nxt  # a category opened its own list
            logger.info("Dropdown %r: picked %r but it shows %r", value, hit, shown)
            if kind == "prompt":
                await _remove_new_chips(locator, chips_before)
            return False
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
        total += await self._upload_resume_without_file_box(root, resume_path)
        await self._add_empty_rows(root, profile)
        for _ in range(3):
            filled, remaining = await self._fill_visible_fields_once(
                root, ats_type, resume_path, profile, tenant_host
            )
            total += filled
            if filled == 0:
                break
            await asyncio.sleep(0.4)  # let the page render what the answers revealed
        return total, remaining

    async def _upload_resume_without_file_box(self, root: Page | Frame, resume_path: Path) -> int:
        """SuccessFactors and others: no <input type=file> until an "Upload a
        Resume" control (and its "from my device" menu) opens the file picker."""
        if not resume_path or not resume_path.is_file():
            return 0
        try:
            has_box = await root.evaluate(
                "() => document.querySelectorAll('input[type=\"file\"]').length > 0"
            )
        except PlaywrightError:
            return 0
        if has_box:
            return 0
        page = root if isinstance(root, Page) else root.page
        note = await upload_resume_via_widget(root, page, resume_path)
        if note:
            self._note(note)
            return 1
        return 0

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
        radio_source: dict[str, str] = {}
        for key, group in by_group.items():
            question = group[0].get("question") or ""
            labels = [g.get("label", "") for g in group]
            pick = answer_choice(question, labels, profile) if question else None
            radio_source[key] = "rules"
            if pick is None and question:
                hint = _resolve_profile_value({**group[0], "label": question}, profile)
                radio_source[key] = "profile"
                if not hint:
                    hint = (
                        self.memory_store.lookup_best(question, ats_scope=tenant_host)
                        or self.memory_store.lookup_best(question, ats_scope=ats_type)
                    )
                    radio_source[key] = "memory"
                if hint:
                    pick = match_option(labels, str(hint))
            radio_pick[key] = pick

        for field in fields:
            field_type = field.get("field_type", "")
            token = field["token"]
            if _is_bot_trap(field):
                continue  # never type into Workday's robot trap (not even from memory)
            if _is_current_job_end(field, profile):
                continue  # still working there: no end date
            locator = await _live_locator(root, token, field)
            if locator is None:
                # The page re-drew this box after an earlier answer (Greenhouse
                # re-renders the form once the resume is attached). The next
                # look-again pass picks it up; waiting 30s on it crashed the run.
                continue

            if field_type == "password":
                continue

            if field_type == "dropdown":
                if not field.get("value", "").strip():
                    hint = _resolve_profile_value(field, profile)
                    question = " ".join(
                        x for x in (field.get("section", ""), field.get("label", "")) if x
                    )
                    options = await self._dropdown_options(root, locator)
                    hint = expand_region(hint) if hint else hint
                    direct = match_option(options, str(hint)) if (hint and options) else None
                    chosen = answer_choice(question, options, profile) if options else None
                    if direct:
                        tries = [direct]
                    else:
                        # A search box only shows part of its list: search for the
                        # profile's own value before settling for a near option
                        # (NVIDIA Field of Study took "Applied Electronics").
                        searchable = await _is_text_input(locator)
                        typed = str(hint) if hint else None
                        tries = [typed, chosen] if searchable else [chosen, typed]
                        if re.search(r"how did you (first )?(hear|learn|find)|where did you (hear|find)|source", question, re.I):
                            # LinkedIn first (user's choice); a category list
                            # (Workday prompt) is searched for it by typing.
                            tries = list(SOURCE_PREFERENCE) if searchable else [chosen, *SOURCE_PREFERENCE]
                    done = False
                    for pick in dict.fromkeys(t for t in tries if t):
                        if await self._choose_dropdown(root, locator, pick):
                            done = True
                            break
                    if done:
                        filled_count += 1
                        training_data.log_field(
                            {**field, "question": question}, pick, tier=1,
                            source="profile" if pick in (direct, hint and str(hint)) else "rules",
                            options=options[:60],
                        )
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
                    try:
                        await locator.set_input_files(str(resume_path), timeout=8000)
                        filled_count += 1
                    except PlaywrightError as exc:
                        self._note(f"Couldn't attach the resume to '{field.get('label') or field.get('id')}': {str(exc).splitlines()[0]}")
                    continue
                if field.get("required") and not field.get("has_file"):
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
                source = radio_source.get(group_key, "rules")
            else:
                resolved = _resolve_profile_value(ask, profile)
                source = "profile"
            if not resolved and field_type != "radio" and ask.get("label"):
                resolved = self.memory_store.lookup_best(
                    ask["label"], ats_scope=tenant_host
                ) or self.memory_store.lookup_best(ask["label"], ats_scope=ats_type)
                source = "memory"
            if not resolved and field.get("tag") == "select" and ask.get("label"):
                resolved = answer_choice(
                    ask["label"],
                    [o.get("text", "") for o in field.get("options", []) if o.get("value")],
                    profile,
                )
                source = "rules"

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
                        did_fill = await _try(locator.select_option(value=option_val, timeout=8000))
                elif field_type == "checkbox":
                    if _norm(resolved) in {"yes", "true", "1", "checked"}:
                        did_fill = await _try(locator.check(timeout=8000))
                elif field_type == "radio":
                    if field.get("label", "") == resolved:
                        if await self._click_radio(locator):
                            did_fill = True
                            answered_groups.add(group_key)
                else:
                    did_fill = await _try(locator.fill(str(resolved), timeout=8000))

            if did_fill:
                filled_count += 1
                if field_type == "radio":
                    group = by_group.get(group_key) or [field]
                    training_data.log_field(
                        {**ask, "field_type": "radio"}, resolved, tier=1, source=source,
                        options=[g.get("label", "") for g in group],
                    )
                else:
                    training_data.log_field(
                        {**ask, "field_type": "select" if field.get("tag") == "select" else field_type},
                        resolved, tier=1, source=source,
                    )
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


_CHIPS_JS = """
(el) => {
  const box = el.closest('[data-automation-id="multiSelectContainer"]') || el.parentElement;
  return Array.from((box && box.querySelectorAll('[data-automation-id="selectedItem"]')) || [])
    .map(c => (c.innerText || c.textContent || '').replace(/\\s+/g, ' ').trim());
}
"""

_REMOVE_CHIPS_JS = """
(el, keep) => {
  const box = el.closest('[data-automation-id="multiSelectContainer"]') || el.parentElement;
  let removed = 0;
  for (const c of Array.from((box && box.querySelectorAll('[data-automation-id="selectedItem"]')) || [])) {
    const t = (c.innerText || c.textContent || '').replace(/\\s+/g, ' ').trim();
    if (keep.includes(t)) continue;
    const del = c.querySelector('[data-automation-id="DELETE_charm"], [aria-label*="delete" i], [aria-label*="remove" i], button, [role="button"]');
    if (del) { del.click(); removed++; }
  }
  return removed;
}
"""


async def _try(action: Any) -> bool:
    """Run one fill action; a box that went away or is covered is left for the
    next pass / the AI tiers instead of failing the whole run."""
    try:
        await action
        return True
    except PlaywrightError as exc:
        logger.info("Tier 1 action skipped: %s", str(exc).splitlines()[0])
        return False


async def _live_locator(root: Any, token: str, field: dict[str, Any]) -> Any | None:
    """The box tagged at inspect time, or the same box found by its id when the
    page re-drew it (the tag is gone). None when neither is on the page."""
    locator = root.locator(f'[data-wp-field-id="{token}"]')
    try:
        if await locator.count():
            return locator
        el_id = field.get("id") or ""
        if el_id:
            by_id = root.locator('[id="' + el_id.replace('"', '\\"') + '"]')
            if await by_id.count() == 1:
                return by_id
    except PlaywrightError:
        pass
    return None


async def _prompt_chips(locator: Any) -> list[str]:
    try:
        return list(await locator.evaluate(_CHIPS_JS) or [])
    except PlaywrightError:
        return []


async def _remove_new_chips(locator: Any, keep: list[str]) -> None:
    try:
        removed = await locator.evaluate(_REMOVE_CHIPS_JS, keep)
        if removed:
            logger.info("Removed %s wrong pick(s) from a search prompt", removed)
    except PlaywrightError:
        pass


async def _is_text_input(locator: Any) -> bool:
    try:
        return bool(await locator.evaluate("(el) => el.tagName === 'INPUT'"))
    except PlaywrightError:
        return False
