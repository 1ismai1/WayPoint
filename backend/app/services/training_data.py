"""Local training data for two future fine-tunes of the 8B model.

1. Field answering: every form field WayPoint fills (which tier, which answer),
   plus what the field held when you pressed Submitted (your correction, if any).
2. Grading: every AI grade with the job description it was given, plus your own
   grade when you set one.

Everything is append-only JSONL under backend/training_data/ (git-ignored: it
holds your answers and profile values). Nothing here ever leaves your PC.
"""

from __future__ import annotations

import contextvars
import json
import logging
import os
import re
import threading
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, Iterable

from app.config import BACKEND_DIR

logger = logging.getLogger(__name__)

FIELD_GOAL = 1000
GRADE_GOAL = 400
# A human correction / human grade counts this many times in training.
USER_WEIGHT = 3

_SKIP_TYPES = {"password", "hidden", "file"}
_lock = threading.Lock()

# Which job the current auto-fill task is working on. Set by the orchestrator;
# Tier 1 reads it so its fill code doesn't need a job_id argument everywhere.
_current_job: contextvars.ContextVar[dict[str, Any] | None] = contextvars.ContextVar(
    "waypoint_training_job", default=None
)


def data_dir() -> Path:
    return Path(os.environ.get("WAYPOINT_TRAINING_DIR") or BACKEND_DIR / "training_data")


def _enabled() -> bool:
    return os.environ.get("WAYPOINT_TRAINING_LOG", "1").strip().lower() not in {"0", "false", "no", "off"}


def _now() -> str:
    return datetime.now(timezone.utc).isoformat(timespec="seconds")


def _append(name: str, row: dict[str, Any]) -> None:
    if not _enabled():
        return
    try:
        folder = data_dir()
        folder.mkdir(parents=True, exist_ok=True)
        line = json.dumps(row, ensure_ascii=False)
        with _lock, open(folder / name, "a", encoding="utf-8") as fh:
            fh.write(line + "\n")
    except Exception as exc:  # noqa: BLE001 - logging must never break a fill or a grade
        logger.warning("Training log write failed (%s): %r", name, exc)


def read_jsonl(name: str) -> list[dict[str, Any]]:
    path = data_dir() / name
    if not path.is_file():
        return []
    rows: list[dict[str, Any]] = []
    with open(path, encoding="utf-8") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                rows.append(json.loads(line))
            except json.JSONDecodeError:
                continue
    return rows


# --------------------------------------------------------------------- fields


def set_current_job(job_id: int | None, ats: str | None = None, host: str | None = None) -> None:
    _current_job.set(None if job_id is None else {"job_id": job_id, "ats": ats or "", "host": host or ""})


def current_job() -> dict[str, Any] | None:
    return _current_job.get()


def _options(field: dict[str, Any]) -> list[str]:
    raw = field.get("options") or []
    out: list[str] = []
    for o in raw:
        text = o.get("text", "") if isinstance(o, dict) else str(o)
        text = " ".join(str(text).split())
        if text:
            out.append(text)
    return out[:60]


def log_field(
    field: dict[str, Any],
    answer: Any,
    *,
    tier: int | str,
    source: str,
    options: list[str] | None = None,
    model: str | None = None,
) -> None:
    """One field WayPoint filled. source: profile / memory / rules / llm."""
    job = current_job()
    field_type = str(field.get("field_type") or field.get("type") or "text")
    if field_type in _SKIP_TYPES or answer in (None, ""):
        return
    label = clean_label(field.get("label"))
    question = clean_label(field.get("question"))
    if not (label or question):
        return
    _append(
        "fields.jsonl",
        {
            "kind": "fill",
            "ts": _now(),
            "job_id": job and job["job_id"],
            "ats": job and job["ats"],
            "host": job and job["host"],
            "section": " ".join(str(field.get("section") or "").split()),
            "label": label,
            "question": question if question != label else "",
            "field_type": field_type,
            "required": bool(field.get("required")),
            "options": options if options is not None else _options(field),
            "answer": str(answer),
            "tier": tier,
            "source": source,
            "model": model or "",
        },
    )


