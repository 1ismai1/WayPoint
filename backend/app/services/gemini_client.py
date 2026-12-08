"""Optional cloud Tier 4: Google Gemini (free API key from aistudio.google.com/apikey).

Used only after the local tiers (8B, 35B) fail, and only when a key is saved:
Profile -> Credentials, scope "gemini", password = the API key (email anything).
Same chat_json() shape as OllamaClient, so llm_fill can use either.
"""

from __future__ import annotations

import asyncio
import json
import logging
import re
import time
import weakref
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx

from app.services.llm_client import extract_json_dict

logger = logging.getLogger(__name__)

GEMINI_SCOPE = "gemini"
_BASE = "https://generativelanguage.googleapis.com/v1beta"
_FALLBACK_MODEL = "gemini-flash-latest"
_RETRY_STATUSES = {429, 500, 503}


def gemini_api_key(credential_store: Any, settings: Any = None) -> str | None:
    """The saved key, or None. Never falls back to a site login."""
    try:
        reader = getattr(credential_store, "get_exact_credentials", None) or getattr(
            credential_store, "_read_keyring_scope", None
        )
        creds = reader(GEMINI_SCOPE) if reader is not None else None
        if creds and creds[1].strip():
            return creds[1].strip()
    except Exception:  # noqa: BLE001 - no keyring = no Tier 4
        pass
    key = str(getattr(settings, "gemini_api_key", "") or "").strip()
    return key or None


def _retry_delay(resp: httpx.Response, attempt: int) -> float:
    """Seconds to wait: Google's RetryInfo when given, else exponential."""
    try:
        for detail in resp.json().get("error", {}).get("details", []):
            m = re.match(r"(\d+(?:\.\d+)?)s", str(detail.get("retryDelay", "")))
            if m:
                return min(float(m.group(1)) + 1, 65.0)
    except Exception:  # noqa: BLE001
        pass
    return min(5.0 * (2**attempt), 60.0)


class GeminiDailyCapReached(RuntimeError):
    """WayPoint's own daily Gemini request cap (GEMINI_DAILY_CAP) was hit."""


