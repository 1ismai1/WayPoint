from __future__ import annotations

import asyncio
import json
import re
import logging
from pathlib import Path
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager

from apscheduler.schedulers.asyncio import AsyncIOScheduler
from fastapi import FastAPI
from fastapi.middleware.cors import CORSMiddleware
from fastapi.responses import StreamingResponse
from sqlalchemy import select
from sqlalchemy.orm import Session, sessionmaker
from starlette.responses import PlainTextResponse
from starlette.types import ASGIApp, Receive, Scope, Send

from app.api import auto_apply_router, daemon_router, jobs_router, profile_router, training_router
from app.config import Settings
from app.config import settings as default_settings
from app.db.models import DaemonState, Job, JobStatus
from app.db.session import init_db
from app.services.auto_apply import (
    AutoApplyOrchestrator,
    BrowserManager,
    Tier1PlaywrightFiller,
    Tier2BrowserUseRunner,
)
from app.services.career_ops_bridge import CareerOpsBridge
from app.services.credential_store import CredentialStore
from app.services.inbox_verifier import InboxVerifier
from app.services.daemon import (
    AutopilotWorker,
    ScoutService,
    ensure_daemon_state,
    run_autopilot_cycle,
)
from app.services.gatekeeper import (
    LOW_FIT_REJECT_BELOW,
    Gatekeeper,
    has_gradable_description,
    is_student_role,
    rubric_fit_score,
)
from app.services.gemini_client import GeminiClient, GeminiGrader
from app.services.j1_hosts import J1_REJECT_REASON, j1_block_reason
from app.services.job_database import JobDatabaseSource
from app.services.llm_client import OllamaClient
from app.services.memory_store import MemoryStore
from app.services.profile_store import ProfileStore
from app.services.telemetry import TelemetryBus

logger = logging.getLogger(__name__)

# Show WayPoint's own INFO logs (what auto-fill saw and clicked) in the
# uvicorn console; uvicorn only configures its own loggers.
_app_logger = logging.getLogger("app")
if not _app_logger.handlers:
    _handler = logging.StreamHandler()
    _handler.setFormatter(logging.Formatter("WAYPOINT  %(name)s: %(message)s"))
    _app_logger.addHandler(_handler)
    _app_logger.setLevel(logging.INFO)
    _app_logger.propagate = False


_ALLOWED_HOSTS = frozenset({"localhost", "127.0.0.1", "::1", "[::1]", "testserver"})


class _LocalhostOnlyMiddleware:
    """Reject non-loopback Host headers while allowing headerless internal ASGI calls."""

    def __init__(self, app: ASGIApp) -> None:
        self.app = app

    async def __call__(self, scope: Scope, receive: Receive, send: Send) -> None:
        if scope.get("type") in ("http", "websocket"):
            for key, val in scope.get("headers") or ():
                if key.lower() == b"host":
                    raw_host = val.decode("latin1").strip().lower()
                    hostname = raw_host.split("]")[0] + "]" if raw_host.startswith("[") else raw_host.split(":")[0]
                    if hostname and hostname not in _ALLOWED_HOSTS:
                        resp = PlainTextResponse("Invalid host header", status_code=400)
                        await resp(scope, receive, send)
                        return
                    break
        await self.app(scope, receive, send)


def _wire_session_factory(app: FastAPI, session_factory: sessionmaker) -> None:
    app.state.db_session_factory = session_factory
    app.state.memory_store._session_factory = session_factory
    app.state.scout_service.db_session_factory = session_factory
    app.state.worker.db_session_factory = session_factory


def _recover_interrupted_fills(session: Session, state: DaemonState) -> None:
    """A job left in FILLING means the backend died mid-fill; requeue it.

    Without this, the autopilot sees an "active" browser job forever and never
    dispatches again after a crash or restart.
    """
    stuck = session.scalars(select(Job).where(Job.status == JobStatus.FILLING.value)).all()
    for job in stuck:
        job.transition_to(JobStatus.READY_FOR_REVIEW)
        logger.warning("Requeued job %s left in FILLING by a previous run", job.id)
    if state.current_job_id is not None:
        state.current_job_id = None
    session.commit()


def _capped_by_old_term_rule(job: Job) -> bool:
    """Scored 69 only because 6-month terms used to be capped (they're wanted now)."""
    from app.services.gatekeeper import TERM_MISMATCH_MAX_SCORE
    from app.services.term_detector import is_wanted_term

    if job.fit_score != TERM_MISMATCH_MAX_SCORE:
        return False
    try:
        term = str(json.loads(job.fit_analysis_json or "{}").get("term_months") or "")
    except (json.JSONDecodeError, AttributeError):
        return False
    months = [int(n) for n in re.findall(r"\d+", term)]
    return bool(months) and is_wanted_term(months)


