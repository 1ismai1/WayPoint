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
        reader = getattr(credential_store, "_read_keyring_scope", None)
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

    async def _space(self) -> None:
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
                resp = await client.post(
                    f"{_BASE}/models/{name}:generateContent",
                    json=body,
                    headers={"x-goog-api-key": self.api_key},
                )
                if resp.status_code == 404 and name != _FALLBACK_MODEL:
                    logger.warning("Gemini model %s not found, using %s", name, _FALLBACK_MODEL)
                    name = _FALLBACK_MODEL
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
