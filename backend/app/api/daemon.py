from __future__ import annotations

from typing import Any

from fastapi import APIRouter, Request
from pydantic import BaseModel

from app.services.daemon.worker import (
    ensure_daemon_state,
    format_daemon_meta,
    parse_daemon_meta,
    run_autopilot_cycle,
)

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


@router.post("/scan-now")
async def scan_now(request: Request) -> dict[str, Any]:
    """Trigger an immediate Scout cycle followed by a VRAM-batched Worker cycle."""
    result = await run_autopilot_cycle(
        db_session_factory=request.app.state.db_session_factory,
        scout_service=request.app.state.scout_service,
        worker=request.app.state.worker,
        autopilot_lock=request.app.state.autopilot_lock,
        require_enabled=False,
    )
    assert result is not None
    return result