def _reject_stale_scored_jobs(session: Session) -> None:
    """Re-check jobs scored by older rules against the current filters.

    Scoring only looks at unscored jobs, so anything scored before the
    student-role filter or the low-fit cutoff existed would sit in the
    Kanban forever. Reject those here on startup.
    """
    stale = session.scalars(
        select(Job).where(
            Job.status.in_([JobStatus.SCOUTED.value, JobStatus.READY_FOR_REVIEW.value]),
            Job.fit_score.is_not(None),
        )
    ).all()
    for job in stale:
        if job.user_fit_score is not None and job.user_fit_score >= LOW_FIT_REJECT_BELOW:
            continue  # your own grade beats the AI's
        if not is_student_role(job.title or "", job.description or ""):
            reason = "Not an intern/co-op/student role."
        elif j1_block_reason(job.company, job.location, job.url, job.description):
            reason = J1_REJECT_REASON
        elif _capped_by_old_term_rule(job):
            continue  # 69 came from the old 6-month cap: leave it for a re-grade
        elif job.fit_score < LOW_FIT_REJECT_BELOW:
            reason = f"Low fit score ({job.fit_score}/100)."
        else:
            continue
        job.dealbreaker_reason = reason
        job.transition_to(JobStatus.REJECTED)
        logger.info("Rejected stale job %s: %s", job.id, reason)
    session.commit()


def _repair_rubric_scale_rejections(session: Session, threshold: int) -> None:
    """Re-score jobs rejected as "Low fit" because the model wrote a 0-5 fit_score.

    The A-H rubric saved with each job is on the right scale, so the real fit
    can be recomputed without calling the model again. A one-off data repair:
    jobs whose true fit clears the bar go back to SCOUTED / READY_FOR_REVIEW.
    """
    rejected = session.scalars(
        select(Job).where(
            Job.status == JobStatus.REJECTED.value,
            Job.dealbreaker_reason.like("Low fit score (%"),
        )
    ).all()
    for job in rejected:
        try:
            analysis = json.loads(job.fit_analysis_json or "{}")
        except json.JSONDecodeError:
            continue
        score = rubric_fit_score(analysis.get("rubric"))
        if score is None or job.fit_score is None or job.fit_score > 5:
            continue
        job.fit_score = score
        if score < LOW_FIT_REJECT_BELOW:
            job.dealbreaker_reason = f"Low fit score ({score}/100)."
            continue
        job.dealbreaker_reason = None
        # Direct write: REJECTED -> SCOUTED isn't a user-facing transition.
        ready = score >= threshold and not analysis.get("term_unknown")
        job.status = (JobStatus.READY_FOR_REVIEW if ready else JobStatus.SCOUTED).value
        logger.info("Restored job %s with rubric fit %s", job.id, score)
    session.commit()


def _repair_bad_low_fit_rejections(session: Session) -> None:
    """Undo two grader mistakes on "Low fit score" rejections (2026-12-11).

    1. Graded with no job description (fetch failed): every section 0, auto-rejected.
       Back to Scouted with no score, so the next scan fetches and grades it again.
    2. The model zeroed the grade for work authorization alone (D 0, other sections
       4-5, fit 18). Keep the skills fit and say why it was really rejected.
    """
    from app.services.gatekeeper import AUTH_ZEROED_GAP

    rejected = session.scalars(
        select(Job).where(
            Job.status == JobStatus.REJECTED.value,
            Job.dealbreaker_reason.like("Low fit score (%"),
            Job.user_fit_score.is_(None),
        )
    ).all()
    for job in rejected:
        if not has_gradable_description(job.description, job.title or "", job.company or ""):
            job.fit_score = None
            job.career_ops_tier = None
            job.fit_analysis_json = None
            job.dealbreaker_reason = None
            job.status = JobStatus.SCOUTED.value  # direct write: not a user transition
            logger.info("Un-rejected job %s: it was graded without a job description", job.id)
            continue
        try:
            analysis = json.loads(job.fit_analysis_json or "{}")
            rubric = [i for i in analysis.get("rubric") or [] if isinstance(i, dict)]
        except (json.JSONDecodeError, AttributeError):
            continue
        d_item = next(
            (i for i in rubric if str(i.get("section", "")).strip().upper() == "D"), None
        )
        try:
            d_score = float(d_item.get("score")) if d_item else None
        except (TypeError, ValueError):
            d_score = None
        skills_fit = rubric_fit_score([i for i in rubric if i is not d_item])
        if d_score is None or d_score > 1 or skills_fit is None:
            continue
        if job.fit_score is None or job.fit_score >= skills_fit - AUTH_ZEROED_GAP:
            continue
        job.fit_score = skills_fit
        if d_score == 0:
            note = " ".join(str(d_item.get("notes") or "").split())[:160]
            job.dealbreaker_reason = "Work authorization blocker" + (f": {note}" if note else ".")
        elif skills_fit >= LOW_FIT_REJECT_BELOW:
            job.dealbreaker_reason = None
            job.status = JobStatus.SCOUTED.value
        else:
            job.dealbreaker_reason = f"Low fit score ({skills_fit}/100)."
        logger.info("Repaired zeroed grade for job %s -> %s", job.id, skills_fit)
    session.commit()


