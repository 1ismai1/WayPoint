"""GRADING_PROVIDER=gemini: the Gatekeeper grades through Gemini, fills keep local tiers."""
import httpx
import pytest

from app.config import Settings
from app.main import create_app
from app.services import gemini_client
from app.services.gemini_client import GeminiGrader


class _Creds:
    def get_exact_credentials(self, scope):
        return ("me", "test-key") if scope == "gemini" else None


@pytest.mark.asyncio
async def test_gemini_grader_uses_gemini_model_not_ollama_name(monkeypatch):
    seen = {}

    def handler(request: httpx.Request) -> httpx.Response:
        seen["url"] = str(request.url)
        return httpx.Response(
            200, json={"candidates": [{"content": {"parts": [{"text": '{"fit_score": 77}'}]}}]}
        )

    real_init = gemini_client.GeminiClient.__init__

    def init(self, api_key, model, **kw):
        real_init(self, api_key, model, min_interval_s=0, transport=httpx.MockTransport(handler))

    monkeypatch.setattr(gemini_client.GeminiClient, "__init__", init)
    grader = GeminiGrader(Settings(gemini_model="gemini-3.5-flash-lite"), _Creds())
    out = await grader.chat_json(prompt="p", system="s", model="qwen3:8b", schema_hint="{}")
    assert out == {"fit_score": 77}
    assert "gemini-3.5-flash-lite:generateContent" in seen["url"]
    assert not hasattr(grader, "settings")


@pytest.mark.asyncio
async def test_gemini_grader_without_key_raises():
    class NoCreds:
        def get_exact_credentials(self, scope):
            return None

    with pytest.raises(RuntimeError, match="no Gemini key"):
        await GeminiGrader(Settings(gemini_api_key=""), NoCreds()).chat_json(prompt="p", system="s")


def test_app_wires_gemini_grading(tmp_path):
    settings = Settings(grading_provider="gemini", sqlite_path=tmp_path / "t.db")
    app = create_app(settings=settings, credential_store=_Creds(), start_scheduler=False)
    assert isinstance(app.state.worker.gatekeeper.llm_client, GeminiGrader)
    assert app.state.worker.ollama_lock is None
    app.state.worker.grading = True
    assert app.state.orchestrator.local_busy() is False


def test_app_default_is_local(tmp_path):
    settings = Settings(grading_provider="local", sqlite_path=tmp_path / "t.db")
    app = create_app(settings=settings, credential_store=_Creds(), start_scheduler=False)
    assert not isinstance(app.state.worker.gatekeeper.llm_client, GeminiGrader)
    app.state.worker.grading = True
    assert app.state.orchestrator.local_busy() is True