_NOISE = re.compile(
    r"^(one or more results available|\d+ results? available|no results( found)?|loading\.*|searching\.*)\.?$",
    re.I,
)


def is_noise_answer(text: str) -> bool:
    """Not an answer: an icon-font glyph (SuccessFactors' empty dropdown caret)
    or a screen-reader status line a typeahead puts in the box."""
    real = [ch for ch in text or "" if not 0xE000 <= ord(ch) <= 0xF8FF]
    return not any(ch.isalnum() for ch in real) or bool(_NOISE.match((text or "").strip()))


def clean_label(text: Any) -> str:
    """'* Primary Phone' / 'First Name:' -> 'Primary Phone' / 'First Name'."""
    return re.sub(r"^[\s*]+|[\s*:]+$", "", " ".join(str(text or "").split()))


def _key(text: str) -> str:
    return clean_label(text).lower()


def log_final_answers(job_id: int, finals: Iterable[dict[str, Any]], how: str = "submitted") -> dict[str, int]:
    """What the form held when you said it was done. Compared with what WayPoint
    filled: a difference is your correction (the best training data there is)."""
    filled: dict[str, dict[str, Any]] = {}
    for row in read_jsonl("fields.jsonl"):
        if row.get("kind") == "fill" and row.get("job_id") == job_id:
            for k in (row.get("label"), row.get("question")):
                if k:
                    filled[_key(k)] = row  # later fill of the same field wins
    job = current_job() or {}
    counts = {"confirmed": 0, "corrected": 0, "human_only": 0}
    for f in finals:
        label = clean_label(f.get("label"))
        answer = str(f.get("answer") or "").strip()
        if not label or not answer or is_noise_answer(answer) or str(f.get("field_type") or "") in _SKIP_TYPES:
            continue
        ours = filled.get(_key(label))
        if ours is None and str(f.get("field_type")) == "checkbox" and answer.lower() == "no":
            continue  # a box nobody ticked says nothing
        if ours is None:
            status = "human_only"
        elif _key(ours.get("answer", "")) == _key(answer):
            status = "confirmed"
        else:
            status = "corrected"
        counts[status] += 1
        _append(
            "fields.jsonl",
            {
                "kind": "final",
                "ts": _now(),
                "job_id": job_id,
                "ats": (ours or {}).get("ats") or job.get("ats") or "",
                "host": (ours or {}).get("host") or job.get("host") or "",
                "label": label,
                "field_type": str(f.get("field_type") or (ours or {}).get("field_type") or "text"),
                "options": (ours or {}).get("options") or _options(f),
                "answer": answer,
                "waypoint_answer": (ours or {}).get("answer"),
                "waypoint_tier": (ours or {}).get("tier"),
                "status": status,
                "how": how,
            },
        )
    return counts


def field_examples() -> list[dict[str, Any]]:
    """One example per (job, field): your final answer beats WayPoint's."""
    by_key: dict[tuple[Any, str], dict[str, Any]] = {}
    finals: dict[tuple[Any, str], dict[str, Any]] = {}
    for row in read_jsonl("fields.jsonl"):
        k = (row.get("job_id"), _key(row.get("label") or row.get("question") or ""))
        if is_noise_answer(str(row.get("answer") or "")):
            continue  # junk read before this filter existed
        if row.get("kind") == "fill":
            by_key[k] = row
        elif row.get("kind") == "final":
            finals[k] = row
    out: list[dict[str, Any]] = []
    for k in list(by_key) + [k for k in finals if k not in by_key]:
        fill, final = by_key.get(k), finals.get(k)
        base = dict(fill or final)
        status = (final or {}).get("status") or "unreviewed"
        answer = (final or fill)["answer"]
        weight = USER_WEIGHT if status in ("corrected", "human_only") else (2 if status == "confirmed" else 1)
        out.append(
            {
                "job_id": base.get("job_id"),
                "ats": base.get("ats") or "",
                "section": base.get("section") or "",
                "label": base.get("label") or "",
                "question": base.get("question") or "",
                "field_type": base.get("field_type") or "text",
                "options": base.get("options") or [],
                "answer": answer,
                "source": (fill or {}).get("source") or "human",
                "tier": (fill or {}).get("tier"),
                "status": status,
                "weight": weight,
            }
        )
    return out


