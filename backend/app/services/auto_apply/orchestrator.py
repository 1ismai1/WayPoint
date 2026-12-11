from __future__ import annotations

import asyncio
import json
import logging
from collections import deque
from collections.abc import AsyncIterator, Callable
from datetime import datetime, timezone
from typing import Any
from urllib.parse import urlparse

import httpx
from sqlalchemy import select
from sqlalchemy.orm import sessionmaker

from app.db.models import Job, JobStatus
from app.services import training_data
from app.services.ats_detector import ATSType, detect_ats
from app.services.auto_apply.browser_manager import BrowserManager
from app.services.auto_apply.screening import (
    apply_screening_answers,
    list_empty_required,
    page_wants_login,
    read_screening_answers,
)
from app.services.auto_apply.choice_answers import profile_for_job
from app.services.auto_apply.failure_report import write_failure_report
from app.services.auto_apply.tier1_playwright import Tier1PlaywrightFiller
from app.services.auto_apply.tier2_browser_use import (
    _SECRET_KEY_TOKENS,
    SubmitGuardrailTriggered,
    Tier2BrowserUseRunner,
    Tier2Result,
)
from app.services.credential_store import CredentialStore
from app.services.direct_link_finder import (
    is_job_board_skip_reason,
    DirectLinkFinder,
    default_portal_paths,
    load_portal_boards,
)
from app.services.jd_fetcher import is_job_board_url
from app.services.memory_store import MemoryStore
from app.services.posting_status import closed_reason
from app.services.profile_store import ProfileStore

logger = logging.getLogger(__name__)


def _tier_kw(fn: Any, tier: int) -> dict[str, int]:
    """{"tier": n} when the runner method takes it (older/fake runners don't)."""
    import inspect

    try:
        params = inspect.signature(fn).parameters
    except (TypeError, ValueError):
        return {}
    if "tier" in params or any(p.kind is p.VAR_KEYWORD for p in params.values()):
        return {"tier": tier}
    return {}


def notify_windows(title: str, message: str) -> None:
    """Send a Windows desktop toast notification without crashing in headless/CI runs."""
    try:
        from winotify import Notification

        toast = Notification(
            app_id="WayPoint Auto Applier",
            title=title,
            msg=message,
        )
        toast.show()
    except Exception as exc:  # noqa: BLE001
        logger.debug("Windows toast notification skipped: %s", exc)


def _redact_payload(obj: Any, secrets: list[str]) -> Any:
    """Recursively redact secret keys and known secret strings from payloads."""
    if isinstance(obj, dict):
        redacted: dict[Any, Any] = {}
        for k, v in obj.items():
            if any(tok in str(k).lower() for tok in _SECRET_KEY_TOKENS):
                redacted[k] = "[REDACTED]"
            else:
                redacted[k] = _redact_payload(v, secrets)
        return redacted
    if isinstance(obj, list):
        return [_redact_payload(item, secrets) for item in obj]
    if isinstance(obj, str):
        text = obj
        for secret in secrets:
            if secret and secret in text:
                text = text.replace(secret, "[REDACTED]")
        return text
    return obj


def _parse_drafted_answers(raw_json: str | None) -> list[dict[str, Any]]:
    if not raw_json:
        return []
    try:
        parsed = json.loads(raw_json)
    except (json.JSONDecodeError, TypeError):
        return []
    if isinstance(parsed, list):
        return [item for item in parsed if isinstance(item, dict)]
    if isinstance(parsed, dict):
        return [{"question": str(k), "answer": str(v)} for k, v in parsed.items()]
    return []


async def _find_direct_link(
    url: str,
    client: httpx.AsyncClient,
    company: str = "",
    title: str = "",
    location: str | None = None,
) -> str | None:
    """Employer's own posting for a job-board listing (see DirectLinkFinder)."""
    finder = DirectLinkFinder(client, load_portal_boards(default_portal_paths()))
    return await finder.find(url, company, title, location)


