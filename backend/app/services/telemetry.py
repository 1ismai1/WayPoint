from __future__ import annotations

import asyncio
import time
from collections import deque
from collections.abc import AsyncIterator
from datetime import datetime, timezone
from typing import Any

import httpx

from app.services.gemini_client import GeminiClient


class TelemetryBus:
    """Unified behind-the-scenes state & SSE event bus for Scout, Grader, Ollama, and Auto-Fill."""

    def __init__(self, ollama_base_url: str = "http://localhost:11434") -> None:
        self.ollama_base_url = ollama_base_url.rstrip("/")
        self._seq = 0
        self._subscribers: set[asyncio.Queue[dict[str, Any]]] = set()
        self.recent_events: deque[dict[str, Any]] = deque(maxlen=60)

        self.phase: str = "idle"
        self.scout: dict[str, Any] = {
            "running": False,
            "total_found": 0,
            "inserted": 0,
            "duplicates": 0,
            "sources": {},
            "message": "Idle",
        }
        self.grading: dict[str, Any] = {
            "running": False,
            "done": 0,
            "total": 0,
            "current_job_id": None,
            "current_company": None,
            "current_title": None,
            "avg_s_per_job": None,
            "eta_seconds": None,
            "model": None,
            "last_verdict": None,
        }
        self.fill: dict[str, Any] = {
            "running": False,
            "job_id": None,
            "company": None,
            "stage": None,
            "tier": None,
            "fields_filled": 0,
            "fields_total": 0,
            "current_selector": None,
            "started_at": None,
            "last_progress_at": None,
            "stall_seconds": 0.0,
            "stalled": False,
        }
        self.ollama: dict[str, Any] = {
            "reachable": None,
            "loaded_models": [],
            "cold_loading": False,
            "load_elapsed_s": 0.0,
        }
        self._grade_durations: deque[float] = deque(maxlen=12)
        self._fill_started_mono: float | None = None
        self._fill_progress_mono: float | None = None
        self._stall_emitted_for_step: bool = False
        self._ollama_wait_started_mono: float | None = None

    def _recompute_phase(self) -> None:
        if self.fill["running"]:
            self.phase = "filling"
        elif self.grading["running"]:
            self.phase = "grading"
        elif self.scout["running"]:
            self.phase = "scouting"
        elif self.phase not in ("paused", "error"):
            self.phase = "idle"

    def publish(
        self,
        category: str,
        stage: str,
        message: str,
        data: dict[str, Any] | None = None,
    ) -> dict[str, Any]:
        """Record and fan out a telemetry event without ever failing on slow subscribers."""
        self._seq += 1
        event = {
            "id": self._seq,
            "timestamp": datetime.now(timezone.utc).isoformat(),
            "category": category,
            "stage": stage,
            "message": message,
            "data": dict(data or {}),
        }
        if category in ("grader", "fill"):
            # Live Gemini counters, so the console updates without a page refresh.
            event["data"].setdefault("gemini", self.gemini_state())
        self.recent_events.append(event)
        for queue in list(self._subscribers):
            if queue.full():
                try:
                    queue.get_nowait()
                except asyncio.QueueEmpty:
                    pass
            try:
                queue.put_nowait(event)
            except asyncio.QueueFull:
                pass
        return event

    # ---- Scout telemetry ----------------------------------------------------

    def start_scout(self) -> None:
        self.scout = {
            "running": True,
            "total_found": 0,
            "inserted": 0,
            "duplicates": 0,
            "sources": {},
            "message": "Scanning job sources...",
        }
        self._recompute_phase()
        self.publish("scout", "scout_start", "Started scouting job feeds")

    def record_scout_source(self, source: str, count: int) -> None:
        sources = dict(self.scout["sources"])
        sources[source] = sources.get(source, 0) + count
        self.scout["sources"] = sources
        self.scout["total_found"] = sum(sources.values())
        self.scout["message"] = f"{self.scout['total_found']} jobs found so far ({source} +{count})"
        self.publish(
            "scout",
            "scout_progress",
            self.scout["message"],
            {
                "source": source,
                "count": count,
                "total_found": self.scout["total_found"],
                "sources": sources,
            },
        )

    def finish_scout(self, inserted: int, duplicates: int, errors: list[str] | None = None) -> None:
        self.scout["running"] = False
        self.scout["inserted"] = inserted
        self.scout["duplicates"] = duplicates
        self.scout["message"] = (
            f"Scout done: {self.scout['total_found']} found, {inserted} new, {duplicates} dupes"
        )
        self._recompute_phase()
        self.publish(
            "scout",
            "scout_done",
            self.scout["message"],
            {"inserted": inserted, "duplicates": duplicates, "errors": list(errors or [])},
        )

    # ---- Grading telemetry --------------------------------------------------

    def start_grading(self, total: int, model: str | None = None) -> None:
        self._grade_durations.clear()
        self.grading = {
            "running": True,
            "done": 0,
            "total": total,
            "current_job_id": None,
            "current_company": None,
            "current_title": None,
            "avg_s_per_job": None,
            "eta_seconds": None,
            "model": model,
            "last_verdict": None,
        }
        self._ollama_wait_started_mono = time.monotonic()
        self._recompute_phase()
        self.publish(
            "grader",
            "grade_start",
            f"Grading {total} job(s)..." if total else "No ungraded jobs in queue",
            {"done": 0, "total": total, "model": model},
        )

    def record_grade_start(
        self, index: int, total: int, job_id: int, company: str, title: str
    ) -> None:
        self.grading["current_job_id"] = job_id
        self.grading["current_company"] = company
        self.grading["current_title"] = title
        self._ollama_wait_started_mono = time.monotonic()
        self.publish(
            "grader",
            "grade_item_start",
            f"[{index}/{total}] Grading {company} — {title}",
            {"index": index, "total": total, "job_id": job_id, "company": company, "title": title},
        )

    def record_grade_tick(
        self,
        done: int,
        total: int,
        elapsed_s: float,
        *,
        job_id: int | None = None,
        company: str | None = None,
        score: int | None = None,
        decision: str | None = None,
    ) -> None:
        if elapsed_s > 0:
            self._grade_durations.append(elapsed_s)
        avg = (
            round(sum(self._grade_durations) / len(self._grade_durations), 2)
            if self._grade_durations
            else None
        )
        remaining = max(0, total - done)
        eta = round(remaining * avg) if avg is not None else None
        self.grading["done"] = done
        self.grading["total"] = total
        self.grading["avg_s_per_job"] = avg
        self.grading["eta_seconds"] = eta
        if company is not None and score is not None:
            self.grading["last_verdict"] = f"{company}: {score}/100 ({decision})"
        self._ollama_wait_started_mono = None
        self.ollama["cold_loading"] = False
        self.ollama["load_elapsed_s"] = 0.0
        eta_str = f" · ~{eta}s left" if eta is not None and remaining > 0 else ""
        self.publish(
            "grader",
            "grade_progress",
            f"{done}/{total} jobs graded{eta_str}",
            {
                "done": done,
                "total": total,
                "avg_s_per_job": avg,
                "eta_seconds": eta,
                "job_id": job_id,
                "score": score,
                "decision": decision,
            },
        )

    def finish_grading(self) -> None:
        self.grading["running"] = False
        self.grading["eta_seconds"] = 0
        self.grading["current_job_id"] = None
        self._ollama_wait_started_mono = None
        self.ollama["cold_loading"] = False
        self.ollama["load_elapsed_s"] = 0.0
        self._recompute_phase()
        self.publish(
            "grader",
            "grade_done",
            f"Grading complete ({self.grading['done']}/{self.grading['total']})",
            {"done": self.grading["done"], "total": self.grading["total"]},
        )

    # ---- Auto-fill & Stall Watchdog -----------------------------------------

    def update_fill(
        self,
        *,
        running: bool,
        job_id: int | None = None,
        company: str | None = None,
        stage: str | None = None,
        tier: int | None = None,
        fields_filled: int | None = None,
        fields_total: int | None = None,
        current_selector: str | None = None,
    ) -> None:
        now_mono = time.monotonic()
        now_iso = datetime.now(timezone.utc).isoformat()
        if running and not self.fill["running"]:
            self._fill_started_mono = now_mono
            self.fill["started_at"] = now_iso
        self.fill["running"] = running
        if job_id is not None:
            self.fill["job_id"] = job_id
        if company is not None:
            self.fill["company"] = company
        if stage is not None:
            self.fill["stage"] = stage
        if tier is not None:
            self.fill["tier"] = tier
        if fields_filled is not None:
            self.fill["fields_filled"] = fields_filled
        if fields_total is not None:
            self.fill["fields_total"] = fields_total
        if current_selector is not None:
            self.fill["current_selector"] = current_selector
        if running:
            self._fill_progress_mono = now_mono
            self.fill["last_progress_at"] = now_iso
            self.fill["stall_seconds"] = 0.0
            self.fill["stalled"] = False
            self._stall_emitted_for_step = False
        else:
            self._fill_started_mono = None
            self._fill_progress_mono = None
            self.fill["stall_seconds"] = 0.0
            self.fill["stalled"] = False
            self._stall_emitted_for_step = False
        self._recompute_phase()

    def check_stall(self, threshold_s: float = 20.0) -> bool:
        """Flag stalled fills or long Ollama cold loads without mutating unrelated state."""
        now_mono = time.monotonic()
        if self._ollama_wait_started_mono is not None:
            load_elapsed = round(now_mono - self._ollama_wait_started_mono, 1)
            self.ollama["load_elapsed_s"] = load_elapsed
            self.ollama["cold_loading"] = load_elapsed >= 15.0
        if not self.fill["running"] or self._fill_progress_mono is None:
            return False
        stall_s = round(now_mono - self._fill_progress_mono, 1)
        self.fill["stall_seconds"] = stall_s
        if stall_s >= threshold_s:
            self.fill["stalled"] = True
            if not self._stall_emitted_for_step:
                self._stall_emitted_for_step = True
                self.publish(
                    "warn",
                    "stall_warning",
                    f"Auto-fill stalled {stall_s:.0f}s on stage '{self.fill.get('stage') or 'unknown'}'",
                    {
                        "job_id": self.fill.get("job_id"),
                        "stage": self.fill.get("stage"),
                        "selector": self.fill.get("current_selector"),
                        "stall_seconds": stall_s,
                    },
                )
            return True
        return False

    async def probe_ollama_ps(self) -> dict[str, Any]:
        """Fetch live Ollama loaded models via /api/ps with a short timeout."""
        try:
            async with httpx.AsyncClient(timeout=2.0, trust_env=False) as client:
                resp = await client.get(f"{self.ollama_base_url}/api/ps")
                resp.raise_for_status()
                models = resp.json().get("models") or []
                self.ollama["reachable"] = True
                self.ollama["loaded_models"] = [
                    {
                        "name": m.get("name"),
                        "size_vram": m.get("size_vram"),
                        "size": m.get("size"),
                    }
                    for m in models
                    if isinstance(m, dict)
                ]
        except Exception:  # noqa: BLE001
            self.ollama["reachable"] = False
            self.ollama["loaded_models"] = []
        return dict(self.ollama)

    def snapshot(self) -> dict[str, Any]:
        self.check_stall()
        return {
            "phase": self.phase,
            "scout": dict(self.scout),
            "grading": dict(self.grading),
            "fill": dict(self.fill),
            "ollama": dict(self.ollama),
            "gemini": self.gemini_state(),
            "recent_events": list(self.recent_events),
        }

    @staticmethod
    def gemini_state() -> dict[str, Any]:
        return {
                "daily_requests": GeminiClient.daily_request_count(),
                "daily_limit": GeminiClient.DAILY_FREE_LIMIT,
                "input_tokens": GeminiClient.daily_usage()["input_tokens"],
                "output_tokens": GeminiClient.daily_usage()["output_tokens"],
                "free": GeminiClient.free_usage(),
                "active_key": (
                    "free" if GeminiClient._free_available() else "paid"
                ),
                "last_key_used": GeminiClient.last_key_used,
        }

    async def subscribe(self) -> AsyncIterator[dict[str, Any]]:
        """Yield live telemetry events with 5s heartbeats so clients notice disconnects."""
        queue: asyncio.Queue[dict[str, Any]] = asyncio.Queue(maxsize=200)
        self._subscribers.add(queue)
        try:
            while True:
                try:
                    yield await asyncio.wait_for(queue.get(), timeout=5.0)
                except asyncio.TimeoutError:
                    self.check_stall()
                    yield {
                        "id": self._seq,
                        "timestamp": datetime.now(timezone.utc).isoformat(),
                        "category": "heartbeat",
                        "stage": "heartbeat",
                        "message": "",
                        "data": {
                            "phase": self.phase,
                            "fill_stalled": self.fill["stalled"],
                            "gemini": self.gemini_state(),
                        },
                    }
        finally:
            self._subscribers.discard(queue)
