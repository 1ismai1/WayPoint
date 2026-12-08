from __future__ import annotations

from typing import Any

import asyncio
import logging

from fastapi import APIRouter, Request
from pydantic import BaseModel

from app.services.daemon.worker import (
    count_unscored_jobs,
    ensure_daemon_state,
    format_daemon_meta,
    parse_daemon_meta,
    run_autopilot_cycle,
)

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/daemon", tags=["daemon"])


class DaemonToggleRequest(BaseModel):
    """Toggle switches for autopilot scheduling, Live vs AFK mode, and JobSpy."""

    autopilot_enabled: bool | None = None
    live_mode: bool | None = None
    jobspy_enabled: bool | None = None


def _serialize_daemon_status(request: Request) -> dict[str, Any]:
    db_session_factory = request.app.state.db_session_factory
    scheduler = getattr(request.app.state, "scheduler", None)

    with db_session_factory() as session:
        state = ensure_daemon_state(session)
        status_msg, jobspy_enabled = parse_daemon_meta(state.status_message)
        payload: dict[str, Any] = {
            "autopilot_enabled": bool(state.enabled),
            "live_mode": state.mode == "live",
            "mode": state.mode,
            "jobspy_enabled": jobspy_enabled,
            "last_scout_at": state.last_scout_at.isoformat() if state.last_scout_at else None,
            "current_job_id": state.current_job_id,
            "status_message": status_msg,
            "scheduler_running": bool(scheduler and scheduler.running),
            "next_run_at": None,
            "updated_at": state.updated_at.isoformat() if state.updated_at else None,
        }

    lock = getattr(request.app.state, "autopilot_lock", None)
    payload["scan_running"] = bool(lock is not None and lock.locked())
    payload["unscored_count"] = count_unscored_jobs(request.app.state.db_session_factory)
    payload["last_scan_result"] = getattr(request.app.state, "last_scan_result", None)
    payload["last_scan_error"] = getattr(request.app.state, "last_scan_error", None)
    grade_task = getattr(request.app.state, "grade_task", None)
    payload["grade_running"] = bool(grade_task is not None and not grade_task.done())
    dates_task = getattr(request.app.state, "dates_task", None)
    payload["dates_running"] = bool(dates_task is not None and not dates_task.done())
    payload["last_dates_result"] = getattr(request.app.state, "last_dates_result", None)
    payload["last_grade_result"] = getattr(request.app.state, "last_grade_result", None)
    payload["last_grade_error"] = getattr(request.app.state, "last_grade_error", None)

    if scheduler is not None:
        job = scheduler.get_job("autopilot_scout_cycle")
        if job is not None and getattr(job, "next_run_time", None) is not None:
            payload["next_run_at"] = job.next_run_time.isoformat()

    return payload


@router.get("/status")
def get_daemon_status(request: Request) -> dict[str, Any]:
    """Return current autopilot daemon state, mode, JobSpy toggle, and scheduler info."""
    return _serialize_daemon_status(request)


@router.post("/toggle")
def toggle_daemon(request: Request, payload: DaemonToggleRequest) -> dict[str, Any]:
    """Persist autopilot_enabled, live_mode, and jobspy_enabled in DaemonState."""
    db_session_factory = request.app.state.db_session_factory
    with db_session_factory() as session:
        state = ensure_daemon_state(session)
        current_msg, current_jobspy = parse_daemon_meta(state.status_message)

        if payload.autopilot_enabled is not None:
            state.enabled = payload.autopilot_enabled
        if payload.live_mode is not None:
            state.mode = "live" if payload.live_mode else "afk"

        next_jobspy = (
            payload.jobspy_enabled if payload.jobspy_enabled is not None else current_jobspy
        )
        state.status_message = format_daemon_meta(current_msg or "Idle", next_jobspy)
        session.commit()

    return _serialize_daemon_status(request)


async def _run_cycle_now(app_state: Any) -> dict[str, Any]:
    result = await run_autopilot_cycle(
        db_session_factory=app_state.db_session_factory,
        scout_service=app_state.scout_service,
        worker=app_state.worker,
        autopilot_lock=app_state.autopilot_lock,
        require_enabled=False,
    )
    assert result is not None
    return result


