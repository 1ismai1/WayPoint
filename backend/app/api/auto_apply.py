from __future__ import annotations

import asyncio
import json
from collections.abc import AsyncIterator
from urllib.parse import urlparse

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import StreamingResponse
from sqlalchemy import select

from app.api.jobs import serialize_job
from app.db.models import Job, JobStatus
from app.services.ats_detector import detect_ats
from app.services.auto_apply import AutoApplyOrchestrator, capture_user_interventions
from app.services.career_ops_bridge import CareerOpsBridge
from app.services.memory_store import MemoryStore

router = APIRouter(prefix="/api/auto-apply", tags=["auto-apply"])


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


@router.post("/{job_id}")
async def start_auto_apply(request: Request, job_id: int) -> dict:
    """Start Tier 1 + optional Tier 2 auto-apply execution for a READY_FOR_REVIEW job."""
    db_session_factory = request.app.state.db_session_factory
    orchestrator: AutoApplyOrchestrator = request.app.state.orchestrator

    with db_session_factory() as session:
        job = session.get(Job, job_id)
        if job is None:
            raise HTTPException(status_code=404, detail=f"Job {job_id} not found")

    try:
        await orchestrator.run_job(job_id, db_session_factory)
    except ValueError as exc:
        raise HTTPException(status_code=409, detail=str(exc)) from exc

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

    with db_session_factory() as session:
        updated = session.get(Job, job_id)
        if updated is None:
            raise HTTPException(status_code=404, detail=f"Job {job_id} not found")
        return serialize_job(updated)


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
        if job.status != JobStatus.AWAITING_SUBMIT.value:
            raise HTTPException(
                status_code=409,
                detail=(
                    f"Job {job_id} must be in AWAITING_SUBMIT before marking submitted "
                    f"(current: {job.status})"
                ),
            )
        job_url = job.url
        ats_type = job.ats_type or detect_ats(job.url)

    tenant_host = (urlparse(job_url).hostname or "").lower()
    ats_scope = ats_type if ats_type != "generic" else (tenant_host or "*")

    captured = await capture_user_interventions(
        cdp_url=orchestrator.browser_manager.cdp_url,
        job_url_prefix=job_url,
        memory_store=memory_store,
        ats_scope=ats_scope,
    )

    with db_session_factory() as session:
        job = session.get(Job, job_id)
        if job is None:
            raise HTTPException(status_code=404, detail=f"Job {job_id} not found")
        try:
            job.transition_to(JobStatus.SUBMITTED)
        except ValueError as exc:
            raise HTTPException(status_code=409, detail=str(exc)) from exc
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
