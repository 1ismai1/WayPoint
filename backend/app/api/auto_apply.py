from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from datetime import datetime, timezone
from typing import Any
from urllib.parse import urlparse

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import StreamingResponse
from pydantic import BaseModel
from sqlalchemy import select

from app.api.jobs import serialize_job
from app.db.models import Job, JobStatus
from app.services.ats_detector import detect_ats
from app.services import training_data
from app.services.auto_apply import AutoApplyOrchestrator, capture_user_interventions
from app.services.career_ops_bridge import CareerOpsBridge
from app.services.memory_store import MemoryStore

router = APIRouter(prefix="/api/auto-apply", tags=["auto-apply"])


def _page_url_kw(orchestrator: Any, job_id: int) -> dict[str, Any]:
    """The tab the fill ended in, for when the form left the job URL."""
    last = getattr(orchestrator, "last_tab", {}) or {}
    url = (last.get(job_id) or (None, None))[1]
    return {"page_url": url} if url else {}

# "I applied manually": the human applied outside WayPoint (Easy Apply, a site
# it can't fill, or a job the grader rejected). Only via this explicit action.
_MANUAL_SUBMIT_FROM = {
    JobStatus.SCOUTED.value,
    JobStatus.READY_FOR_REVIEW.value,
    JobStatus.NEEDS_HUMAN_AUTH.value,
    JobStatus.SKIPPED.value,
    JobStatus.REJECTED.value,
}


# Statuses the Run button may start a fresh fill from.
_RUN_FROM = {
    JobStatus.SCOUTED.value,
    JobStatus.NEEDS_HUMAN_AUTH.value,
    JobStatus.AWAITING_SUBMIT.value,
    JobStatus.SKIPPED.value,
    JobStatus.REJECTED.value,
}


class ScreeningAnswersRequest(BaseModel):
    answers: list[dict[str, Any]]


@router.post("/{job_id}/answers")
async def update_answers(request: Request, job_id: int, payload: ScreeningAnswersRequest) -> dict:
    """Write edited screening answers into the open application form (never submits)."""
    orchestrator: AutoApplyOrchestrator = request.app.state.orchestrator
    try:
        applied = await orchestrator.update_screening_answers(
            job_id, request.app.state.db_session_factory, payload.answers
        )
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except RuntimeError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    with request.app.state.db_session_factory() as session:
        job = serialize_job(session.get(Job, job_id))
    missing = [a.get("question") for a in payload.answers if a.get("question") not in applied]
    return {"job": job, "applied": applied, "not_found": missing}


@router.get("/events")
async def stream_auto_apply_events(request: Request) -> StreamingResponse:
    """Stream real-time secret-redacted auto-apply events over SSE."""
    orchestrator: AutoApplyOrchestrator = request.app.state.orchestrator

    async def _event_stream() -> AsyncIterator[str]:
        stream = orchestrator.subscribe_events()
        try:
            async for event in stream:
                yield f"data: {json.dumps(event)}\n\n"
        except asyncio.CancelledError:
            pass
        finally:
            await stream.aclose()

    return StreamingResponse(
        _event_stream(),
        media_type="text/event-stream",
        headers={
            "Cache-Control": "no-cache",
            "Connection": "keep-alive",
        },
    )


def _stopped_message(exc: Exception) -> str:
    """One readable line for the UI instead of a bare "Request failed (500)"."""
    first = (str(exc).strip().splitlines() or [type(exc).__name__])[0]
    return f"Auto-fill stopped part way: {first[:200]} (see the live trace; a failure report was saved)."


@router.post("/{job_id}")
async def start_auto_apply(request: Request, job_id: int) -> dict:
    """Start Tier 1 + optional Tier 2 auto-apply execution for a READY_FOR_REVIEW job."""
    db_session_factory = request.app.state.db_session_factory
    orchestrator: AutoApplyOrchestrator = request.app.state.orchestrator

    with db_session_factory() as session:
        job = session.get(Job, job_id)
        if job is None:
            raise HTTPException(status_code=404, detail=f"Job {job_id} not found")
        # Pressing Run is the human's explicit go-ahead: start from wherever the
        # job is (not staged yet, paused, skipped, filled before, rejected).
        if job.status == JobStatus.FILLING.value:
            if orchestrator.is_running(job_id):
                raise HTTPException(
                    status_code=409,
                    detail="Auto-fill is already running for this job. Wait for it to finish.",
                )
            job.status = JobStatus.READY_FOR_REVIEW.value  # stale: a previous run died
        elif job.status in _RUN_FROM:
            job.status = JobStatus.READY_FOR_REVIEW.value
        elif job.status != JobStatus.READY_FOR_REVIEW.value:
            raise HTTPException(
                status_code=409,
                detail=f"This job is marked {job.status.replace('_', ' ').lower()}, "
                "so there is nothing to fill.",
            )
        session.commit()

    try:
        await orchestrator.run_job(job_id, db_session_factory)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except HTTPException:
        raise
    except Exception as exc:  # noqa: BLE001  (the trace + failure report have the details)
        raise HTTPException(status_code=500, detail=_stopped_message(exc)) from exc

    with db_session_factory() as session:
        updated = session.get(Job, job_id)
        if updated is None:
            raise HTTPException(status_code=404, detail=f"Job {job_id} not found")
        return serialize_job(updated)


