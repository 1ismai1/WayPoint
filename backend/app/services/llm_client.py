from __future__ import annotations

import json
import re
from typing import Any
from urllib.parse import urlparse

import httpx

from app.config import Settings
from app.config import settings as default_settings

_THINK_BLOCK_RE = re.compile(r"<think>.*?</think>", re.IGNORECASE | re.DOTALL)
_CODE_FENCE_RE = re.compile(r"```(?:json)?\s*(.*?)\s*```", re.IGNORECASE | re.DOTALL)


def _validate_loopback_url(base_url: str) -> str:
    """Enforce loopback-only Ollama endpoints; reject all remote/cloud URLs."""
    parsed = urlparse((base_url or "").strip())
    if parsed.scheme not in {"http", "https"} or parsed.hostname not in {
        "localhost",
        "127.0.0.1",
    }:
        raise ValueError(
            "OllamaClient requires a loopback URL (localhost or 127.0.0.1) — cloud LLM endpoints are disallowed."
        )
    return base_url.strip().rstrip("/")


def extract_json_dict(raw_text: str) -> dict[str, Any]:
    """Extract a JSON object from raw, think-tagged, fenced, or prose-wrapped LLM output."""
    cleaned = _THINK_BLOCK_RE.sub("", raw_text or "").strip()

    for match in _CODE_FENCE_RE.finditer(cleaned):
        candidate = match.group(1).strip()
        try:
            parsed = json.loads(candidate)
            if isinstance(parsed, dict):
                return parsed
        except json.JSONDecodeError:
            continue

    try:
        parsed = json.loads(cleaned)
        if isinstance(parsed, dict):
            return parsed
    except json.JSONDecodeError:
        pass

    decoder = json.JSONDecoder()
    for idx, ch in enumerate(cleaned):
        if ch != "{":
            continue
        try:
            parsed, _ = decoder.raw_decode(cleaned, idx)
            if isinstance(parsed, dict):
                return parsed
        except json.JSONDecodeError:
            continue

    raise ValueError("Failed to parse JSON object from Ollama response.")


class OllamaClient:
    """Pure local-only Ollama chat client using /api/chat with zero cloud keys."""

    def __init__(self, settings: Settings | None = None) -> None:
        self.settings = settings or default_settings
        self.base_url = _validate_loopback_url(self.settings.ollama_base_url)

    async def chat_json(
        self,
        prompt: str,
        system: str,
        model: str | None = None,
        schema_hint: str | None = None,
    ) -> dict[str, Any]:
        """Send a non-streaming JSON chat request to local Ollama and parse the JSON dict."""
        base_url = _validate_loopback_url(self.settings.ollama_base_url)
        system_content = system
        if schema_hint:
            system_content = (
                f"{system}\n\nReturn a single valid JSON object matching this schema:\n{schema_hint}"
            )

        payload = {
            "model": model or self.settings.ollama_reasoning_model,
            "messages": [
                {"role": "system", "content": system_content},
                {"role": "user", "content": prompt},
            ],
            "stream": False,
            "format": "json",
            # qwen3/qwen4 "think" by default: minutes of hidden reasoning per job
            # for a JSON scoring task. Ignored by models that don't think.
            "think": False,
            "keep_alive": self.settings.ollama_keep_alive,
            "options": {
                "num_ctx": self.settings.ollama_num_ctx,
                "temperature": 0.0,
            },
        }

        timeout = httpx.Timeout(self.settings.ollama_timeout_s, connect=10.0)
        async with httpx.AsyncClient(timeout=timeout, trust_env=False) as client:
            response = await client.post(f"{base_url}/api/chat", json=payload)
            response.raise_for_status()
            data = response.json()

        raw_content: str | None = None
        if isinstance(data.get("message"), dict):
            raw_content = data["message"].get("content")
        elif isinstance(data.get("choices"), list) and data["choices"]:
            msg = data["choices"][0].get("message", {})
            raw_content = msg.get("content")

        if not isinstance(raw_content, str) or not raw_content.strip():
            raise ValueError("Ollama returned an empty response payload.")

        return extract_json_dict(raw_content)
