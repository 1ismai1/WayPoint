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


@pytest.mark.asyncio
async def test_daily_cap_blocks_and_persists(tmp_path, monkeypatch):
    from app.services.gemini_client import GeminiClient, GeminiDailyCapReached

    usage = tmp_path / "gemini_usage.local.json"
    monkeypatch.setattr(GeminiClient, "_daily_date", "")
    monkeypatch.setattr(GeminiClient, "_daily_requests", 0)
    GeminiClient.configure(daily_cap=2, min_interval_s=0, usage_path=usage)

    def handler(request: httpx.Request) -> httpx.Response:
        return httpx.Response(
            200,
            json={
                "candidates": [{"content": {"parts": [{"text": '{"ok": 1}'}]}}],
                "usageMetadata": {"promptTokenCount": 1000, "candidatesTokenCount": 200, "thoughtsTokenCount": 50},
            },
        )

    client = GeminiClient("k", "gemini-3.5-flash-lite", transport=httpx.MockTransport(handler))
    assert await client.chat_json(prompt="p", system="s") == {"ok": 1}
    assert await client.chat_json(prompt="p", system="s") == {"ok": 1}
    with pytest.raises(GeminiDailyCapReached, match="GEMINI_DAILY_CAP"):
        await client.chat_json(prompt="p", system="s")
    assert GeminiClient.daily_usage()["input_tokens"] == 2000
    assert GeminiClient.daily_usage()["output_tokens"] == 500

    # A restart reloads today's count, so the cap still holds.
    monkeypatch.setattr(GeminiClient, "_daily_requests", 0)
    GeminiClient.configure(daily_cap=2, min_interval_s=0, usage_path=usage)
    assert GeminiClient.daily_request_count() == 2
    GeminiClient.configure(daily_cap=500, min_interval_s=4.5, usage_path=None)


def test_grading_model_separate_from_fill_model():
    grader = GeminiGrader(
        Settings(gemini_model="gemini-3.5-flash-lite", gemini_grading_model="gemini-3.8-flash"), _Creds()
    )
    assert grader.model == "gemini-3.8-flash"
    assert GeminiGrader(Settings(gemini_model="gemini-3.5-flash-lite"), _Creds()).model == "gemini-3.5-flash-lite"


@pytest.mark.asyncio
async def test_free_key_first_then_paid_after_daily_429(tmp_path, monkeypatch):
    from app.services.gemini_client import GeminiClient

    for attr, val in (("_free_date", ""), ("_free_requests", 0), ("_free_exhausted_date", ""),
                      ("_daily_date", ""), ("_daily_requests", 0)):
        monkeypatch.setattr(GeminiClient, attr, val)
    GeminiClient.configure(daily_cap=50, min_interval_s=0, usage_path=tmp_path / "u.local.json")
    GeminiClient.configure_free_key("free-k", daily_limit=500, min_interval_s=0)
    keys = []
    free_ok = {"v": True}

    def handler(request: httpx.Request) -> httpx.Response:
        key = request.headers["x-goog-api-key"]
        keys.append(key)
        if key == "free-k" and not free_ok["v"]:
            return httpx.Response(429, text='{"error":{"details":[{"quotaId":"GenerateRequestsPerDayPerProjectPerModel-FreeTier"}]}}')
        return httpx.Response(200, json={"candidates": [{"content": {"parts": [{"text": '{"k": "%s"}' % key}]}}]})

    client = GeminiClient("paid-k", "gemini-3.5-flash-lite", transport=httpx.MockTransport(handler))
    assert await client.chat_json(prompt="p", system="s") == {"k": "free-k"}
    assert GeminiClient.last_key_used == "free"
    free_ok["v"] = False
    assert await client.chat_json(prompt="p", system="s") == {"k": "paid-k"}
    assert GeminiClient.free_usage()["exhausted"]
    # Exhausted: the free key is not tried again today.
    keys.clear()
    assert await client.chat_json(prompt="p", system="s") == {"k": "paid-k"}
    assert keys == ["paid-k"]
    assert GeminiClient.daily_request_count() == 2
    GeminiClient.configure_free_key("")
    GeminiClient.configure(daily_cap=500, min_interval_s=4.5, usage_path=None)
