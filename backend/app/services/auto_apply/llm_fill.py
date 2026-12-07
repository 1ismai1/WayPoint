"""Tier 2/3 form filling without a browser agent: the model only *picks* answers.

Local models can't reliably drive browser-use 1.0 (it writes Python each step:
the 8B answers in prose, the 35B loops). So the model gets the unanswered
questions with their exact options and returns one answer per question as
JSON; Playwright (Tier1PlaywrightFiller.apply_answers) does the clicking.
"""

from __future__ import annotations

import json
import logging
from typing import Any

from app.services.auto_apply.choice_answers import match_option
from app.services.auto_apply.tier2_browser_use import sanitize_for_llm

logger = logging.getLogger(__name__)

_SYSTEM = (
    "You fill in a job application for the candidate. For each numbered question, give the "
    "answer the candidate would give, using ONLY the candidate profile, learned answers and "
    "drafted answers. When options are listed, answer with one option copied exactly. When "
    "you can't tell, use null. Never invent credentials, IDs or personal data that isn't given."
)
_SCHEMA = '{"answers": [{"i": <question number>, "answer": "<exact option or short text>" | null}]}'


def _question(field: dict[str, Any]) -> str:
    return str(field.get("question") or field.get("label") or field.get("name") or "").strip()


def build_prompt(
    fields: list[dict[str, Any]],
    profile_context: dict[str, Any],
    learned: dict[str, str],
    drafted: list[dict[str, Any]],
) -> str:
    items = []
    for i, f in enumerate(fields):
        item: dict[str, Any] = {"i": i, "question": _question(f), "type": f.get("field_type", "text")}
        if f.get("options"):
            item["options"] = f["options"]
        if f.get("suggested_answer"):
            item["hint"] = f["suggested_answer"]
        items.append(item)
    return (
        f"Questions:\n{json.dumps(items, ensure_ascii=False, indent=1)}\n\n"
        f"Candidate profile:\n{json.dumps(sanitize_for_llm(profile_context), ensure_ascii=False)}\n\n"
        f"Learned answers:\n{json.dumps(sanitize_for_llm(learned), ensure_ascii=False)}\n\n"
        f"Drafted answers:\n{json.dumps(sanitize_for_llm(drafted), ensure_ascii=False)[:4000]}"
    )


def validate(fields: list[dict[str, Any]], raw: dict[str, Any]) -> dict[int, str]:
    """Keep only usable answers: an exact/fuzzy option for choice fields, short text otherwise."""
    out: dict[int, str] = {}
    for entry in raw.get("answers") or []:
        if not isinstance(entry, dict):
            continue
        try:
            i = int(entry.get("i"))
        except (TypeError, ValueError):
            continue
        ans = entry.get("answer")
        if i < 0 or i >= len(fields) or ans is None or not str(ans).strip():
            continue
        ans = str(ans).strip()
        options = fields[i].get("options") or []
        if options:
            hit = match_option(options, ans)
            if hit is None:
                continue
            ans = hit
        elif len(ans) > 400 or fields[i].get("field_type") == "file":
            continue
        out[i] = ans
    return out


async def pick_answers(
    client: Any,
    model: str,
    fields: list[dict[str, Any]],
    profile_context: dict[str, Any],
    learned: dict[str, str],
    drafted: list[dict[str, Any]],
) -> dict[int, str]:
    """{field index: answer} the model is sure of. Empty on any model error."""
    if not fields:
        return {}
    try:
        raw = await client.chat_json(
            prompt=build_prompt(fields, profile_context, learned, drafted),
            system=_SYSTEM,
            model=model,
            schema_hint=_SCHEMA,
        )
    except Exception as exc:  # noqa: BLE001 - next tier / human takes over
        logger.warning("Answer picking with %s failed: %r", model, exc)
        return {}
    return validate(fields, raw if isinstance(raw, dict) else {})
