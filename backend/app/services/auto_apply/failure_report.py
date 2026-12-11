"""Failure reports: a snapshot of the open form when a fill goes wrong.

Saved under backend/failure_reports/<job_id>_<timestamp>/ (git-ignored, holds
personal data): screenshot.png (full page), page.html, fields.json (every
control the filler sees, with its current value), report.json (job, URL, ATS,
reason, Tier 1 notes, remaining fields) and trace.txt (the live trace).
INDEX.md lists one line per report so "Marvell failed" can be looked up.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
from datetime import datetime
from pathlib import Path
from typing import Any

from playwright.async_api import Error as PlaywrightError
from playwright.async_api import async_playwright

from app.services.auto_apply.page_picker import pick_work_page
from app.services.auto_apply.tier1.page_inspect import _INSPECT_CONTROLS_JS
from app.services.auto_apply.frames import readable_frames

logger = logging.getLogger(__name__)

REPORTS_DIR = Path(__file__).resolve().parents[3] / "failure_reports"


def _slug(text: str, limit: int = 40) -> str:
    return re.sub(r"[^A-Za-z0-9]+", "-", text or "").strip("-")[:limit] or "job"


_PW_INPUT_RE = re.compile(r"<input\b[^>]*\btype=[\"']?password[^>]*>", re.I)
_VALUE_ATTR_RE = re.compile(r"\svalue=(\"[^\"]*\"|'[^']*'|[^\s>]+)", re.I)


def _hide_password_values(html: str) -> str:
    """page.html kept a just-generated account password in the password box's
    value (not yet in the saved-login list that _redact knows)."""
    return _PW_INPUT_RE.sub(lambda m: _VALUE_ATTR_RE.sub("", m.group(0)), html)


def _redact(text: str, secrets: list[str]) -> str:
    for secret in secrets:
        if secret and len(secret) >= 4:
            text = text.replace(secret, "[redacted]")
    return text


async def _snapshot_page(
    cdp_url: str,
    page_url: str | None,
    out: Path,
    job_url: str | None = None,
    last_target_id: str | None = None,
) -> dict[str, Any]:
    """Screenshot + HTML + inspected fields of the form's tab. Never clicks anything."""
    info: dict[str, Any] = {"page_found": False}
    async with async_playwright() as p:
        browser = await p.chromium.connect_over_cdp(cdp_url)
        try:
            pages = [pg for ctx in browser.contexts for pg in ctx.pages]
            # Same ranking Resume uses: the tab the run last worked in, then its
            # last URL, then a tab with form fields, then the job's own site.
            page = await pick_work_page(
                pages, job_url=job_url, last_url=page_url, last_target_id=last_target_id
            )
            if page is None:
                return info
            info.update(page_found=True, page_url=page.url)
            try:
                info["page_title"] = await page.title()
            except PlaywrightError:
                pass
            try:
                await page.screenshot(path=str(out / "screenshot.png"), full_page=True, timeout=15000)
            except PlaywrightError as exc:
                info["screenshot_error"] = repr(exc)
            frames: list[dict[str, Any]] = []
            html_parts: list[str] = []
            for i, frame in enumerate(readable_frames(page)):
                try:
                    items = await asyncio.wait_for(frame.evaluate(_INSPECT_CONTROLS_JS), 5)
                except (PlaywrightError, asyncio.TimeoutError):
                    items = []
                for item in items or []:
                    if item.get("field_type") == "password":
                        item["value"] = "[hidden]" if item.get("value") else ""
                if items or i == 0:
                    frames.append({"frame_url": frame.url, "fields": items or []})
                try:
                    html = await frame.content()
                except PlaywrightError:
                    continue
                html_parts.append(f"<!-- frame {i}: {frame.url} -->\n{html}")
            info["frames"] = frames
            info["html"] = "\n\n".join(html_parts)
        finally:
            await browser.close()
    return info


async def write_failure_report(
    *,
    cdp_url: str | None,
    page_url: str | None,
    job: dict[str, Any],
    reason: str,
    stage: str,
    trace: list[dict[str, Any]],
    tier1: dict[str, Any] | None = None,
    user_note: str = "",
    secrets: list[str] | None = None,
    reports_dir: Path | None = None,
    last_target_id: str | None = None,
) -> Path:
    """Write one report folder and return its path. Snapshot errors are
    recorded in report.json, never raised."""
    secrets = [s for s in (secrets or []) if s]
    base = reports_dir or REPORTS_DIR
    stamp = datetime.now().strftime("%Y%m%d-%H%M%S")
    out = base / f"{job.get('id', 'x')}_{stamp}_{_slug(str(job.get('company', '')))}"
    out.mkdir(parents=True, exist_ok=True)

    snap: dict[str, Any] = {}
    if cdp_url:
        try:
            snap = await _snapshot_page(
                cdp_url, page_url, out,
                job_url=str(job.get("url") or "") or None,
                last_target_id=last_target_id,
            )
        except Exception as exc:  # noqa: BLE001 - a report without a snapshot still helps
            snap = {"snapshot_error": repr(exc)}
    html = snap.pop("html", "")
    if html:
        (out / "page.html").write_text(
            _redact(_hide_password_values(html), secrets), encoding="utf-8"
        )
    frames = snap.pop("frames", None)
    if frames is not None:
        (out / "fields.json").write_text(
            _redact(json.dumps(frames, indent=1, ensure_ascii=False), secrets), encoding="utf-8"
        )

    report = {
        "job": job,
        "stage": stage,
        "reason": reason,
        "user_note": user_note,
        "created_at": datetime.now().isoformat(timespec="seconds"),
        "page_url_expected": page_url,
        "snapshot": snap,
        "tier1": tier1 or {},
    }
    (out / "report.json").write_text(
        _redact(json.dumps(report, indent=1, ensure_ascii=False, default=str), secrets),
        encoding="utf-8",
    )
    lines = [
        f"{e.get('timestamp', '')} [{e.get('stage', '')}] {e.get('message', '')}"
        for e in trace
    ]
    (out / "trace.txt").write_text(_redact("\n".join(lines) + "\n", secrets), encoding="utf-8")

    index = base / "INDEX.md"
    line = (
        f"- {report['created_at']} | job {job.get('id')} | {job.get('company', '')} — "
        f"{job.get('title', '')} | {job.get('ats_type', '')} | {stage}: {reason[:120]} | {out.name}\n"
    )
    with index.open("a", encoding="utf-8") as fh:
        fh.write(_redact(line, secrets))
    logger.info("Failure report for job %s saved to %s", job.get("id"), out)
    return out