# --------------------------------------------------------------------- grades


def grader_name(gatekeeper: Any) -> str:
    client = getattr(gatekeeper, "llm_client", None)
    cls = type(client).__name__
    if "Gemini" in cls:
        return f"gemini:{getattr(client, 'model', '')}"
    settings = getattr(client, "settings", None)
    model = getattr(settings, "ollama_scoring_model", None) or getattr(settings, "ollama_reasoning_model", "")
    return f"local:{model or cls}"


def log_grade(
    job_id: int,
    title: str,
    company: str,
    description: str,
    result: Any,
    grader: str,
) -> None:
    """One AI grade, with exactly the description it was given."""
    if not (description or "").strip():
        return  # nothing to learn from
    if not (getattr(result, "rubric", None) or []):
        return  # a fixed rule decided (defense contractor, 12-month term): no model grade
    _append(
        "grades.jsonl",
        {
            "ts": _now(),
            "job_id": job_id,
            "title": title,
            "company": company,
            "description": description,
            "grader": grader,
            "fit_score": getattr(result, "fit_score", None),
            "decision": getattr(result, "decision", None),
            "term_months": getattr(result, "term_months", None),
            "reject_reason": getattr(result, "reject_reason", None),
            "rubric": getattr(result, "rubric", None) or [],
            "matched_keywords": getattr(result, "matched_keywords", None) or [],
            "missing_keywords": getattr(result, "missing_keywords", None) or [],
            "raw": getattr(result, "raw_model_output", None),
        },
    )


def grade_examples(jobs: Iterable[Any], include_local: bool = False) -> list[dict[str, Any]]:
    """Gemini grades (newest per job) + your grades from the database.

    Your grade replaces the AI score as the target and counts USER_WEIGHT times.
    Old local-8B grades are left out unless include_local (they were ~85 for all).
    """
    logged: dict[Any, dict[str, Any]] = {}
    for row in read_jsonl("grades.jsonl"):
        if not include_local and not str(row.get("grader", "")).startswith("gemini"):
            continue
        logged[row.get("job_id")] = row
    out: dict[Any, dict[str, Any]] = {}
    for job_id, row in logged.items():
        out[job_id] = {
            "job_id": job_id,
            "title": row.get("title"),
            "company": row.get("company"),
            "description": row.get("description"),
            "ai_score": row.get("fit_score"),
            "ai_rubric": row.get("rubric") or [],
            "ai_reject_reason": row.get("reject_reason"),
            "ai_raw": row.get("raw"),
            "grader": row.get("grader"),
            "user_score": None,
            "user_note": None,
            "target_score": row.get("fit_score"),
            "weight": 1,
        }
    for j in jobs:
        if getattr(j, "user_fit_score", None) is None or not (j.description or "").strip():
            continue
        ex = out.get(j.id) or {
            "job_id": j.id,
            "title": j.title,
            "company": j.company,
            "description": j.description,
            "ai_score": j.fit_score,
            "ai_rubric": [],
            "ai_reject_reason": j.dealbreaker_reason,
            "grader": "unknown",
        }
        ex.update(user_score=j.user_fit_score, user_note=j.user_grade_note, target_score=j.user_fit_score, weight=USER_WEIGHT)
        out[j.id] = ex
    return [e for e in out.values() if e.get("target_score") is not None]


# --------------------------------------------------------------------- status / export


