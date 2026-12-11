"""Learn from the human: read answers they typed into the form."""

from __future__ import annotations

import logging
from typing import Any, Callable

from playwright.async_api import Error as PlaywrightError
from playwright.async_api import Frame, Page, async_playwright

from app.db.models import LearnedAnswer
from app.services.training_data import is_noise_answer as _is_noise
from app.services.auto_apply.tier1.page_inspect import _INSPECT_CONTROLS_JS
from app.services.memory_store import MemoryStore
from app.services.auto_apply.frames import readable_frames

logger = logging.getLogger(__name__)


def answered_field(field: dict[str, Any]) -> dict[str, Any] | None:
    """A form control's current answer, or None (empty, password, hidden, file).

    label/answer are the training-log view (a radio is its question + the
    picked option); raw_label/raw_answer are what the answer memory stores.
    """
    field_type = field.get("field_type", "")
    if field_type in ("password", "hidden", "file"):
        return None
    label = (field.get("label") or "").strip()
    if not label:
        return None
    if field.get("tag") == "select":
        raw_val = (field.get("value") or "").strip()
        if not raw_val:
            return None
        answer = (field.get("selected_text") or raw_val).strip()
    elif field_type == "radio":
        if not field.get("checked"):
            return None
        answer = (field.get("value") or "Yes").strip()
    elif field_type == "checkbox":
        # "No" too, so un-ticking a box WayPoint ticked counts as a correction.
        answer = "Yes" if field.get("checked") else "No"
    else:
        answer = (field.get("value") or "").strip()
    if not answer or _is_noise(answer):
        return None
    by_question = field_type == "radio" and bool(field.get("question"))
    return {
        "label": field.get("question") if by_question else label,
        "field_type": "select" if field.get("tag") == "select" else field_type,
        "answer": label if by_question else answer,
        "raw_label": label,
        "raw_answer": answer,
    }


async def capture_user_interventions(
    cdp_url: str,
    job_url_prefix: str,
    memory_store: MemoryStore,
    ats_scope: str,
    on_field: Callable[[dict[str, Any]], None] | None = None,
    page_url: str | None = None,
) -> list[LearnedAnswer]:
    """Read manually entered/changed visible form answers via CDP; return [] if tab closed.

    on_field gets every answered field ({label, field_type, answer}), changed or
    not: the training log compares them with what WayPoint filled.
    """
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

                if target_page is None and page_url:
                    # The form moved off the job URL (Workday /apply, another site).
                    from app.services.auto_apply.page_picker import pick_work_page_sync

                    target_page = pick_work_page_sync(
                        [pg for ctx in browser.contexts for pg in ctx.pages], page_url
                    )
                if target_page is None:
                    return []

                roots: list[Page | Frame] = [target_page]
                for frame in readable_frames(target_page):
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
                        seen = answered_field(field)
                        if seen is None:
                            continue
                        label, answer = seen["raw_label"], seen["raw_answer"]
                        field_type = field.get("field_type", "")
                        if on_field is not None:
                            on_field({k: seen[k] for k in ("label", "field_type", "answer")})
                        if field_type == "checkbox" and answer == "No":
                            continue  # answer memory only learns ticked boxes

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