class GeminiClient:
    """Minimal Gemini generateContent client with a request spacer and 429 backoff."""

    _last_call = 0.0  # shared by all instances: one fill runs at a time
    _locks: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Lock] = (
        weakref.WeakKeyDictionary()
    )
    _daily_date: str = ""
    _daily_requests: int = 0
    _daily_in_tokens: int = 0
    _daily_out_tokens: int = 0
    # Backstop cap on requests per UTC day (GEMINI_DAILY_CAP); 0 = no cap.
    DAILY_FREE_LIMIT: int = 500
    MIN_INTERVAL_S: float = 4.5  # GEMINI_MIN_INTERVAL_S; free tier ~15 requests/min
    _usage_path: Path | None = None
    # Optional free-tier key (GEMINI_FREE_API_KEY), tried before the billed key.
    FREE_KEY: str = ""
    FREE_DAILY_LIMIT: int = 500
    FREE_MIN_INTERVAL_S: float = 4.5
    _free_date: str = ""
    _free_requests: int = 0
    _free_exhausted_date: str = ""
    _free_last_call = 0.0
    last_key_used: str = ""  # "free" | "paid" (shown in the console)

    @classmethod
    def configure_free_key(
        cls, key: str, daily_limit: int = 500, min_interval_s: float = 4.5
    ) -> None:
        cls.FREE_KEY = (key or "").strip()
        cls.FREE_DAILY_LIMIT = max(0, int(daily_limit))
        cls.FREE_MIN_INTERVAL_S = max(0.0, float(min_interval_s))
        cls._load_free_usage()

    @classmethod
    def _today(cls) -> str:
        return datetime.now(timezone.utc).strftime("%Y-%m-%d")

    @classmethod
    def free_usage(cls) -> dict[str, Any]:
        today = cls._today()
        used = cls._free_requests if cls._free_date == today else 0
        return {
            "configured": bool(cls.FREE_KEY),
            "requests": used,
            "limit": cls.FREE_DAILY_LIMIT,
            "exhausted": cls._free_exhausted_date == today
            or (cls.FREE_DAILY_LIMIT and used >= cls.FREE_DAILY_LIMIT),
        }

    @classmethod
    def _free_available(cls) -> bool:
        return bool(cls.FREE_KEY) and not cls.free_usage()["exhausted"]

    @classmethod
    def _bump_free(cls) -> None:
        today = cls._today()
        if cls._free_date != today:
            cls._free_date, cls._free_requests = today, 0
        cls._free_requests += 1
        cls._save_usage()

    @classmethod
    def _load_free_usage(cls) -> None:
        if cls._usage_path is None:
            return
        try:
            data = json.loads(cls._usage_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        free = data.get("free") or {}
        if free.get("date") == cls._today():
            cls._free_date = free["date"]
            cls._free_requests = int(free.get("requests") or 0)
            if free.get("exhausted"):
                cls._free_exhausted_date = free["date"]

    @classmethod
    def configure(
        cls, daily_cap: int, min_interval_s: float, usage_path: Path | None = None
    ) -> None:
        """Apply .env limits and load today's request count (survives restarts)."""
        cls.DAILY_FREE_LIMIT = max(0, int(daily_cap))
        cls.MIN_INTERVAL_S = max(0.0, float(min_interval_s))
        cls._usage_path = usage_path
        if usage_path is None:
            return
        try:
            data = json.loads(usage_path.read_text(encoding="utf-8"))
        except (OSError, ValueError):
            return
        if data.get("date") == datetime.now(timezone.utc).strftime("%Y-%m-%d"):
            cls._daily_date = data["date"]
            cls._daily_requests = int(data.get("requests") or 0)
            cls._daily_in_tokens = int(data.get("input_tokens") or 0)
            cls._daily_out_tokens = int(data.get("output_tokens") or 0)

    @classmethod
    def daily_usage(cls) -> dict[str, int]:
        cls.daily_request_count()
        return {
            "requests": cls.daily_request_count(),
            "input_tokens": cls._daily_in_tokens if cls._daily_date else 0,
            "output_tokens": cls._daily_out_tokens if cls._daily_date else 0,
            "cap": cls.DAILY_FREE_LIMIT,
        }

    @classmethod
    def _save_usage(cls) -> None:
        if cls._usage_path is None:
            return
        try:
            cls._usage_path.write_text(
                json.dumps(
                    {
                        "date": cls._daily_date,
                        "requests": cls._daily_requests,
                        "input_tokens": cls._daily_in_tokens,
                        "output_tokens": cls._daily_out_tokens,
                        "free": {
                            "date": cls._free_date,
                            "requests": cls._free_requests,
                            "exhausted": cls._free_exhausted_date == cls._free_date != "",
                        },
                    }
                ),
                encoding="utf-8",
            )
        except OSError:
            pass

    @classmethod
    def _check_cap(cls) -> None:
        cap = cls.DAILY_FREE_LIMIT
        if cap and cls.daily_request_count() >= cap:
            raise GeminiDailyCapReached(
                f"Daily Gemini cap reached ({cap} requests today). It resets at 7 PM Toronto "
                "time (midnight UTC); raise GEMINI_DAILY_CAP in backend/.env to allow more."
            )

    @classmethod
    def _add_tokens(cls, usage: dict[str, Any] | None) -> None:
        if not usage:
            return
        cls._daily_in_tokens += int(usage.get("promptTokenCount") or 0)
        cls._daily_out_tokens += int(usage.get("candidatesTokenCount") or 0) + int(
            usage.get("thoughtsTokenCount") or 0
        )
        cls._save_usage()

    def __init__(
        self,
        api_key: str,
        model: str,
        min_interval_s: float | None = None,  # None = GEMINI_MIN_INTERVAL_S
        max_attempts: int = 4,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.api_key = api_key
        self.model = model
        self.min_interval_s = GeminiClient.MIN_INTERVAL_S if min_interval_s is None else min_interval_s
        self.max_attempts = max_attempts
        self._transport = transport

    @classmethod
    def daily_request_count(cls) -> int:
        today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        if cls._daily_date != today:
            return 0
        return cls._daily_requests

    @classmethod
    def _bump_daily_count(cls) -> int:
        today = datetime.now(timezone.utc).strftime("%Y-%m-%d")
        if cls._daily_date != today:
            cls._daily_date = today
            cls._daily_requests = 0
            cls._daily_in_tokens = 0
            cls._daily_out_tokens = 0
        cls._daily_requests += 1
        cls._save_usage()
        return cls._daily_requests

    async def _try_free_key(self, body: dict[str, Any], name: str) -> dict[str, Any] | None:
        """One attempt with the free-tier key; None = use the billed key instead."""
        loop = asyncio.get_running_loop()
        lock = GeminiClient._locks.get(loop)
        if lock is None:
            lock = asyncio.Lock()
            GeminiClient._locks[loop] = lock
        async with lock:
            wait = GeminiClient._free_last_call + GeminiClient.FREE_MIN_INTERVAL_S - time.monotonic()
            if wait > 0:
                await asyncio.sleep(wait)
            GeminiClient._free_last_call = time.monotonic()
        try:
            async with httpx.AsyncClient(
                timeout=httpx.Timeout(120.0, connect=15.0), transport=self._transport
            ) as client:
                resp = await client.post(
                    f"{_BASE}/models/{name}:generateContent",
                    json=body,
                    headers={"x-goog-api-key": GeminiClient.FREE_KEY},
                )
        except (httpx.TimeoutException, httpx.ConnectError):
            return None
        GeminiClient._bump_free()
        if resp.status_code == 429:
            text = resp.text.lower()
            if "perday" in text or "per day" in text or "requests_per_day" in text:
                GeminiClient._free_exhausted_date = GeminiClient._today()
                GeminiClient._save_usage()
                logger.info("Free Gemini key used up for today; switching to the billed key")
            return None
        if resp.status_code >= 400:
            logger.info("Free Gemini key got %s; using the billed key", resp.status_code)
            return None
        try:
            data = resp.json()
            parts = ((data.get("candidates") or [{}])[0].get("content") or {}).get("parts") or []
            text_out = "".join(str(p.get("text") or "") for p in parts if not p.get("thought"))
            if not text_out.strip():
                return None
            parsed = extract_json_dict(text_out)
        except Exception:  # noqa: BLE001 - let the billed key try
            return None
        GeminiClient.last_key_used = "free"
        return parsed

    async def _space(self) -> None:
        loop = asyncio.get_running_loop()
        lock = GeminiClient._locks.get(loop)
        if lock is None:
            lock = asyncio.Lock()
            GeminiClient._locks[loop] = lock
        async with lock:
            wait = GeminiClient._last_call + self.min_interval_s - time.monotonic()
            if wait > 0:
                await asyncio.sleep(wait)
            GeminiClient._last_call = time.monotonic()

    async def chat_json(
        self,
        prompt: str,
        system: str,
        model: str | None = None,
        schema_hint: str | None = None,
    ) -> dict[str, Any]:
        if schema_hint:
            system = f"{system}\n\nReturn a single valid JSON object matching this schema:\n{schema_hint}"
        body = {
            "system_instruction": {"parts": [{"text": system}]},
            "contents": [{"role": "user", "parts": [{"text": prompt}]}],
            "generationConfig": {"responseMimeType": "application/json", "temperature": 0.0},
        }
        name = model or self.model
        if GeminiClient._free_available() and GeminiClient.FREE_KEY != self.api_key:
            free_out = await self._try_free_key(body, name)
            if free_out is not None:
                return free_out
        async with httpx.AsyncClient(
            timeout=httpx.Timeout(120.0, connect=15.0), transport=self._transport
        ) as client:
            for attempt in range(self.max_attempts):
                await self._space()
                self._check_cap()
                try:
                    resp = await client.post(
                        f"{_BASE}/models/{name}:generateContent",
                        json=body,
                        headers={"x-goog-api-key": self.api_key},
                    )
                    self._bump_daily_count()
                except (httpx.TimeoutException, httpx.ConnectError) as exc:
                    if attempt + 1 < self.max_attempts:
                        delay = min(5.0 * (2**attempt), 30.0)
                        logger.info("Gemini transport error (%s), retrying in %.0fs", type(exc).__name__, delay)
                        await asyncio.sleep(delay)
                        continue
                    raise RuntimeError(f"Gemini API transport error: {type(exc).__name__}") from exc
                if resp.status_code == 404 and name != _FALLBACK_MODEL:
                    logger.warning("Gemini model %s not found, switching to %s", name, _FALLBACK_MODEL)
                    name = _FALLBACK_MODEL
                    self.model = _FALLBACK_MODEL
                    continue
                if resp.status_code in _RETRY_STATUSES and attempt + 1 < self.max_attempts:
                    delay = _retry_delay(resp, attempt)
                    logger.info("Gemini %s, retrying in %.0fs", resp.status_code, delay)
                    await asyncio.sleep(delay)
                    continue
                if resp.status_code >= 400:
                    # Never echo the request (it carries the key header); status only.
                    raise RuntimeError(f"Gemini API error {resp.status_code}")
                data = resp.json()
                self._add_tokens(data.get("usageMetadata"))
                GeminiClient.last_key_used = "paid"
                parts = (
                    ((data.get("candidates") or [{}])[0].get("content") or {}).get("parts") or []
                )
                text = "".join(str(p.get("text") or "") for p in parts if not p.get("thought"))
                if not text.strip():
                    raise ValueError("Gemini returned an empty response.")
                return extract_json_dict(text)
        raise RuntimeError("Gemini API kept failing")


class GeminiGrader:
    """Gatekeeper LLM client that grades jobs with Gemini (GRADING_PROVIDER=gemini).

    Same chat_json() shape as OllamaClient. The key is looked up on every call, so
    one saved after startup works without a restart. Shares GeminiClient's request
    spacing (~15/min) and daily counter with auto-fill.
    """

    def __init__(self, settings: Any, credential_store: Any) -> None:
        self._settings = settings  # not "settings": Gatekeeper reads an Ollama model name from that
        self._credential_store = credential_store
        self.model = str(
            getattr(settings, "gemini_grading_model", "")
            or getattr(settings, "gemini_model", "")
            or _FALLBACK_MODEL
        )

    async def chat_json(
        self,
        prompt: str,
        system: str,
        model: str | None = None,  # an Ollama name from the caller; ignored
        schema_hint: str | None = None,
    ) -> dict[str, Any]:
        key = gemini_api_key(self._credential_store, self._settings)
        if not key:
            raise RuntimeError(
                "GRADING_PROVIDER=gemini but no Gemini key: add one in Profile -> Credentials "
                "(scope gemini) or GEMINI_API_KEY in backend/.env."
            )
        client = GeminiClient(api_key=key, model=self.model)
        try:
            return await client.chat_json(prompt=prompt, system=system, schema_hint=schema_hint)
        finally:
            self.model = client.model  # keep a 404 fallback for the next job