@router.post("/scan-now")
async def scan_now(request: Request, wait: bool = False) -> dict[str, Any]:
    """Trigger an immediate Scout cycle followed by a VRAM-batched Worker cycle.

    A full cycle (career-ops boards + JobSpy searches + LLM scoring of every new
    job) takes far longer than a browser request should wait, so by default it
    runs in the background and the UI polls GET /status (scan_running,
    last_scan_result). Pass ?wait=true to block until it finishes.
    """
    if wait:
        return await _run_cycle_now(request.app.state)

    app_state = request.app.state
    running: asyncio.Task | None = getattr(app_state, "scan_task", None)
    if (running is not None and not running.done()) or app_state.autopilot_lock.locked():
        return {"started": False, "scan_running": True}

    async def _background() -> None:
        app_state.last_scan_error = None
        try:
            app_state.last_scan_result = await _run_cycle_now(app_state)
        except Exception as exc:  # noqa: BLE001
            logger.exception("Background scan failed")
            app_state.last_scan_error = str(exc)

    app_state.scan_task = asyncio.create_task(_background())
    await asyncio.sleep(0)  # let the task take the autopilot lock
    return {"started": True, "scan_running": True}


@router.post("/grade")
async def grade_batch(request: Request, count: int = 10) -> dict[str, Any]:
    """AI-grade the next `count` jobs that have no score yet, in the background.

    Shares the scan lock, so grading never runs at the same time as a scan
    (one model in VRAM at a time). Poll GET /status (grade_running,
    last_grade_result).
    """
    count = max(1, min(int(count), 50))
    app_state = request.app.state
    running: asyncio.Task | None = getattr(app_state, "grade_task", None)
    if (running is not None and not running.done()) or app_state.autopilot_lock.locked():
        return {"started": False, "busy": True}

    async def _background() -> None:
        app_state.last_grade_error = None
        try:
            async with app_state.autopilot_lock:
                app_state.last_grade_result = await app_state.worker._run_qwen4_scoring_batch(
                    limit=count
                )
        except Exception as exc:  # noqa: BLE001
            logger.exception("Grade batch failed")
            app_state.last_grade_error = str(exc)

    app_state.grade_task = asyncio.create_task(_background())
    await asyncio.sleep(0)
    return {"started": True, "busy": True, "count": count}


@router.post("/regrade/{job_id}")
async def regrade_job(request: Request, job_id: int) -> dict[str, Any]:
    """Re-run the AI grade for one job in the background (shares the scan lock; STOP cancels it)."""
    app_state = request.app.state
    running: asyncio.Task | None = getattr(app_state, "grade_task", None)
    if (running is not None and not running.done()) or app_state.autopilot_lock.locked():
        return {"started": False, "busy": True}

    async def _background() -> None:
        app_state.last_grade_error = None
        try:
            async with app_state.autopilot_lock:
                app_state.last_grade_result = await app_state.worker.regrade_job(job_id)
        except Exception as exc:  # noqa: BLE001
            logger.exception("Re-grade failed")
            app_state.last_grade_error = str(exc)

    app_state.grade_task = asyncio.create_task(_background())
    await asyncio.sleep(0)
    return {"started": True, "busy": True}


@router.post("/backfill-dates")
async def backfill_dates(request: Request, limit: int = 500) -> dict[str, Any]:
    """Find posting dates for open jobs that have none, in the background (no AI).

    Poll GET /status (dates_running, last_dates_result). STOP cancels it.
    """
    app_state = request.app.state
    running: asyncio.Task | None = getattr(app_state, "dates_task", None)
    if running is not None and not running.done():
        return {"started": False, "busy": True}

    async def _background() -> None:
        try:
            app_state.last_dates_result = await app_state.worker.backfill_posted_dates(
                limit=max(1, min(int(limit), 2000))
            )
        except Exception as exc:  # noqa: BLE001
            logger.exception("Posted-date backfill failed")
            app_state.last_dates_result = {"error": str(exc)}

    app_state.dates_task = asyncio.create_task(_background())
    await asyncio.sleep(0)
    return {"started": True}


@router.post("/stop")
async def stop_everything(request: Request) -> dict[str, Any]:
    """Stop button: cancel any running auto-fill, scan, grading or autopilot cycle.

    Jobs mid-fill go back to Ready for Review; the browser stays open.
    """
    app_state = request.app.state
    stopped: list[str] = []
    orchestrator = getattr(app_state, "orchestrator", None)
    if orchestrator is not None and hasattr(orchestrator, "stop_all"):
        stopped += [f"fill:{job_id}" for job_id in orchestrator.stop_all()]
    for name in ("scan_task", "grade_task", "autopilot_task", "dates_task"):
        task: asyncio.Task | None = getattr(app_state, name, None)
        if task is not None and not task.done():
            task.cancel()
            stopped.append(name.removesuffix("_task"))
    if "scan" in stopped:
        app_state.last_scan_error = "Stopped by you"
    if "grade" in stopped:
        app_state.last_grade_error = "Stopped by you"
    await asyncio.sleep(0)
    return {"stopped": stopped}
