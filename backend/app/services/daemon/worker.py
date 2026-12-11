from __future__ import annotations

import asyncio
import json
import logging
import time
from collections.abc import Callable
from datetime import datetime, timezone
from typing import TYPE_CHECKING, Any

import httpx
from sqlalchemy import func, select
from sqlalchemy.orm import Session, sessionmaker

from app.services import training_data
from app.services.auto_apply.choice_answers import home_area, location_rank
from app.db.models import VALID_TRANSITIONS, DaemonState, Job, JobStatus
from app.services.auto_apply import AutoApplyOrchestrator
from app.services.gatekeeper import (
    LOW_FIT_REJECT_BELOW,
    Gatekeeper,
    GatekeeperResult,
    has_gradable_description,
)
from app.services.j1_hosts import j1_block_reason
from app.services.jd_fetcher import fetch_job_description, is_job_board_url
from app.services.posting_date_finder import board_dated, find_posted_date
from app.services.posting_status import closed_reason

if TYPE_CHECKING:
    from app.services.daemon.scout import ScoutService

logger = logging.getLogger(__name__)

_ACTIVE_BROWSER_STATUSES = (
    JobStatus.FILLING.value,
    JobStatus.AWAITING_SUBMIT.value,
    JobStatus.NEEDS_HUMAN_AUTH.value,
)
# Every open job gets a score, incl. ones already in the queue (skipped, paused
# for a login, waiting for Submit) that were never graded.
_SCORABLE_STATUSES = (
    JobStatus.SCOUTED.value,
    JobStatus.READY_FOR_REVIEW.value,
    JobStatus.NEEDS_HUMAN_AUTH.value,
    JobStatus.AWAITING_SUBMIT.value,
    JobStatus.SKIPPED.value,
)



JOBSPY_DEFAULT_ENABLED = True


def parse_daemon_meta(raw_status_message: str | None) -> tuple[str | None, bool]:
    """Extract human status message and persisted jobspy_enabled flag from DaemonState."""
    if not raw_status_message:
        return None, JOBSPY_DEFAULT_ENABLED
    stripped = raw_status_message.strip()
    if stripped.startswith("{") and stripped.endswith("}"):
        try:
            data = json.loads(stripped)
            if isinstance(data, dict) and "jobspy_enabled" in data:
                msg = data.get("message")
                return (str(msg) if msg is not None else None), bool(data.get("jobspy_enabled"))
        except json.JSONDecodeError:
            pass
    return raw_status_message, JOBSPY_DEFAULT_ENABLED


def format_daemon_meta(message: str | None, jobspy_enabled: bool) -> str:
    """Serialize human status message and jobspy_enabled flag into DaemonState.status_message."""
    payload = {"message": message, "jobspy_enabled": bool(jobspy_enabled)}
    encoded = json.dumps(payload, separators=(",", ":"))
    if len(encoded) > 512 and message:
        trim_len = max(0, len(message) - (len(encoded) - 512) - 3)
        payload["message"] = f"{message[:trim_len]}..."
        encoded = json.dumps(payload, separators=(",", ":"))
    return encoded


def ensure_daemon_state(session: Session) -> DaemonState:
    """Fetch or create the singleton DaemonState(id=1) row."""
    state = session.get(DaemonState, 1)
    if state is None:
        state = DaemonState(
            id=1,
            enabled=False,
            mode="afk",
            # JobSpy (LinkedIn + Indeed) is the broad search, so it starts ON.
            status_message=format_daemon_meta("Idle", JOBSPY_DEFAULT_ENABLED),
        )
        session.add(state)
        session.commit()
        session.refresh(state)
    return state


def apply_gatekeeper_result(job: Job, result: GatekeeperResult) -> None:
    """Persist Gatekeeper evaluation payload onto Job and transition its lifecycle status."""
    job.fit_score = result.fit_score
    job.career_ops_tier = result.career_ops_tier
    job.dealbreaker_reason = result.reject_reason
    job.fit_analysis_json = json.dumps(
        {
            "term_months": result.term_months,
            "term_unknown": result.term_unknown,
            "reject_reason": result.reject_reason,
            "rubric": result.rubric,
            "matched_keywords": result.matched_keywords,
            "missing_keywords": result.missing_keywords,
        }
    )
    job.drafted_answers_json = json.dumps(result.drafted_answers)

    # A job the user promoted by hand keeps its place unless a hard rule rejects it.
    if result.decision == "REJECTED":
        if JobStatus.REJECTED in VALID_TRANSITIONS.get(JobStatus(job.status), set()):
            job.transition_to(JobStatus.REJECTED)
        else:  # mid-application: keep it, the reason shows on the job
            job.updated_at = datetime.now(timezone.utc)
    elif result.decision == "READY_FOR_REVIEW" and job.status == JobStatus.SCOUTED.value:
        job.transition_to(JobStatus.READY_FOR_REVIEW)
    else:
        job.updated_at = datetime.now(timezone.utc)