def _reject_low_user_grades(session: Session) -> None:
    """Jobs you graded under the bar before auto-reject existed: reject them now."""
    from app.api.jobs import USER_GRADE_REJECT_BELOW, _user_grade_reason, reject_by_user

    low = session.scalars(
        select(Job).where(
            Job.user_fit_score.is_not(None), Job.user_fit_score < USER_GRADE_REJECT_BELOW
        )
    ).all()
    for job in low:
        reject_by_user(job, _user_grade_reason(job))
    session.commit()


def _clear_stale_job_board_reasons(session: Session) -> None:
    """'No company link (LinkedIn Easy Apply)' notes on jobs that now point at the employer."""
    from app.services.direct_link_finder import is_job_board_skip_reason
    from app.services.jd_fetcher import is_job_board_url

    for job in session.scalars(select(Job).where(Job.dealbreaker_reason.is_not(None))).all():
        if is_job_board_skip_reason(job.dealbreaker_reason) and not is_job_board_url(job.url):
            job.dealbreaker_reason = None
    session.commit()


def _recheck_stated_terms(session: Session) -> None:
    """Re-read the term length from the posting text for jobs graded already.

    The grader used to round any term to 4/8/12/16 (a "3 Month Internship" showed as
    a 4-month co-op). Fix the shown term and cap the fit score of jobs whose term the
    candidate doesn't take, e.g. 10 months (status is left alone). No AI; safe to run every start.
    """
    from app.services.gatekeeper import TERM_MISMATCH_MAX_SCORE, _compute_tier
    from app.services.term_detector import detect_term_months, is_wanted_term, term_label

    jobs = session.scalars(select(Job).where(Job.fit_analysis_json.is_not(None))).all()
    for job in jobs:
        stated = detect_term_months(job.title or "", job.description or "")
        label = term_label(stated)
        if not label:
            continue
        try:
            analysis = json.loads(job.fit_analysis_json or "{}")
        except json.JSONDecodeError:
            continue
        if not isinstance(analysis, dict) or analysis.get("term_months") == label:
            continue
        analysis["term_months"] = label
        analysis["term_unknown"] = False
        job.fit_analysis_json = json.dumps(analysis)
        mismatch = not is_wanted_term(stated) and not any(m in (12, 16) for m in stated)
        if mismatch and job.fit_score is not None and job.fit_score > TERM_MISMATCH_MAX_SCORE:
            job.fit_score = TERM_MISMATCH_MAX_SCORE
            job.career_ops_tier = max(job.career_ops_tier or 0, _compute_tier(job.fit_score))
        logger.info("Job %s term re-read from posting: %s months", job.id, label)
    session.commit()


