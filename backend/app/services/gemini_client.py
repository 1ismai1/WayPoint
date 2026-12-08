"""Optional cloud Tier 4: Google Gemini (free API key from aistudio.google.com/apikey).

Used only after the local tiers (8B, 35B) fail, and only when a key is saved:
Profile -> Credentials, scope "gemini", password = the API key (email anything).
Same chat_json() shape as OllamaClient, so llm_fill can use either.
"""

from __future__ import annotations

import asyncio
import logging
import re
import time
import weakref
from datetime import datetime, timezone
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


class GeminiClient:
    """Minimal Gemini generateContent client with a request spacer and 429 backoff."""

    _last_call = 0.0  # shared by all instances: one fill runs at a time
    _locks: weakref.WeakKeyDictionary[asyncio.AbstractEventLoop, asyncio.Lock] = (
        weakref.WeakKeyDictionary()
    )
    _daily_date: str = ""
    _daily_requests: int = 0
    DAILY_FREE_LIMIT: int = 500

    def __init__(
        self,
        api_key: str,
        model: str,
        min_interval_s: float = 4.5,  # free tier ~15 requests/min
        max_attempts: int = 4,
        transport: httpx.AsyncBaseTransport | None = None,
    ) -> None:
        self.api_key = api_key
        self.model = model
        self.min_interval_s = min_interval_s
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
        cls._daily_requests += 1
        return cls._daily_requests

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
        async with httpx.AsyncClient(
            timeout=httpx.Timeout(120.0, connect=15.0), transport=self._transport
        ) as client:
            for attempt in range(self.max_attempts):
                await self._space()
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
        self.model = str(getattr(settings, "gemini_model", "") or _FALLBACK_MODEL)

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