@router.post("/{job_id}/resume")
async def resume_auto_apply(request: Request, job_id: int) -> dict:
    """Resume a NEEDS_HUMAN_AUTH job after user OTP/CAPTCHA/login completion."""
    db_session_factory = request.app.state.db_session_factory
    orchestrator: AutoApplyOrchestrator = request.app.state.orchestrator

    with db_session_factory() as session:
        job = session.get(Job, job_id)
        if job is None:
            raise HTTPException(status_code=404, detail=f"Job {job_id} not found")

    try:
        await orchestrator.resume_job(job_id, db_session_factory)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc
    except HTTPException:
        raise
    except Exception as exc:  # noqa: BLE001  (the trace + failure report have the details)
        raise HTTPException(status_code=500, detail=_stopped_message(exc)) from exc

    with db_session_factory() as session:
        updated = session.get(Job, job_id)
        if updated is None:
            raise HTTPException(status_code=404, detail=f"Job {job_id} not found")
        return serialize_job(updated)


class FailureReportRequest(BaseModel):
    note: str = ""


@router.post("/{job_id}/failure-report")
async def report_failure(request: Request, job_id: int, payload: FailureReportRequest) -> dict:
    """"Report failure" button: save a snapshot of the open form + trace to
    backend/failure_reports/ (git-ignored) so the problem can be fixed later."""
    db_session_factory = request.app.state.db_session_factory
    orchestrator: AutoApplyOrchestrator = request.app.state.orchestrator
    with db_session_factory() as session:
        job = session.get(Job, job_id)
        if job is None:
            raise HTTPException(status_code=404, detail=f"Job {job_id} not found")
        info = {
            "id": job.id, "company": job.company, "title": job.title, "url": job.url,
            "ats_type": job.ats_type, "location": job.location,
            "status": getattr(job.status, "value", job.status),
        }
    note = payload.note.strip()
    path = await orchestrator.write_report(
        job_id, stage="user_report", reason=note or "Reported by you", user_note=note, job=info
    )
    return {"ok": True, "folder": path.name}


@router.post("/{job_id}/mark-submitted")
async def mark_job_submitted(request: Request, job_id: int) -> dict:
    """Capture user DOM edits into SQLite memory, mark SUBMITTED, and export ledger."""
    db_session_factory = request.app.state.db_session_factory
    orchestrator: AutoApplyOrchestrator = request.app.state.orchestrator
    memory_store: MemoryStore = request.app.state.memory_store
    bridge: CareerOpsBridge = request.app.state.career_ops_bridge

    with db_session_factory() as session:
        job = session.get(Job, job_id)
        if job is None:
            raise HTTPException(status_code=404, detail=f"Job {job_id} not found")
        # AWAITING_SUBMIT: WayPoint filled the form, so learn from the human's edits.
        # Other statuses: the human applied on their own ("I applied manually").
        filled_by_waypoint = job.status == JobStatus.AWAITING_SUBMIT.value
        if not filled_by_waypoint and job.status not in _MANUAL_SUBMIT_FROM:
            raise HTTPException(
                status_code=409,
                detail=f"Job {job_id} can't be marked submitted from {job.status}",
            )
        job_url = job.url
        ats_type = job.ats_type or detect_ats(job.url)

    captured: list = []
    finals: list[dict] = []
    stop_watch = getattr(orchestrator, "stop_edit_watch", None)
    if callable(stop_watch):
        await stop_watch(job_id)  # saves the step that's open now
    if filled_by_waypoint:
        tenant_host = (urlparse(job_url).hostname or "").lower()
        ats_scope = ats_type if ats_type != "generic" else (tenant_host or "*")
        captured = await capture_user_interventions(
            cdp_url=orchestrator.browser_manager.cdp_url,
            job_url_prefix=job_url,
            memory_store=memory_store,
            ats_scope=ats_scope,
            on_field=finals.append,
            **_page_url_kw(orchestrator, job_id),
        )
        training_data.log_final_answers(job_id, finals, how="submitted")

    with db_session_factory() as session:
        job = session.get(Job, job_id)
        if job is None:
            raise HTTPException(status_code=404, detail=f"Job {job_id} not found")
        if filled_by_waypoint:
            try:
                job.transition_to(JobStatus.SUBMITTED)
            except ValueError as exc:
                raise HTTPException(status_code=409, detail=str(exc)) from exc
        elif job.status in _MANUAL_SUBMIT_FROM:
            # Explicit human action, outside the automation state machine.
            job.status = JobStatus.SUBMITTED.value
            job.updated_at = datetime.now(timezone.utc)
        else:
            raise HTTPException(
                status_code=409,
                detail=f"Job {job_id} can't be marked submitted from {job.status}",
            )
        session.commit()
        session.refresh(job)

        all_jobs = list(session.scalars(select(Job)).all())
        ledger_path = bridge.export_applications_ledger(all_jobs)
        serialized = serialize_job(job)

    return {
        "job": serialized,
        "captured_answers_count": len(captured),
        "ledger_path": str(ledger_path),
    }