def create_app(
    *,
    settings: Settings | None = None,
    db_session_factory: sessionmaker | None = None,
    gatekeeper: Gatekeeper | None = None,
    orchestrator: AutoApplyOrchestrator | None = None,
    career_ops_bridge: CareerOpsBridge | None = None,
    profile_store: ProfileStore | None = None,
    memory_store: MemoryStore | None = None,
    credential_store: CredentialStore | None = None,
    scout_service: ScoutService | None = None,
    worker: AutopilotWorker | None = None,
    start_scheduler: bool = True,
    defer_db_init: bool = False,
) -> FastAPI:
    """Build and wire the WayPoint Auto Applier FastAPI application."""
    resolved_settings = settings or default_settings

    resolved_session_factory = db_session_factory
    if resolved_session_factory is None and not defer_db_init:
        resolved_session_factory = init_db(resolved_settings.sqlite_path)

    resolved_profile_store = profile_store or ProfileStore(
        resumes_dir=resolved_settings.resumes_dir
    )
    resolved_memory_store = memory_store or MemoryStore(
        resolved_session_factory  # type: ignore[arg-type]
    )
    resolved_credential_store = credential_store or CredentialStore()
    llm_client = OllamaClient(settings=resolved_settings)
    GeminiClient.configure(
        daily_cap=resolved_settings.gemini_daily_cap,
        min_interval_s=resolved_settings.gemini_min_interval_s,
        usage_path=Path(resolved_settings.sqlite_path).with_name("gemini_usage.local.json"),
    )
    GeminiClient.configure_free_key(
        resolved_settings.gemini_free_api_key,
        daily_limit=resolved_settings.gemini_free_daily_limit,
        min_interval_s=resolved_settings.gemini_free_min_interval_s,
    )
    grade_with_gemini = str(resolved_settings.grading_provider).strip().lower() == "gemini"
    grading_client = (
        GeminiGrader(resolved_settings, resolved_credential_store) if grade_with_gemini else llm_client
    )

    def _user_graded_examples() -> list[dict]:
        session_factory = app.state.db_session_factory
        if session_factory is None:
            return []
        with session_factory() as session:
            rows = session.scalars(
                select(Job)
                .where(Job.user_fit_score.is_not(None))
                .order_by(Job.updated_at.desc())
                .limit(20)
            ).all()
            return [
                {
                    "title": j.title,
                    "company": j.company,
                    "description": j.description,
                    "grade": j.user_fit_score,
                    "note": j.user_grade_note,
                }
                for j in rows
            ]

    resolved_gatekeeper = gatekeeper or Gatekeeper(
        llm_client=grading_client,
        profile_store=resolved_profile_store,
        threshold=resolved_settings.fit_score_threshold,
        examples_provider=_user_graded_examples,
    )
    resolved_bridge = career_ops_bridge or CareerOpsBridge(
        settings=resolved_settings,
        llm_client=llm_client,
        profile_store=resolved_profile_store,
    )

    telemetry = TelemetryBus(ollama_base_url=resolved_settings.ollama_base_url)
    ollama_lock = asyncio.Lock()

    if orchestrator is None:
        browser_manager = BrowserManager(
            cdp_port=resolved_settings.cdp_port,
            prefer_chrome=resolved_settings.browser.lower() == "chrome",
            chrome_path=resolved_settings.chrome_path,
        )
        tier1_filler = Tier1PlaywrightFiller(
            credential_store=resolved_credential_store,
            memory_store=resolved_memory_store,
            inbox_verifier=InboxVerifier(resolved_credential_store),
        )
        tier2_runner = Tier2BrowserUseRunner(settings=resolved_settings)
        resolved_orchestrator = AutoApplyOrchestrator(
            browser_manager=browser_manager,
            tier1_filler=tier1_filler,
            tier2_runner=tier2_runner,
            profile_store=resolved_profile_store,
            memory_store=resolved_memory_store,
            credential_store=resolved_credential_store,
            telemetry=telemetry,
            ollama_lock=ollama_lock,
        )
    else:
        resolved_orchestrator = orchestrator
        if getattr(resolved_orchestrator, "telemetry", None) is None:
            resolved_orchestrator.telemetry = telemetry
        if getattr(resolved_orchestrator, "ollama_lock", None) is None:
            resolved_orchestrator.ollama_lock = ollama_lock

    job_database = (
        JobDatabaseSource(
            resolved_settings.job_database_cache_dir,
            manifest_url=resolved_settings.job_database_manifest_url,
            days=resolved_settings.job_database_days,
            max_jobs=resolved_settings.job_database_max_jobs,
            max_download_mb=resolved_settings.job_database_max_download_mb,
            role_keywords=resolved_settings.job_database_keywords.split(","),
        )
        if resolved_settings.job_database_enabled
        else None
    )
    resolved_scout = scout_service or ScoutService(
        db_session_factory=resolved_session_factory,  # type: ignore[arg-type]
        career_ops_bridge=resolved_bridge,
        telemetry=telemetry,
        job_database=job_database,
    )
    resolved_worker = worker or AutopilotWorker(
        db_session_factory=resolved_session_factory,  # type: ignore[arg-type]
        gatekeeper=resolved_gatekeeper,
        orchestrator=resolved_orchestrator,
        telemetry=telemetry,
        # Gemini grading doesn't touch the local GPU, so fills keep their local tiers.
        ollama_lock=None if grade_with_gemini else ollama_lock,
    )

    autopilot_lock = asyncio.Lock()
    scheduler = AsyncIOScheduler()

    async def _scheduled_autopilot_tick() -> None:
        session_factory = app.state.db_session_factory
        if session_factory is None:
            return
        app.state.autopilot_task = asyncio.current_task()  # so Stop can cancel it
        await run_autopilot_cycle(
            db_session_factory=session_factory,
            scout_service=app.state.scout_service,
            worker=app.state.worker,
            autopilot_lock=autopilot_lock,
            require_enabled=True,
        )

    scheduler.add_job(
        _scheduled_autopilot_tick,
        trigger="interval",
        minutes=45,
        jitter=600,
        misfire_grace_time=300,
        id="autopilot_scout_cycle",
        replace_existing=True,
        coalesce=True,
        max_instances=1,
    )

    @asynccontextmanager
    async def lifespan(fastapi_app: FastAPI) -> AsyncIterator[None]:
        if fastapi_app.state.db_session_factory is None:
            _wire_session_factory(
                fastapi_app,
                init_db(resolved_settings.sqlite_path),
            )

        with fastapi_app.state.db_session_factory() as session:
            state = ensure_daemon_state(session)
            _recover_interrupted_fills(session, state)
            _repair_rubric_scale_rejections(session, resolved_settings.fit_score_threshold)
            _repair_bad_low_fit_rejections(session)
            _reject_stale_scored_jobs(session)
            _reject_low_user_grades(session)
            _clear_stale_job_board_reasons(session)
            _recheck_stated_terms(session)

        if start_scheduler and not scheduler.running:
            scheduler.start()

        try:
            yield
        finally:
            if scheduler.running:
                scheduler.shutdown(wait=False)
            try:
                await resolved_orchestrator.browser_manager.close()
            except Exception as exc:  # noqa: BLE001
                logger.debug("BrowserManager close on shutdown skipped: %s", exc)

            sf = fastapi_app.state.db_session_factory
            if sf is not None:
                bind = sf.kw.get("bind")
                if bind is not None:
                    bind.dispose()

    app = FastAPI(
        title="WayPoint AI Auto Applier",
        version="0.1.0",
        lifespan=lifespan,
    )

    app.add_middleware(_LocalhostOnlyMiddleware)
    app.add_middleware(
        CORSMiddleware,
        allow_origins=[
            "http://localhost:3000",
            "http://127.0.0.1:3000",
        ],
        allow_credentials=True,
        allow_methods=["GET", "POST", "PUT", "PATCH", "DELETE", "OPTIONS"],
        allow_headers=["Content-Type", "Authorization", "Accept"],
    )

    app.state.settings = resolved_settings
    app.state.db_session_factory = resolved_session_factory
    app.state.gatekeeper = resolved_gatekeeper
    app.state.orchestrator = resolved_orchestrator
    app.state.career_ops_bridge = resolved_bridge
    app.state.profile_store = resolved_profile_store
    app.state.memory_store = resolved_memory_store
    app.state.credential_store = resolved_credential_store
    app.state.scout_service = resolved_scout
    app.state.worker = resolved_worker
    # While the local model is busy grading, auto-fill goes straight to Gemini.
    if hasattr(resolved_orchestrator, "local_busy"):
        resolved_orchestrator.skip_tier3 = not resolved_settings.autofill_use_35b
        resolved_orchestrator.local_busy = lambda: (
            not grade_with_gemini and bool(getattr(resolved_worker, "grading", False))
        )
    app.state.scheduler = scheduler
    app.state.autopilot_lock = autopilot_lock
    app.state.telemetry = telemetry
    app.state.ollama_lock = ollama_lock

    @app.get("/api/health")
    def healthcheck() -> dict[str, str]:
        return {"status": "ok"}

    @app.get("/api/telemetry/snapshot")
    async def telemetry_snapshot(probe: bool = False) -> dict[str, object]:
        if probe:
            await telemetry.probe_ollama_ps()
        return telemetry.snapshot()

    @app.get("/api/events")
    async def stream_telemetry_events() -> StreamingResponse:
        async def _stream() -> AsyncIterator[str]:
            yield f"data: {json.dumps({'category': 'snapshot', 'stage': 'snapshot', 'data': telemetry.snapshot()})}\n\n"
            sub = telemetry.subscribe()
            try:
                async for ev in sub:
                    yield f"data: {json.dumps(ev)}\n\n"
            except asyncio.CancelledError:
                pass
            finally:
                await sub.aclose()

        return StreamingResponse(
            _stream(),
            media_type="text/event-stream",
            headers={"Cache-Control": "no-cache", "Connection": "keep-alive"},
        )

    app.include_router(jobs_router)
    app.include_router(auto_apply_router)
    app.include_router(profile_router)
    app.include_router(daemon_router)
    app.include_router(training_router)

    return app


app = create_app(defer_db_init=True)