class AutopilotWorker:
    """VRAM-batched autopilot worker: all Qwen4 evaluations finish before any 8B browser session."""

    def __init__(
        self,
        db_session_factory: sessionmaker,
        gatekeeper: Gatekeeper,
        orchestrator: AutoApplyOrchestrator,
        jd_client_factory: Callable[[], httpx.AsyncClient] | None = None,
        telemetry: Any = None,
        ollama_lock: asyncio.Lock | None = None,
    ) -> None:
        self.db_session_factory = db_session_factory
        self.grading = False  # True while the local model grades jobs
        self.gatekeeper = gatekeeper
        self.orchestrator = orchestrator
        self.telemetry = telemetry
        self.ollama_lock = ollama_lock
        self._jd_client_factory = jd_client_factory or (
            lambda: httpx.AsyncClient(timeout=15.0, follow_redirects=True)
        )

    async def _evaluate_with_lock(self, *, job_title: str, company: str, jd_text: str) -> GatekeeperResult:
        if self.ollama_lock is not None:
            async with self.ollama_lock:
                return await self.gatekeeper.evaluate(
                    job_title=job_title,
                    company=company,
                    jd_text=jd_text,
                )
        return await self.gatekeeper.evaluate(
            job_title=job_title,
            company=company,
            jd_text=jd_text,
        )

    async def _run_qwen4_scoring_batch(self, limit: int | None = None) -> dict[str, int]:
        self.grading = True
        try:
            return await self._scoring_batch(limit)
        finally:
            self.grading = False

    async def _scoring_batch(self, limit: int | None = None) -> dict[str, int]:
        """Phase 1: Evaluate un-scored jobs via Qwen4 Gatekeeper.

        Jobs the user promoted by hand (READY_FOR_REVIEW, no score yet) go first,
        since they also need drafted answers before a fill.
        """
        with self.db_session_factory() as session:
            query = (
                select(Job)
                .where(
                    Job.status.in_(_SCORABLE_STATUSES),
                    Job.fit_score.is_(None),
                )
                .order_by(
                    (Job.status == JobStatus.READY_FOR_REVIEW.value).desc(),
                    Job.id.asc(),
                )
            )
            pending_jobs = list(session.scalars(query).all())
            # Hand-promoted first, then near you, rest of Canada, unknown, US.
            home = home_area()
            pending_jobs.sort(
                key=lambda j: (
                    j.status != JobStatus.READY_FOR_REVIEW.value,
                    location_rank(j.location, j.url, home),
                    j.id,
                )
            )
            if limit is not None:
                pending_jobs = pending_jobs[:limit]
            batch_items = [
                (j.id, j.title, j.company, j.description or "") for j in pending_jobs
            ]
            urls_by_id = {j.id: j.url for j in pending_jobs}
            locations_by_id = {j.id: j.location for j in pending_jobs}
            # Jobs you promoted by hand or graded 70+ yourself are never auto-rejected
            # for the J-1 rule.
            your_pick = {
                j.id
                for j in pending_jobs
                if j.status == JobStatus.READY_FOR_REVIEW.value
                or (j.user_fit_score or 0) >= LOW_FIT_REJECT_BELOW
            }
            # Closed postings are rejected without spending a grade (Gemini quota / GPU).
            closable_ids = {
                j.id
                for j in pending_jobs
                if j.status in (JobStatus.SCOUTED.value, JobStatus.READY_FOR_REVIEW.value)
            }

        counters = {
            "evaluated": 0,
            "promoted": 0,
            "rejected": 0,
            "kept_scouted": 0,
            "errors": 0,
            "closed": 0,
            "no_description": 0,
        }

        logger.info("Grading %s job(s) with the AI...", len(batch_items))
        if self.telemetry is not None:
            model_name = getattr(getattr(self.gatekeeper, "llm_client", None), "model", None)
            self.telemetry.start_grading(len(batch_items), model=model_name)
        jd_client = self._jd_client_factory()
        try:
            for n, (job_id, title, company, description) in enumerate(batch_items, 1):
                logger.info("Grading %s/%s: job %s %s - %s", n, len(batch_items), job_id, company, title)
                if self.telemetry is not None:
                    self.telemetry.record_grade_start(n, len(batch_items), job_id, company, title)
                item_started = time.monotonic()
                if job_id in closable_ids and await self._reject_if_closed(
                    job_id, urls_by_id[job_id], jd_client
                ):
                    counters["closed"] += 1
                    if self.telemetry is not None:
                        self.telemetry.record_grade_tick(
                            n,
                            len(batch_items),
                            0.0,  # a status check, not a grade: keep the s/job average honest
                            job_id=job_id,
                            company=company,
                            score=None,
                            decision="CLOSED",
                        )
                    continue
                if not description.strip():
                    fetched = await fetch_job_description(urls_by_id[job_id], jd_client)
                    if fetched:
                        description = fetched
                        with self.db_session_factory() as session:
                            job = session.get(Job, job_id)
                            if job is not None and not (job.description or "").strip():
                                job.description = fetched
                                session.commit()
                blocked = None if job_id in your_pick else j1_block_reason(
                    company, locations_by_id.get(job_id), urls_by_id.get(job_id), description
                )
                if blocked:
                    scored = self._reject_up_front(job_id, blocked, counters)
                elif not has_gradable_description(description, title, company):
                    # No posting text (fetch failed / page blocked): a grade would be all
                    # zeros and an auto-reject. Leave it unscored; the next run retries.
                    logger.info("  job %s: no job description found, not graded", job_id)
                    counters["no_description"] += 1
                    scored = None
                else:
                    await self._fill_posted_date(job_id, jd_client)
                    scored = await self._score_one(job_id, title, company, description, counters)
                if self.telemetry is not None:
                    self.telemetry.record_grade_tick(
                        n,
                        len(batch_items),
                        time.monotonic() - item_started,
                        job_id=job_id,
                        company=company,
                        score=scored.fit_score if scored is not None else None,
                        decision=(
                            scored.decision
                            if scored is not None
                            else "NO_JD" if not has_gradable_description(description, title, company) else "ERROR"
                        ),
                    )
        finally:
            await jd_client.aclose()
            if self.telemetry is not None:
                self.telemetry.finish_grading()
        logger.info("Grading done: %s", counters)

        return counters

    async def _reject_if_closed(self, job_id: int, url: str, client: httpx.AsyncClient) -> bool:
        """Move a closed posting to Rejected (reason shown in the UI). True if it was closed."""
        if not url.startswith(("http://", "https://")):
            return False
        reason = await closed_reason(url, client)
        if not reason:
            return False
        with self.db_session_factory() as session:
            job = session.get(Job, job_id)
            if job is None or job.fit_score is not None:
                return False
            if JobStatus.REJECTED not in VALID_TRANSITIONS.get(JobStatus(job.status), set()):
                return False
            job.dealbreaker_reason = f"Posting closed: {reason}."
            job.transition_to(JobStatus.REJECTED)
            session.commit()
        logger.info("  job %s: posting closed (%s), not graded", job_id, reason)
        return True

    async def _fill_posted_date(self, job_id: int, client: httpx.AsyncClient) -> str | None:
        """Look up when the job was posted.

        Jobs with no date: try the employer posting, then the listing. Jobs dated by a
        job board (LinkedIn/Indeed show the latest *repost* date): check the employer
        posting and keep the earlier date, since that is when the job really went up.
        """
        with self.db_session_factory() as session:
            job = session.get(Job, job_id)
            if job is None:
                return None
            current = job.posted_at
            if not current:
                urls = [job.url, job.listing_url]
            elif board_dated(job.source, job.url, job.listing_url) and not is_job_board_url(job.url or ""):
                urls = [job.url]
            else:
                return None
        try:
            found = await find_posted_date(urls, client)
        except Exception as exc:  # noqa: BLE001 - a date is a nice-to-have
            logger.info("Posted-date lookup failed for job %s: %s", job_id, exc)
            return None
        if not found or (current and found >= current):
            return None
        with self.db_session_factory() as session:
            job = session.get(Job, job_id)
            if job is not None and (not job.posted_at or found < job.posted_at):
                job.posted_at = found
                session.commit()
        return found

    async def backfill_posted_dates(self, limit: int | None = None) -> dict[str, int]:
        """Find posting dates for open jobs that have none, and replace job-board
        (repost) dates with the employer posting's date (no AI, network only)."""
        with self.db_session_factory() as session:
            query = (
                select(Job.id)
                .where(
                    Job.status != JobStatus.REJECTED.value,
                    Job.posted_at.is_(None)
                    | Job.source.like("jobspy%")
                    | Job.listing_url.is_not(None),
                )
                .order_by(Job.posted_at.is_not(None), Job.id.desc())
            )
            ids = list(session.scalars(query).all())
        if limit is not None:
            ids = ids[:limit]
        counters = {"checked": 0, "found": 0}
        client = self._jd_client_factory()
        try:
            for job_id in ids:
                counters["checked"] += 1
                if await self._fill_posted_date(job_id, client):
                    counters["found"] += 1
        finally:
            await client.aclose()
        logger.info("Posted-date backfill: %s", counters)
        return counters

    async def regrade_job(self, job_id: int) -> dict[str, Any]:
        self.grading = True
        try:
            return await self._regrade_job(job_id)
        finally:
            self.grading = False

    async def _regrade_job(self, job_id: int) -> dict[str, Any]:
        """Re-run the AI grade for one job (user pressed RE-GRADE), even if already scored."""
        with self.db_session_factory() as session:
            job = session.get(Job, job_id)
            if job is None:
                raise ValueError(f"Job {job_id} not found")
            title, company, description, url = job.title, job.company, job.description or "", job.url
        if not description.strip():
            jd_client = self._jd_client_factory()
            try:
                description = await fetch_job_description(url, jd_client) or ""
            finally:
                await jd_client.aclose()
        if not has_gradable_description(description, title, company):
            raise ValueError(
                f"Job {job_id} has no job description to grade (the posting page could not be read)."
            )
        result = await self._evaluate_with_lock(
            job_title=title, company=company, jd_text=description
        )
        training_data.log_grade(
            job_id, title, company, description, result, training_data.grader_name(self.gatekeeper)
        )
        with self.db_session_factory() as session:
            job = session.get(Job, job_id)
            if job is None:
                raise ValueError(f"Job {job_id} not found")
            if job.status == JobStatus.REJECTED.value and result.decision != "REJECTED":
                job.status = JobStatus.SCOUTED.value  # the old grade had rejected it
            apply_gatekeeper_result(job, result)
            session.commit()
            logger.info("Re-graded job %s: %s/100 -> %s", job_id, job.fit_score, job.status)
            return {"job_id": job_id, "fit_score": job.fit_score, "status": job.status}

    def _reject_up_front(
        self, job_id: int, reason: str, counters: dict[str, int]
    ) -> GatekeeperResult:
        """Reject without asking the AI (e.g. US job at a non-J-1 host): saves grading quota."""
        result = GatekeeperResult(
            decision="REJECTED", fit_score=0, career_ops_tier=5, term_unknown=True,
            reject_reason=reason,
        )
        with self.db_session_factory() as session:
            job = session.get(Job, job_id)
            if job is not None and job.status in _SCORABLE_STATUSES and job.fit_score is None:
                apply_gatekeeper_result(job, result)
                session.commit()
        logger.info("  job %s: rejected before grading (%s)", job_id, reason)
        counters["evaluated"] += 1
        counters["rejected"] += 1
        return result

    async def _score_one(
        self, job_id: int, title: str, company: str, description: str, counters: dict[str, int]
    ) -> GatekeeperResult | None:
        try:
            result = await self._evaluate_with_lock(
                job_title=title,
                company=company,
                jd_text=description,
            )
        except Exception as exc:  # noqa: BLE001
            # %r: timeouts (httpx.ReadTimeout) have an empty str() and logged as nothing.
            logger.warning(
                "Gatekeeper evaluation failed for job %s: %r", job_id, exc, exc_info=True
            )
            counters["errors"] += 1
            return None

        training_data.log_grade(
            job_id, title, company, description, result, training_data.grader_name(self.gatekeeper)
        )
        with self.db_session_factory() as session:
            job = session.get(Job, job_id)
            if job is None or job.status not in _SCORABLE_STATUSES or job.fit_score is not None:
                return result
            apply_gatekeeper_result(job, result)
            session.commit()

        logger.info(
            "  job %s: %s/100 -> %s%s",
            job_id,
            result.fit_score,
            result.decision,
            f" ({result.reject_reason})" if result.reject_reason else "",
        )
        counters["evaluated"] += 1
        if result.decision == "READY_FOR_REVIEW":
            counters["promoted"] += 1
        elif result.decision == "REJECTED":
            counters["rejected"] += 1
        else:
            counters["kept_scouted"] += 1
        return result

    def _select_next_dispatch_job_id(self) -> int | None:
        with self.db_session_factory() as session:
            active = session.scalar(
                select(Job.id).where(Job.status.in_(_ACTIVE_BROWSER_STATUSES)).limit(1)
            )
            if active is not None:
                return None

            candidate = session.scalar(
                select(Job)
                .where(Job.status == JobStatus.READY_FOR_REVIEW.value)
                .order_by(
                    Job.fit_score.desc().nullslast(),
                    Job.created_at.asc(),
                    Job.id.asc(),
                )
                .limit(1)
            )
            return candidate.id if candidate is not None else None

    def _set_current_job_id(self, job_id: int | None) -> None:
        with self.db_session_factory() as session:
            state = ensure_daemon_state(session)
            state.current_job_id = job_id
            session.commit()

    async def run_batch_and_dispatch(self, live_mode: bool | None = None) -> dict[str, Any]:
        """Run Phase 1 (all Qwen4 Gatekeeper evaluations), then Phase 2 (1 live fill if enabled)."""
        if live_mode is None:
            with self.db_session_factory() as session:
                state = ensure_daemon_state(session)
                resolved_live = state.mode == "live"
        else:
            resolved_live = live_mode

        # Phase 1: Complete ALL Qwen4 scoring & answer drafting BEFORE any browser session
        counters = await self._run_qwen4_scoring_batch()

        dispatched_job_id: int | None = None
        dispatch_status: str | None = None
        dispatch_error: str | None = None

        # Phase 2: Dispatch at most one browser session in Live mode when idle
        if resolved_live:
            next_job_id = self._select_next_dispatch_job_id()
            if next_job_id is not None:
                dispatched_job_id = next_job_id
                self._set_current_job_id(next_job_id)
                try:
                    final_status = await self.orchestrator.run_job(
                        next_job_id,
                        self.db_session_factory,
                    )
                    dispatch_status = final_status.value
                except Exception as exc:  # noqa: BLE001
                    logger.warning(
                        "Autopilot browser dispatch failed for job %s: %s",
                        next_job_id,
                        exc,
                    )
                    dispatch_status = "error"
                    dispatch_error = str(exc)
                finally:
                    self._set_current_job_id(None)

        return {
            **counters,
            "live_mode": resolved_live,
            "dispatched_job_id": dispatched_job_id,
            "dispatch_status": dispatch_status,
            "dispatch_error": dispatch_error,
        }