class AutoApplyOrchestrator:
    """Coordinates Tier 1 Playwright + Tier 2 browser-use + SSE bus + Windows notifications."""

    def __init__(
        self,
        browser_manager: BrowserManager,
        tier1_filler: Tier1PlaywrightFiller,
        tier2_runner: Tier2BrowserUseRunner,
        profile_store: ProfileStore,
        memory_store: MemoryStore,
        credential_store: CredentialStore | None = None,
        notifier: Callable[[str, str], None] | None = None,
        telemetry: Any = None,
        ollama_lock: asyncio.Lock | None = None,
    ) -> None:
        self.browser_manager = browser_manager
        self.tier1_filler = tier1_filler
        self.tier2_runner = tier2_runner
        self.telemetry = telemetry
        self.ollama_lock = ollama_lock
        self._active_job_ids: set[int] = set()
        self._job_tasks: dict[int, asyncio.Task[Any]] = {}
        self._stop_requested: set[int] = set()
        self.local_busy: Callable[[], bool] = lambda: False
        # AUTOFILL_USE_35B=false: skip Tier 3 (local 35B) when it can't load on this PC.
        self.skip_tier3 = False
        self.profile_store = profile_store
        self.memory_store = memory_store
        self.credential_store = credential_store or getattr(
            tier1_filler, "credential_store", None
        )
        self.notifier = notifier or notify_windows
        self._resolve_apply_url = _find_direct_link
        self._closed_reason: Any = None  # tests inject a fake; None = posting_status.closed_reason
        self._read_screening_answers = read_screening_answers
        self._list_empty_required = list_empty_required
        self._page_wants_login = page_wants_login
        self._llm_client: Any = None  # tests inject a fake; None = local Ollama
        self._apply_screening_answers = apply_screening_answers
        self.last_form_url: dict[int, str] = {}
        # Failure reports: live trace, last Tier 1 result and job facts per job.
        self._trace: dict[int, deque[dict[str, Any]]] = {}
        self._last_tier1: dict[int, dict[str, Any]] = {}
        self._job_info: dict[int, dict[str, Any]] = {}
        self._last_report_at: dict[int, float] = {}
        self.auto_failure_reports = True
        # job_id -> (Chrome tab id, URL) Tier 1 last worked in: Resume goes back there.
        self.last_tab: dict[int, tuple[str | None, str | None]] = {}
        self._apply_url_override: dict[int, str] = {}
        self._subscribers: set[asyncio.Queue[dict[str, Any]]] = set()

    def _collect_known_secrets(self, tenant_host: str) -> list[str]:
        found: set[str] = set()
        if self.credential_store is not None:
            scopes: list[str] = [tenant_host, "default"]
            try:
                for item in self.credential_store.list_configured_scopes():
                    scope = str(item.get("scope") or "").strip()
                    if scope:
                        scopes.append(scope)
            except Exception:  # noqa: BLE001
                pass

            for scope in scopes:
                if not scope:
                    continue
                try:
                    creds = self.credential_store.get_credentials(scope)
                except Exception:  # noqa: BLE001
                    creds = None
                if creds and creds[1]:
                    found.add(creds[1])

        env_gemini_key = self._gemini_key()
        if env_gemini_key:
            found.add(env_gemini_key)

        return sorted(found, key=len, reverse=True)

    def _notify(self, title: str, message: str, secrets: list[str]) -> None:
        safe_title = _redact_payload(title, secrets)
        safe_msg = _redact_payload(message, secrets)
        try:
            self.notifier(str(safe_title), str(safe_msg))
        except Exception as exc:  # noqa: BLE001
            logger.debug("Notifier callback failed cleanly: %s", exc)

    async def _emit_event(
        self,
        *,
        job_id: int,
        stage: str,
        status: str,
        message: str,
        secrets: list[str],
        data: dict[str, Any] | None = None,
    ) -> None:
        raw_event = {
            "job_id": job_id,
            "stage": stage,
            "message": message,
            "status": status,
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "data": data or {},
        }
        safe_event = _redact_payload(raw_event, secrets)
        logger.info("Job %s [%s]: %s", job_id, stage, safe_event["message"])
        self.__dict__.setdefault("_trace", {}).setdefault(job_id, deque(maxlen=300)).append(safe_event)
        if getattr(self, "auto_failure_reports", False) and self._is_failure_event(
            job_id, stage, data or {}
        ):
            asyncio.create_task(
                self._safe_report(job_id, stage, str(safe_event["message"]), secrets)
            )
        for queue in list(self._subscribers):
            if queue.full():
                try:
                    queue.get_nowait()
                except asyncio.QueueEmpty:
                    pass
            try:
                queue.put_nowait(safe_event)
            except asyncio.QueueFull:
                pass
        if self.telemetry is not None:
            payload = dict(safe_event.get("data") or {})
            payload["job_id"] = job_id
            payload["status"] = status
            self.telemetry.publish("fill", stage, str(safe_event["message"]), payload)
            running = status == JobStatus.FILLING.value
            self.telemetry.update_fill(
                running=running,
                job_id=job_id if running else None,
                stage=stage if running else None,
                tier=payload.get("tier"),
                fields_filled=payload.get("filled_count") or payload.get("filled"),
            )
        await asyncio.sleep(0)

    async def subscribe_events(self) -> AsyncIterator[dict[str, Any]]:
        """Subscribe to real-time secret-redacted SSE event payloads."""
        queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=200)
        self._subscribers.add(queue)
        try:
            while True:
                event = await queue.get()
                yield event
        finally:
            self._subscribers.discard(queue)

    def _build_learned_answers(
        self, tenant_host: str, ats_type: ATSType
    ) -> dict[str, str]:
        entries = self.memory_store.list_all()
        scope_priority = {tenant_host.lower(): 3, ats_type.lower(): 2, "*": 1}
        chosen: dict[str, tuple[int, str]] = {}
        for entry in entries:
            prio = scope_priority.get((entry.ats_scope or "*").lower(), 0)
            if prio == 0:
                continue
            prev = chosen.get(entry.question_text)
            if prev is None or prio > prev[0]:
                chosen[entry.question_text] = (prio, entry.answer)
        return {q: ans for q, (_, ans) in chosen.items()}

    def _transition_job(
        self,
        db_session_factory: sessionmaker,
        job_id: int,
        target: JobStatus,
        expected_from: JobStatus | None = None,
    ) -> None:
        with db_session_factory() as session:
            job = session.get(Job, job_id)
            if job is None:
                raise ValueError(f"Job {job_id} not found")
            current = getattr(job.status, "value", job.status)
            if expected_from is not None and current != expected_from.value:
                raise ValueError(
                    f"Job {job_id} must be {expected_from.value} for this action (current: {current})"
                )
            job.transition_to(target)
            session.commit()

    def _tier_model(self, tier: int) -> str:
        settings = getattr(self.tier2_runner, "settings", None)
        if tier >= 4:
            return str(getattr(settings, "gemini_model", "") or "gemini-flash-latest")
        if settings is None:
            return "qwen3:8b" if tier < 3 else "qwen4:35b-a3b"
        return settings.ollama_agent_model if tier < 3 else settings.ollama_reasoning_model

    def _gemini_key(self) -> str | None:
        from app.services.gemini_client import gemini_api_key

        return gemini_api_key(self.credential_store, getattr(self.tier2_runner, "settings", None))

    def _tiers(self) -> tuple[int, ...]:
        """Local 8B, local 35B, then Gemini (Tier 4) only when a key is saved."""
        key = self._gemini_key()
        if hasattr(self.tier2_runner, "gemini_api_key") or key:
            try:
                self.tier2_runner.gemini_api_key = key
            except Exception:  # noqa: BLE001 - fake runners in tests
                pass
        local = (2,) if getattr(self, "skip_tier3", False) else (2, 3)
        if not key:
            return local
        try:
            busy = bool(self.local_busy())
        except Exception:  # noqa: BLE001
            busy = False
        if busy:
            logger.info("Local model is busy grading: auto-fill uses Gemini (Tier 4) only")
            return (4,)
        return (*local, 4)

    async def _unload(self, model: str) -> None:
        unload = getattr(self.tier2_runner, "unload_model", None)
        if unload is not None:
            try:
                await unload(model)
            except Exception:  # noqa: BLE001 - best effort
                pass

    async def _safe_empty_required(self, cdp_url: str, page_url: str | None) -> list[str] | None:
        try:
            return await self._list_empty_required(cdp_url, page_url)
        except Exception as exc:  # noqa: BLE001 - check only
            logger.warning("Empty-field check failed: %r", exc)
            return None

    async def _pick_answers(
        self,
        model: str,
        fields: list[dict[str, Any]],
        profile_context: dict[str, Any],
        learned: dict[str, str],
        drafted: list[dict[str, Any]],
        tier: int = 2,
    ) -> dict[int, str]:
        from app.services.auto_apply.llm_fill import pick_answers
        from app.services.gemini_client import GeminiClient
        from app.services.llm_client import OllamaClient

        settings = getattr(self.tier2_runner, "settings", None)
        try:
            key = self._gemini_key() if tier >= 4 else None
            if tier >= 4 and not key:
                return {}
            client = (
                GeminiClient(key, model)
                if key
                else self._llm_client or OllamaClient(settings)
            )
        except Exception as exc:  # noqa: BLE001
            logger.warning("No LLM client for answer picking: %r", exc)
            return {}
        if not key and self.ollama_lock is not None:
            async with self.ollama_lock:
                return await pick_answers(
                    client, model, fields, profile_context, learned, drafted
                )
        return await pick_answers(client, model, fields, profile_context, learned, drafted)

    async def _capture_screening_answers(
        self,
        job_id: int,
        db_session_factory: sessionmaker,
        cdp_url: str,
        page_url: str | None,
        remaining_fields: list[dict[str, Any]],
        secrets: list[str],
    ) -> None:
        """Save the questions the form really asked, with the answers now in it."""
        if page_url:
            self.last_form_url[job_id] = page_url
        labels = [str(f.get("label") or "") for f in remaining_fields]
        try:
            answers = await self._read_screening_answers(cdp_url, page_url, labels)
        except Exception as exc:  # noqa: BLE001 - nice-to-have, never blocks the fill
            logger.warning("Could not read screening answers for job %s: %r", job_id, exc)
            return
        if not answers:
            return
        with db_session_factory() as session:
            job = session.get(Job, job_id)
            if job is None:
                return
            job.drafted_answers_json = json.dumps(answers)
            session.commit()
        if answers:
            await self._emit_event(
                job_id=job_id,
                stage="answers_captured",
                status=JobStatus.FILLING.value,
                message=f"Read {len(answers)} screening question(s) from the form",
                secrets=secrets,
                data={"count": len(answers)},
            )

    async def run_job(
        self, job_id: int, db_session_factory: sessionmaker
    ) -> JobStatus:
        """Execute Tier 1 -> optional Tier 2 auto-apply pipeline for a READY_FOR_REVIEW job."""
        if job_id in self._active_job_ids:
            raise ValueError(f"Auto-apply is already running for job {job_id}")
        self._active_job_ids.add(job_id)
        try:
            status = await self._run_stoppable(
                job_id, db_session_factory, self._run_job_inner(job_id, db_session_factory)
            )
            self._watch_edits(job_id, status, db_session_factory)
            return status
        finally:
            if self.telemetry is not None:
                self.telemetry.update_fill(running=False)
            self._active_job_ids.discard(job_id)

    async def _run_job_inner(self, job_id: int, db_session_factory: sessionmaker) -> JobStatus:
        if not await self._swap_job_board_for_apply_url(job_id, db_session_factory):
            return JobStatus.SKIPPED
        if await self._reject_if_closed(job_id, db_session_factory):
            return JobStatus.REJECTED
        self._transition_job(
            db_session_factory, job_id, JobStatus.FILLING, JobStatus.READY_FOR_REVIEW
        )
        return await self._execute_filling_pipeline(job_id, db_session_factory)

    def _revert_filling_sync(self, db_session_factory: sessionmaker, job_id: int) -> None:
        from app.db.models import DaemonState

        with db_session_factory() as session:
            job = session.get(Job, job_id)
            if job is not None and job.status == JobStatus.FILLING.value:
                job.transition_to(JobStatus.READY_FOR_REVIEW)
            state = session.get(DaemonState, 1)
            if state is not None and state.current_job_id == job_id:
                state.current_job_id = None
            session.commit()

    async def _run_stoppable(
        self, job_id: int, db_session_factory: sessionmaker, coro: Any
    ) -> JobStatus:
        """Run a fill as its own task so the Stop button can cancel it cleanly."""
        task = asyncio.ensure_future(coro)
        self._job_tasks[job_id] = task
        try:
            return await task
        except asyncio.CancelledError:
            self._revert_filling_sync(db_session_factory, job_id)
            current = asyncio.current_task()
            if job_id not in self._stop_requested or (current and current.cancelling()):
                raise
            await self._emit_event(
                job_id=job_id,
                stage="stopped",
                status=JobStatus.READY_FOR_REVIEW.value,
                message="Stopped by you. The browser tab stays open.",
                secrets=[],
            )
            return JobStatus.READY_FOR_REVIEW
        finally:
            self._job_tasks.pop(job_id, None)
            self._stop_requested.discard(job_id)

    def stop_all(self) -> list[int]:
        """Cancel every running fill (any tier or agent). Returns the job ids."""
        stopped = []
        for job_id, task in list(self._job_tasks.items()):
            if not task.done():
                self._stop_requested.add(job_id)
                task.cancel()
                stopped.append(job_id)
        return stopped

    def _watch_edits(self, job_id: int, status: Any, db_session_factory: sessionmaker) -> None:
        """While a filled form waits for you, save your edits step by step
        (training data). Reads only; never clicks."""
        from app.services.auto_apply import edit_watcher

        if status != JobStatus.AWAITING_SUBMIT or not edit_watcher.enabled():
            return
        cdp_url = getattr(self.browser_manager, "cdp_url", None)
        if not isinstance(cdp_url, str) or not cdp_url:
            return
        watchers = self.__dict__.setdefault("_edit_watchers", {})
        old = watchers.pop(job_id, None)
        if old is not None and old.task is not None:
            old.task.cancel()
        with db_session_factory() as session:
            job = session.get(Job, job_id)
            job_url = job.url if job is not None else None
            ats = (job.ats_type or "") if job is not None else ""
        last_target, last_url = self.last_tab.get(job_id, (None, None))
        watcher = edit_watcher.EditWatcher(
            job_id, cdp_url, job_url, last_url, last_target,
            ats=ats, host=(urlparse(job_url or "").hostname or "").lower(),
        )
        watcher.start()
        watchers[job_id] = watcher

    async def stop_edit_watch(self, job_id: int) -> None:
        """Save the step that's open and stop watching (Continue / Mark submitted)."""
        watcher = self.__dict__.get("_edit_watchers", {}).pop(job_id, None)
        if watcher is not None:
            await watcher.stop()

    def is_running(self, job_id: int) -> bool:
        """True while a fill for this job is actually in progress in this process."""
        return job_id in self._active_job_ids

    async def _reject_if_closed(self, job_id: int, db_session_factory: sessionmaker) -> bool:
        """Closed postings go to Rejected before the browser opens (no wasted fill)."""
        with db_session_factory() as session:
            job = session.get(Job, job_id)
            if job is None:
                return False
            url = self._apply_url_override.get(job_id, job.url)
            company, title = job.company, job.title
        host = (urlparse(url).hostname or "").lower()
        if not url.startswith(("http://", "https://")) or host in ("localhost", "127.0.0.1"):
            return False
        async with httpx.AsyncClient(timeout=10.0, headers={"User-Agent": "Mozilla/5.0"}) as client:
            reason = await (self._closed_reason or closed_reason)(url, client)
        if not reason:
            return False
        with db_session_factory() as session:
            job = session.get(Job, job_id)
            if job is None or job.status != JobStatus.READY_FOR_REVIEW.value:
                return False
            job.dealbreaker_reason = f"Posting closed: {reason}."
            job.transition_to(JobStatus.REJECTED)
            session.commit()
        await self._emit_event(
            job_id=job_id,
            stage="error",
            status=JobStatus.REJECTED.value,
            message=f"Skipped {company} — {title}: the posting has closed ({reason}).",
            secrets=[],
            data={"reason": "posting_closed", "url": url},
        )
        return True

    async def _swap_job_board_for_apply_url(
        self, job_id: int, db_session_factory: sessionmaker
    ) -> bool:
        """LinkedIn/Indeed pages are listings, not forms: point the job at the employer's form.

        Returns False (job moved to SKIPPED with a reason) when there is no
        employer link to follow, e.g. LinkedIn Easy Apply.
        """
        with db_session_factory() as session:
            job = session.get(Job, job_id)
            if job is None:
                raise ValueError(f"Job {job_id} not found")
            if job.status != JobStatus.READY_FOR_REVIEW.value:
                raise ValueError(
                    f"Job {job_id} must be {JobStatus.READY_FOR_REVIEW.value} "
                    f"for this action (current: {job.status})"
                )
            job_url, company, title = job.url, job.company, job.title
            location = job.location
            if not is_job_board_url(job_url) and is_job_board_skip_reason(job.dealbreaker_reason):
                job.dealbreaker_reason = None  # stale: the job already has the employer's link
                session.commit()
        if not is_job_board_url(job_url):
            return True

        async with httpx.AsyncClient(timeout=15.0, follow_redirects=True) as client:
            apply_url = await self._resolve_apply_url(
                job_url, client, company=company, title=title, location=location
            )

        with db_session_factory() as session:
            job = session.get(Job, job_id)
            if apply_url:
                taken = session.scalar(select(Job.id).where(Job.url == apply_url, Job.id != job_id))
                if taken is None:
                    job.listing_url = job.listing_url or job_url
                    job.url = apply_url
                if is_job_board_skip_reason(job.dealbreaker_reason):
                    job.dealbreaker_reason = None
                job.ats_type = detect_ats(apply_url)
                session.commit()
                if taken is not None:
                    # Same posting already scouted from the employer's board; fill that URL.
                    self._apply_url_override[job_id] = apply_url
                return True
            reason = (
                "Couldn't find this job on the company's own site (LinkedIn's link, their "
                "career board and a web search all came up empty: likely LinkedIn Easy Apply "
                "or board-only). Open the posting and apply there yourself."
            )
            job.dealbreaker_reason = reason
            job.transition_to(JobStatus.SKIPPED)
            session.commit()

        await self._emit_event(
            job_id=job_id,
            stage="error",
            status=JobStatus.SKIPPED.value,
            message=f"Skipped {company} — {title}: {reason}",
            secrets=[],
            data={"reason": "job_board_no_apply_link", "url": job_url},
        )
        return False

    # ---- failure reports ---------------------------------------------------

    _FAILURE_STAGES = {"error", "needs_input", "guardrail_triggered"}
    _EXPECTED_PAUSES = {"sign_in", "otp", "captcha", "verify_email", "email_verification"}

    def _is_failure_event(self, job_id: int, stage: str, data: dict[str, Any]) -> bool:
        """Stalls worth a report: errors, required fields left empty, a "no form"
        pause, and Workday handing over before its Review step."""
        if stage in self._FAILURE_STAGES:
            return True
        if stage == "auth_paused":
            return str(data.get("reason") or "") not in self._EXPECTED_PAUSES
        if stage == "awaiting_submit":
            t1 = getattr(self, "_last_tier1", {}).get(job_id) or {}
            return bool(
                _is_workday_page(t1.get("page_url")) and not t1.get("reached_review_step")
            )
        return False

    async def _safe_report(self, job_id: int, stage: str, reason: str, secrets: list[str]) -> None:
        import time

        now = time.monotonic()
        if now - self._last_report_at.get(job_id, -1e9) < 60:
            return  # one automatic report per job per minute
        self._last_report_at[job_id] = now
        try:
            await asyncio.wait_for(
                self.write_report(job_id, stage=stage, reason=reason, secrets=secrets), 60
            )
        except Exception as exc:  # noqa: BLE001 - reports never break a fill
            logger.warning("Failure report for job %s failed: %r", job_id, exc)

    async def write_report(
        self,
        job_id: int,
        *,
        stage: str,
        reason: str,
        user_note: str = "",
        secrets: list[str] | None = None,
        job: dict[str, Any] | None = None,
    ) -> Any:
        """Save a failure report folder for this job (see failure_report.py)."""
        t1 = self._last_tier1.get(job_id) or {}
        page_url = t1.get("page_url") or self.last_tab.get(job_id, (None, None))[1]
        info = dict(self._job_info.get(job_id) or {})
        info.update(job or {})
        info.setdefault("id", job_id)
        if secrets is None:
            host = (urlparse(str(info.get("url") or "")).hostname or "").lower()
            try:
                secrets = self._collect_known_secrets(host)
            except Exception:  # noqa: BLE001
                secrets = []
        cdp_url = getattr(self.browser_manager, "cdp_url", None)
        return await write_failure_report(
            cdp_url=cdp_url,
            page_url=page_url,
            job=info,
            reason=reason,
            stage=stage,
            trace=list(self._trace.get(job_id, [])),
            tier1=t1,
            user_note=user_note,
            secrets=secrets,
            last_target_id=self.last_tab.get(job_id, (None, None))[0],
        )

    async def _tier1_fill(self, job_id: int, **kwargs: Any) -> Any:
        """Tier 1 fill that remembers the tab it ended in, and on a reuse
        (Resume / after the agent) goes back to that tab first."""
        import inspect

        fill = self.tier1_filler.fill
        # Also on a fresh Run (after a failure): the tab this job already used
        # is continued instead of opening the posting in a new tab.
        if job_id in self.last_tab or kwargs.get("reuse_open_page"):
            last_target, last_url = self.last_tab.get(job_id, (None, None))
            try:
                params = inspect.signature(fill).parameters
            except (TypeError, ValueError):
                params = {}
            takes_any = any(p.kind is p.VAR_KEYWORD for p in params.values())
            if takes_any or "last_url" in params:
                kwargs["last_url"] = last_url
            if takes_any or "last_target_id" in params:
                kwargs["last_target_id"] = last_target
        try:
            # One frozen tab or frame must not leave the job "Filling" forever.
            result = await asyncio.wait_for(fill(**kwargs), _TIER1_TIMEOUT_S)
        except asyncio.TimeoutError as exc:
            raise RuntimeError(
                f"Tier 1 got no answer from the browser for {_TIER1_TIMEOUT_S // 60} minutes "
                "(a frozen tab or frame). Press Run auto-fill again to continue in the same tab."
            ) from exc
        self.__dict__.setdefault("_last_tier1", {})[job_id] = {
            "filled_count": getattr(result, "filled_count", None),
            "remaining_fields": getattr(result, "remaining_fields", None),
            "reached_review_step": getattr(result, "reached_review_step", None),
            "auth_pause_reason": getattr(result, "auth_pause_reason", None),
            "page_url": getattr(result, "page_url", None),
            "notes": list(getattr(result, "notes", None) or []),
        }
        target = getattr(result, "target_id", None)
        url = getattr(result, "page_url", None)
        if target or url:
            self.last_tab[job_id] = (target, url)
        return result

    async def resume_job(
        self, job_id: int, db_session_factory: sessionmaker
    ) -> JobStatus:
        """Keep filling the open tab: after a human sign-in / OTP / CAPTCHA pause
        (NEEDS_HUMAN_AUTH), or "Continue filling" on a finished fill (AWAITING_SUBMIT)
        when the page moved on or was left empty."""
        if job_id in self._active_job_ids:
            raise ValueError(f"Auto-apply is already running for job {job_id}")
        with db_session_factory() as session:
            job = session.get(Job, job_id)
            current = getattr(job.status, "value", job.status) if job is not None else None
        expected = (
            JobStatus.AWAITING_SUBMIT
            if current == JobStatus.AWAITING_SUBMIT.value
            else JobStatus.NEEDS_HUMAN_AUTH
        )
        self._active_job_ids.add(job_id)
        try:
            # You looked at (and maybe fixed) this step before pressing Continue.
            await self.stop_edit_watch(job_id)
            self._transition_job(db_session_factory, job_id, JobStatus.FILLING, expected)
            status = await self._run_stoppable(
                job_id,
                db_session_factory,
                self._execute_filling_pipeline(job_id, db_session_factory, resume=True),
            )
            self._watch_edits(job_id, status, db_session_factory)
            return status
        finally:
            if self.telemetry is not None:
                self.telemetry.update_fill(running=False)
            self._active_job_ids.discard(job_id)

    async def _execute_filling_pipeline(
        self,
        job_id: int,
        db_session_factory: sessionmaker,
        resume: bool = False,
        _workday_depth: int = 0,
    ) -> JobStatus:
        with db_session_factory() as session:
            job = session.get(Job, job_id)
            if job is None:
                raise ValueError(f"Job {job_id} not found")
            job_url = self._apply_url_override.get(job_id, job.url)
            job_title = job.title
            job_company = job.company
            raw_ats = job.ats_type
            raw_resume = job.resume_path
            raw_drafted = job.drafted_answers_json
            job_location = job.location
            self.__dict__.setdefault("_job_info", {})[job_id] = {
                "id": job_id, "company": job_company, "title": job_title,
                "url": job_url, "ats_type": raw_ats, "location": job_location,
            }

        if job_id in self._apply_url_override or raw_ats in (None, "", "generic"):
            raw_ats = detect_ats(job_url)
        ats_type: ATSType = (raw_ats or detect_ats(job_url))  # type: ignore[assignment]
        tenant_host = (urlparse(job_url).hostname or "").lower()
        secrets = self._collect_known_secrets(tenant_host)
        drafted_answers = _parse_drafted_answers(raw_drafted)
        training_data.set_current_job(job_id, ats_type, tenant_host)

        try:
            profile = profile_for_job(self.profile_store.load(), job_location, job_url)
            resume_path = self.profile_store.resolve_resume_path(raw_resume)

            await self._emit_event(
                job_id=job_id,
                stage="tier1_start",
                status=JobStatus.FILLING.value,
                message=f"Starting Tier 1 Playwright fill for {job_company} — {job_title}",
                secrets=secrets,
                data={"ats_type": ats_type, "tenant_host": tenant_host},
            )

            async with self.browser_manager.acquire_session() as cdp_url:
                tier1_result = await self._tier1_fill(
                    job_id,
                    cdp_url=cdp_url,
                    job_url=job_url,
                    ats_type=ats_type,
                    resume_path=resume_path,
                    profile=profile,
                    tenant_host=tenant_host,
                    reuse_open_page=resume,
                )

                await self._emit_event(
                    job_id=job_id,
                    stage="tier1_done",
                    status=JobStatus.FILLING.value,
                    message=(
                        f"Tier 1 filled {tier1_result.filled_count} field(s), "
                        f"{len(tier1_result.remaining_fields)} remaining"
                    ),
                    secrets=secrets,
                    data={
                        "filled_count": tier1_result.filled_count,
                        "remaining_count": len(tier1_result.remaining_fields),
                        "reached_review_step": tier1_result.reached_review_step,
                        "auth_pause_reason": tier1_result.auth_pause_reason,
                        "elapsed_ms": tier1_result.elapsed_ms,
                    },
                )

                if (
                    tier1_result.filled_count == 0
                    and not tier1_result.remaining_fields
                    and not tier1_result.reached_review_step
                    and not tier1_result.auth_pause_reason
                ):
                    # Tier 1 found no Apply button it recognised: let the agent
                    # click through to the form, then fill it deterministically.
                    if tier1_result.notes:
                        await self._emit_event(
                            job_id=job_id,
                            stage="tier1_notes",
                            status=JobStatus.FILLING.value,
                            message="Saw: " + " | ".join(tier1_result.notes[-3:]),
                            secrets=secrets,
                        )
                    navigate = getattr(self.tier2_runner, "navigate_to_form", None)
                    # Escalate: 8B agent first, then the 35B (vision) agent, and only
                    # then hand the page to the human.
                    for tier in self._tiers() if navigate is not None else ():
                        model = self._tier_model(tier)
                        if tier == 3:
                            await self._unload(self._tier_model(2))
                        await self._emit_event(
                            job_id=job_id,
                            stage="navigate_start",
                            status=JobStatus.FILLING.value,
                            message=(
                                f"Tier {tier} ({model}): no form on the page yet, "
                                "looking for the Apply / sign-in path"
                            ),
                            secrets=secrets,
                            data={"tier": tier, "model": model},
                        )
                        try:
                            nav = await navigate(
                                cdp_url=cdp_url,
                                page_url=tier1_result.page_url,
                                **_tier_kw(navigate, tier),
                            )
                            moved = bool(
                                getattr(nav, "final_url", None)
                                and nav.final_url != tier1_result.page_url
                            )
                            summary = str(getattr(nav, "summary", "") or "").strip()
                            await self._emit_event(
                                job_id=job_id,
                                stage="navigate_done",
                                status=JobStatus.FILLING.value,
                                message=(
                                    f"Tier {tier} ended on {nav.final_url}"
                                    if moved
                                    else f"Tier {tier} stayed on the same page"
                                ) + (
                                    f": {summary[:160]}"
                                    if summary.lower() not in ("", "null", "none")
                                    else ""
                                ),
                                secrets=secrets,
                                data={"tier": tier, "final_url": getattr(nav, "final_url", None)},
                            )
                        except SubmitGuardrailTriggered as guard_exc:
                            await self._emit_event(
                                job_id=job_id,
                                stage="guardrail_triggered",
                                status=JobStatus.FILLING.value,
                                message=f"Submit guardrail blocked click on {guard_exc.control_label}",
                                secrets=secrets,
                                data={"control_label": guard_exc.control_label},
                            )
                        except Exception as nav_exc:  # noqa: BLE001
                            logger.warning("Tier %s navigation agent failed: %r", tier, nav_exc)
                        tier1_result = await self._tier1_fill(
                            job_id,
                            cdp_url=cdp_url,
                            job_url=job_url,
                            ats_type=ats_type,
                            resume_path=resume_path,
                            profile=profile,
                            tenant_host=tenant_host,
                            reuse_open_page=True,
                        )
                        progressed = bool(
                            tier1_result.filled_count
                            or tier1_result.remaining_fields
                            or tier1_result.reached_review_step
                            or tier1_result.auth_pause_reason
                        )
                        await self._emit_event(
                            job_id=job_id,
                            stage="tier1_done",
                            status=JobStatus.FILLING.value,
                            message=(
                                f"After Tier {tier}: Tier 1 filled {tier1_result.filled_count} "
                                f"field(s), {len(tier1_result.remaining_fields)} remaining"
                            ),
                            secrets=secrets,
                            data={
                                "tier": tier,
                                "progressed": progressed,
                                "filled_count": tier1_result.filled_count,
                                "remaining_count": len(tier1_result.remaining_fields),
                                "reached_review_step": tier1_result.reached_review_step,
                                "auth_pause_reason": tier1_result.auth_pause_reason,
                                "elapsed_ms": tier1_result.elapsed_ms,
                            },
                        )
                        if progressed:
                            break

                if tier1_result.auth_pause_reason:
                    if tier1_result.notes:
                        await self._emit_event(
                            job_id=job_id,
                            stage="tier1_notes",
                            status=JobStatus.FILLING.value,
                            message="Steps: " + " | ".join(tier1_result.notes[-5:]),
                            secrets=secrets,
                        )
                    self._transition_job(
                        db_session_factory, job_id, JobStatus.NEEDS_HUMAN_AUTH
                    )
                    await self._emit_event(
                        job_id=job_id,
                        stage="auth_paused",
                        status=JobStatus.NEEDS_HUMAN_AUTH.value,
                        message=(
                            "Sign-in needed: no saved login worked for "
                            f"{tenant_host}. Sign in (or create the account) in the "
                            "automation browser, then press Resume."
                            if tier1_result.auth_pause_reason == "sign_in"
                            else "Email verification needed for "
                            f"{job_company}: open the email, enter the code or click the link, "
                            "then press Resume. (Save your Gmail + app password under scope "
                            "\"inbox\" to have this done for you.)"
                            if tier1_result.auth_pause_reason == "otp"
                            else f"Paused for human verification ({tier1_result.auth_pause_reason}) "
                            f"on {job_company} — {job_title}"
                        ),
                        secrets=secrets,
                        data={"reason": tier1_result.auth_pause_reason},
                    )
                    self._notify(
                        "WayPoint: Human Verification Needed",
                        f"{tier1_result.auth_pause_reason.upper()} required for {job_company} — {job_title}.",
                        secrets,
                    )
                    return JobStatus.NEEDS_HUMAN_AUTH

                if (
                    tier1_result.filled_count == 0
                    and not tier1_result.remaining_fields
                    and not tier1_result.reached_review_step
                    and _workday_depth == 0
                ):
                    # Nothing to fill: a job description page, an "Apply" button that
                    # still has to be clicked, or a sign-in wall Tier 1 didn't spot.
                    # Tier 2 on an empty page just stalls, so hand it to the human.
                    self._transition_job(
                        db_session_factory, job_id, JobStatus.NEEDS_HUMAN_AUTH
                    )
                    await self._emit_event(
                        job_id=job_id,
                        stage="auth_paused",
                        status=JobStatus.NEEDS_HUMAN_AUTH.value,
                        message=(
                            f"No application form found for {job_company} — {job_title}. "
                            "In the automation browser, click Apply (sign in if asked) until the "
                            "form shows, then press Resume."
                        ),
                        secrets=secrets,
                        data={"reason": "no_form_found"},
                    )
                    return JobStatus.NEEDS_HUMAN_AUTH

                if tier1_result.reached_review_step and not tier1_result.remaining_fields:
                    await self._capture_screening_answers(
                        job_id, db_session_factory, cdp_url, tier1_result.page_url, [], secrets
                    )
                    self._transition_job(
                        db_session_factory, job_id, JobStatus.AWAITING_SUBMIT
                    )
                    await self._emit_event(
                        job_id=job_id,
                        stage="awaiting_submit",
                        status=JobStatus.AWAITING_SUBMIT.value,
                        message=f"Ready for human review & submit ({job_company} — {job_title}); Tier 2 skipped",
                        secrets=secrets,
                        data={"tier2_skipped": True},
                    )
                    self._notify(
                        "WayPoint: Ready to Submit",
                        f"Review and submit {job_company} — {job_title} in browser.",
                        secrets,
                    )
                    return JobStatus.AWAITING_SUBMIT

                await self._emit_event(
                    job_id=job_id,
                    stage="cdp_handoff",
                    status=JobStatus.FILLING.value,
                    message="Handing off open tab over CDP to Tier 2 browser-use agent",
                    secrets=secrets,
                    data={"remaining_count": len(tier1_result.remaining_fields)},
                )

                profile_context = self.profile_store.to_llm_context()
                if getattr(profile, "job_country", None):
                    profile_context["job_country"] = profile.job_country
                    profile_context["requires_sponsorship"] = profile.requires_sponsorship
                    profile_context["authorized_to_work_in_job_country"] = (
                        profile.work_authorization_us
                        if profile.job_country == "US"
                        else profile.work_authorization_canada
                    )
                cloud_fn = getattr(self.profile_store, "to_cloud_llm_context", None)
                cloud_profile_context = (
                    cloud_fn() if callable(cloud_fn) else dict(profile_context)
                )
                if getattr(profile, "job_country", None):
                    cloud_profile_context["job_country"] = profile.job_country
                    cloud_profile_context["requires_sponsorship"] = profile.requires_sponsorship
                    cloud_profile_context["authorized_to_work_in_job_country"] = (
                        profile.work_authorization_us
                        if profile.job_country == "US"
                        else profile.work_authorization_canada
                    )
                learned_answers = self._build_learned_answers(tenant_host, ats_type)

                remaining = list(tier1_result.remaining_fields)
                guardrail_emitted = False
                tier2_result = Tier2Result(completed=True)
                try:
                    # Tiers 2 and 3: the model only picks answers (exact options),
                    # Playwright clicks them. 8B first, then the 35B for the rest.
                    tiers = self._tiers()
                    for tier in tiers:
                        if not remaining:
                            break
                        model = self._tier_model(tier)
                        if tier == 3:
                            await self._unload(self._tier_model(2))
                        await self._emit_event(
                            job_id=job_id,
                            stage=f"tier{tier}_start",
                            status=JobStatus.FILLING.value,
                            message=f"Tier {tier} ({model}) picking answers for {len(remaining)} field(s)",
                            secrets=secrets,
                            data={"tier": tier, "remaining_count": len(remaining)},
                        )
                        tier_ctx = cloud_profile_context if tier >= 4 else profile_context
                        picked = await self._pick_answers(
                            model, remaining, tier_ctx, learned_answers, drafted_answers,
                            tier=tier,
                        )
                        order = list(picked)
                        applied_idx: list[int] = []
                        if order:
                            try:
                                applied_idx = await self.tier1_filler.apply_answers(
                                    cdp_url,
                                    tier1_result.page_url,
                                    [(remaining[k], picked[k]) for k in order],
                                )
                            except Exception as exc:  # noqa: BLE001 - next tier tries
                                logger.warning("Applying Tier %s answers failed: %r", tier, exc)
                        filled = {order[k] for k in applied_idx}
                        for k in sorted(filled):
                            training_data.log_field(
                                remaining[k], picked[k], tier=tier, source="llm", model=model
                            )
                        await self._emit_event(
                            job_id=job_id,
                            stage=f"tier{tier}_done",
                            status=JobStatus.FILLING.value,
                            message=(
                                f"Tier {tier} filled {len(filled)} of {len(remaining)}"
                                + (
                                    ": " + "; ".join(
                                        str(remaining[k].get("question") or remaining[k].get("label"))[:60]
                                        for k in sorted(filled)
                                    )[:300]
                                    if filled
                                    else ""
                                )
                            ),
                            secrets=secrets,
                            data={"tier": tier, "filled": len(filled)},
                        )
                        remaining = [f for k, f in enumerate(remaining) if k not in filled]

                    # Last resort: the 35B browser agent (vision, capped, loop-guarded)
                    # for required fields that are still empty on the page.
                    still_empty = await self._safe_empty_required(cdp_url, tier1_result.page_url)
                    agent_fields = (
                        remaining
                        if still_empty is None
                        else [{"label": lbl, "required": True} for lbl in still_empty]
                    )
                    if agent_fields:
                        agent_tier = tiers[-1]
                        await self._unload(self._tier_model(2))
                        await self._emit_event(
                            job_id=job_id,
                            stage="agent_start",
                            status=JobStatus.FILLING.value,
                            message=(
                                f"Last try: Tier {agent_tier} browser agent "
                                f"({self._tier_model(agent_tier)}) for {len(agent_fields)} field(s)"
                            ),
                            secrets=secrets,
                            data={"tier": agent_tier, "remaining_count": len(agent_fields)},
                        )
                        agent_ctx = cloud_profile_context if agent_tier >= 4 else profile_context
                        if agent_tier < 4 and self.ollama_lock is not None:
                            async with self.ollama_lock:
                                tier2_result = await self.tier2_runner.run(
                                    cdp_url=cdp_url,
                                    remaining_fields=agent_fields,
                                    profile_context=agent_ctx,
                                    learned_answers=learned_answers,
                                    drafted_answers=drafted_answers,
                                    page_url=tier1_result.page_url,
                                    **_tier_kw(self.tier2_runner.run, agent_tier),
                                )
                        else:
                            tier2_result = await self.tier2_runner.run(
                                cdp_url=cdp_url,
                                remaining_fields=agent_fields,
                                profile_context=agent_ctx,
                                learned_answers=learned_answers,
                                drafted_answers=drafted_answers,
                                page_url=tier1_result.page_url,
                                **_tier_kw(self.tier2_runner.run, agent_tier),
                            )
                except SubmitGuardrailTriggered as guard_exc:
                    guardrail_emitted = True
                    await self._emit_event(
                        job_id=job_id,
                        stage="guardrail_triggered",
                        status=JobStatus.FILLING.value,
                        message=f"Submit guardrail blocked click on {guard_exc.control_label}",
                        secrets=secrets,
                        data={
                            "control_label": guard_exc.control_label,
                            "automation_id": guard_exc.automation_id,
                            "step_name": guard_exc.step_name,
                        },
                    )
                    tier2_result = Tier2Result(
                        completed=True,
                        guardrail_triggered=True,
                        guardrail_label=guard_exc.control_label,
                    )

                if tier2_result.guardrail_triggered and not guardrail_emitted:
                    await self._emit_event(
                        job_id=job_id,
                        stage="guardrail_triggered",
                        status=JobStatus.FILLING.value,
                        message=(
                            f"Submit guardrail blocked click on "
                            f"{tier2_result.guardrail_label or 'Submit'}"
                        ),
                        secrets=secrets,
                        data={"control_label": tier2_result.guardrail_label},
                    )

                await self._capture_screening_answers(
                    job_id,
                    db_session_factory,
                    cdp_url,
                    tier1_result.page_url,
                    tier1_result.remaining_fields,
                    secrets,
                )
                try:
                    login_wall = await self._page_wants_login(cdp_url, tier1_result.page_url)
                except Exception as exc:  # noqa: BLE001 - check only
                    logger.warning("Login check failed for job %s: %r", job_id, exc)
                    login_wall = False
                if login_wall:
                    # Still on a sign-in / create-account page (e.g. the agent got as
                    # far as Workday's Create Account): that's the human's, not "done".
                    self._transition_job(
                        db_session_factory, job_id, JobStatus.NEEDS_HUMAN_AUTH
                    )
                    await self._emit_event(
                        job_id=job_id,
                        stage="auth_paused",
                        status=JobStatus.NEEDS_HUMAN_AUTH.value,
                        message=(
                            f"Still on a sign-in / create-account page for {job_company}. "
                            "Sign in (or create the account) in Chrome, then press Resume."
                        ),
                        secrets=secrets,
                        data={"reason": "sign_in"},
                    )
                    return JobStatus.NEEDS_HUMAN_AUTH
                try:
                    still_empty = await self._list_empty_required(
                        cdp_url, tier1_result.page_url
                    )
                except Exception as exc:  # noqa: BLE001 - check only
                    logger.warning("Empty-field check failed for job %s: %r", job_id, exc)
                    still_empty = []
                if (
                    not still_empty
                    and not tier1_result.reached_review_step
                    and not tier2_result.guardrail_triggered
                    and _workday_depth < _MAX_WORKDAY_CONTINUES
                    and not any("stayed on" in n for n in (getattr(tier1_result, "notes", None) or []))
                    and (ats_type == "workday" or _is_workday_page(tier1_result.page_url))
                ):
                    # Workday is a wizard: this step is done, so Save and Continue
                    # to the next one. Only the Review step is "your turn".
                    await self._emit_event(
                        job_id=job_id,
                        stage="workday_next_step",
                        status=JobStatus.FILLING.value,
                        message="Step filled; saving and continuing to the next Workday step",
                        secrets=secrets,
                    )
                    return await self._execute_filling_pipeline(
                        job_id, db_session_factory, resume=True,
                        _workday_depth=_workday_depth + 1,
                    )
                self._transition_job(
                    db_session_factory, job_id, JobStatus.AWAITING_SUBMIT
                )
                refused = next(
                    (n for n in (getattr(tier1_result, "notes", None) or []) if "stayed on" in n),
                    None,
                )
                if still_empty:
                    shown = "; ".join(still_empty[:8]) + (" …" if len(still_empty) > 8 else "")
                    done_msg = (
                        f"{len(still_empty)} required field(s) still empty, fill them before "
                        f"Submit: {shown}"
                    )
                elif refused and not tier1_result.reached_review_step:
                    # Not "ready": Workday bounced Save and Continue. Say why.
                    done_msg = (
                        f"{refused}. Fix that field in Chrome, then press Resume to carry on."
                    )
                    still_empty = [refused]
                else:
                    done_msg = f"Ready for human review & submit ({job_company} — {job_title})"
                await self._emit_event(
                    job_id=job_id,
                    stage="needs_input" if still_empty else "awaiting_submit",
                    status=JobStatus.AWAITING_SUBMIT.value,
                    message=done_msg,
                    secrets=secrets,
                    data={
                        "still_empty": still_empty,
                        "tier2_skipped": False,
                        "guardrail_triggered": tier2_result.guardrail_triggered,
                        "actions_taken": tier2_result.actions_taken,
                        "summary": tier2_result.summary,
                    },
                )
                self._notify(
                    "WayPoint: Ready to Submit",
                    f"Review and submit {job_company} — {job_title} in browser.",
                    secrets,
                )
                return JobStatus.AWAITING_SUBMIT

        except Exception as exc:
            with db_session_factory() as session:
                job = session.get(Job, job_id)
                if job is not None and job.status == JobStatus.FILLING.value:
                    job.transition_to(JobStatus.READY_FOR_REVIEW)
                    session.commit()

            await self._emit_event(
                job_id=job_id,
                stage="error",
                status=JobStatus.READY_FOR_REVIEW.value,
                message=f"Auto-apply failed for {job_company} — {job_title}: {exc}",
                secrets=secrets,
                data={"error_type": type(exc).__name__},
            )
            raise


    async def update_screening_answers(
        self, job_id: int, db_session_factory: sessionmaker, answers: list[dict[str, Any]]
    ) -> list[str]:
        """Write the human's edited answers into the open form and save them."""
        with db_session_factory() as session:
            job = session.get(Job, job_id)
            if job is None:
                raise ValueError(f"Job {job_id} not found")
            if job.status != JobStatus.AWAITING_SUBMIT.value:
                raise ValueError(
                    "The form isn't open in the browser any more. Run auto-fill again to edit answers."
                )
        applied = await self._apply_screening_answers(
            self.browser_manager.cdp_url, self.last_form_url.get(job_id), answers
        )
        with db_session_factory() as session:
            job = session.get(Job, job_id)
            job.drafted_answers_json = json.dumps(answers)
            session.commit()
        training_data.log_final_answers(
            job_id,
            (
                {"label": a.get("question") or a.get("label"), "answer": a.get("answer")}
                for a in answers
                if isinstance(a, dict)
            ),
            how="ui_edit",
        )
        return applied


_MAX_WORKDAY_CONTINUES = 8
_TIER1_TIMEOUT_S = 600


def _is_workday_page(url: str | None) -> bool:
    host = (urlparse(url or "").hostname or "").lower()
    return host.endswith(("myworkdayjobs.com", "myworkdaysite.com"))
