"""Learn from the human: read answers they typed into the form."""

from __future__ import annotations

import logging
from typing import Any, Callable

from playwright.async_api import Error as PlaywrightError
from playwright.async_api import Frame, Page, async_playwright

from app.db.models import LearnedAnswer
from app.services.auto_apply.tier1.page_inspect import _INSPECT_CONTROLS_JS
from app.services.memory_store import MemoryStore

logger = logging.getLogger(__name__)


async def capture_user_interventions(
    cdp_url: str,
    job_url_prefix: str,
    memory_store: MemoryStore,
    ats_scope: str,
    on_field: Callable[[dict[str, Any]], None] | None = None,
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

                        if on_field is not None:
                            on_field({
                                "label": field.get("question") if field_type == "radio" and field.get("question") else label,
                                "field_type": "select" if field.get("tag") == "select" else field_type,
                                "answer": field.get("label") if field_type == "radio" and field.get("question") else answer,
                            })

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