def count_unscored_jobs(db_session_factory: sessionmaker) -> int:
    with db_session_factory() as session:
        return int(
            session.scalar(
                select(func.count())
                .select_from(Job)
                .where(Job.status.in_(_SCORABLE_STATUSES), Job.fit_score.is_(None))
            )
            or 0
        )


async def run_autopilot_cycle(
    *,
    db_session_factory: sessionmaker,
    scout_service: ScoutService,
    worker: AutopilotWorker,
    autopilot_lock: asyncio.Lock,
    require_enabled: bool = False,
) -> dict[str, Any] | None:
    """Execute one serialized Scout -> VRAM-batched Worker cycle and persist DaemonState."""
    async with autopilot_lock:
        with db_session_factory() as session:
            state = ensure_daemon_state(session)
            if require_enabled and not state.enabled:
                return None
            _, jobspy_enabled = parse_daemon_meta(state.status_message)
            live_mode = state.mode == "live"

        scout_summary = await scout_service.run_cycle(enable_jobspy=jobspy_enabled)
        batch_summary = await worker.run_batch_and_dispatch(live_mode=live_mode)

        with db_session_factory() as session:
            state = ensure_daemon_state(session)
            _, persisted_jobspy = parse_daemon_meta(state.status_message)
            state.last_scout_at = datetime.now(timezone.utc)
            state.status_message = format_daemon_meta(
                f"Scouted {scout_summary.inserted} new, evaluated {batch_summary.get('evaluated', 0)}",
                persisted_jobspy,
            )
            session.commit()

        return {
            "scout": scout_summary.model_dump(),
            "worker": batch_summary,
        }