def status(jobs: Iterable[Any]) -> dict[str, Any]:
    fields = field_examples()
    grades = grade_examples(list(jobs))
    corrected = sum(1 for f in fields if f["status"] in ("corrected", "human_only"))
    user_grades = sum(1 for g in grades if g["user_score"] is not None)
    return {
        "fields": {
            "examples": len(fields),
            "your_corrections": corrected,
            "confirmed": sum(1 for f in fields if f["status"] == "confirmed"),
            "goal": FIELD_GOAL,
            "percent": min(100, round(100 * len(fields) / FIELD_GOAL)),
        },
        "grades": {
            "examples": len(grades),
            "your_grades": user_grades,
            "goal": GRADE_GOAL,
            "percent": min(100, round(100 * len(grades) / GRADE_GOAL)),
        },
        "folder": str(data_dir()),
    }


def field_chat(example: dict[str, Any], profile_context: dict[str, Any]) -> list[dict[str, str]]:
    """One field as the exact Tier 2 prompt (llm_fill), so a tuned model drops in."""
    from app.services.auto_apply import llm_fill

    field = {
        "label": example["label"],
        "question": " - ".join(x for x in (example.get("section"), example.get("question") or example["label"]) if x),
        "field_type": example.get("field_type") or "text",
        "options": example.get("options") or [],
    }
    return [
        {"role": "system", "content": f"{llm_fill._SYSTEM}\n\nReturn a single valid JSON object matching this schema:\n{llm_fill._SCHEMA}"},
        {"role": "user", "content": llm_fill.build_prompt([field], profile_context, {}, [])},
        {"role": "assistant", "content": json.dumps({"answers": [{"i": 0, "answer": example["answer"]}]}, ensure_ascii=False)},
    ]


def grade_chat(example: dict[str, Any], profile_context: dict[str, Any]) -> list[dict[str, str]]:
    """One grade as the exact Gatekeeper prompt; your score replaces the AI's."""
    from app.services.gatekeeper import build_grade_prompt, grade_system_prompt

    target = dict(example.get("ai_raw") or {})
    if not target:
        target = {
            "term_months": "unknown",
            "reject_reason": example.get("ai_reject_reason"),
            "rubric": example.get("ai_rubric") or [],
            "matched_keywords": [],
            "missing_keywords": [],
        }
    target["fit_score"] = example["target_score"]
    if example.get("user_note"):
        target["notes"] = example["user_note"]
    return [
        {"role": "system", "content": grade_system_prompt()},
        {"role": "user", "content": build_grade_prompt(
            example.get("title") or "", example.get("company") or "", example.get("description") or "", profile_context
        )},
        {"role": "assistant", "content": json.dumps(target, ensure_ascii=False)},
    ]


def export(
    jobs: Iterable[Any], profile_context: dict[str, Any] | None = None, out_dir: Path | None = None
) -> dict[str, Any]:
    """Write the notebook's inputs to training_data/export/:

    fields_chat.jsonl / grades_chat.jsonl  ready-to-train chat rows (weighted by repeating)
    fields_examples.jsonl / grades_examples.jsonl  the plain rows, for checking by eye
    """
    out_dir = out_dir or data_dir() / "export"
    out_dir.mkdir(parents=True, exist_ok=True)
    ctx = profile_context or {}
    fields = field_examples()
    grades = grade_examples(list(jobs))

    def write(name: str, rows: Iterable[dict[str, Any]]) -> int:
        n = 0
        with open(out_dir / name, "w", encoding="utf-8") as fh:
            for r in rows:
                fh.write(json.dumps(r, ensure_ascii=False) + "\n")
                n += 1
        return n

    write("fields_examples.jsonl", fields)
    write("grades_examples.jsonl", grades)
    n_fields = write("fields_chat.jsonl", (
        {"messages": field_chat(f, ctx), "weight": f["weight"]}
        for f in fields for _ in range(f["weight"])
    ))
    n_grades = write("grades_chat.jsonl", (
        {"messages": grade_chat(g, ctx), "weight": g["weight"]}
        for g in grades for _ in range(g["weight"])
    ))
    return {
        "fields": len(fields),
        "grades": len(grades),
        "fields_chat_rows": n_fields,
        "grades_chat_rows": n_grades,
        "folder": str(out_dir),
    }
