import httpx
import pytest

from app.services.gemini_client import GeminiClient, gemini_api_key


def _ok(text: str) -> httpx.Response:
    return httpx.Response(200, json={"candidates": [{"content": {"parts": [{"text": text}]}}]})


@pytest.mark.asyncio
async def test_retries_429_then_parses_json():
    calls: list[str] = []

    def handler(req: httpx.Request) -> httpx.Response:
        calls.append(req.url.path)
        assert req.headers["x-goog-api-key"] == "k"
        if len(calls) == 1:
            return httpx.Response(
                429, json={"error": {"details": [{"retryDelay": "0s"}]}}
            )
        return _ok('{"answers": {"0": "Yes"}}')

    client = GeminiClient("k", "gemini-x", min_interval_s=0, transport=httpx.MockTransport(handler))
    out = await client.chat_json("p", "s")
    assert out == {"answers": {"0": "Yes"}}
    assert len(calls) == 2


@pytest.mark.asyncio
async def test_unknown_model_falls_back_to_latest_alias():
    seen: list[str] = []

    def handler(req: httpx.Request) -> httpx.Response:
        seen.append(req.url.path)
        if "gemini-old" in req.url.path:
            return httpx.Response(404, json={})
        return _ok('{"ok": true}')

    client = GeminiClient("k", "gemini-old", min_interval_s=0, transport=httpx.MockTransport(handler))
    assert await client.chat_json("p", "s") == {"ok": True}
    assert "gemini-flash-latest" in seen[-1]


@pytest.mark.asyncio
async def test_error_message_never_contains_key():
    client = GeminiClient(
        "SECRETKEY", "m", min_interval_s=0, max_attempts=1,
        transport=httpx.MockTransport(lambda r: httpx.Response(400, json={})),
    )
    with pytest.raises(RuntimeError) as exc:
        await client.chat_json("p", "s")
    assert "SECRETKEY" not in str(exc.value)


def test_key_never_falls_back_to_site_login():
    class _Store:
        def _read_keyring_scope(self, scope):
            return ("x", "AIzaKEY") if scope == "gemini" else ("me@x.com", "sitepw")

    class _Empty:
        def _read_keyring_scope(self, scope):
            return None

        def get_credentials(self, scope):
            return ("me@x.com", "sitepw")  # catch-all login must not be used

    assert gemini_api_key(_Store()) == "AIzaKEY"
    assert gemini_api_key(_Empty()) is None
    assert gemini_api_key(None) is None


def test_tiers_skip_local_models_while_grading(monkeypatch):
    from types import SimpleNamespace

    from app.services.auto_apply.orchestrator import AutoApplyOrchestrator

    orch = AutoApplyOrchestrator.__new__(AutoApplyOrchestrator)
    orch.tier2_runner = SimpleNamespace(settings=None, gemini_api_key=None)
    orch.local_busy = lambda: False
    monkeypatch.setattr(AutoApplyOrchestrator, "_gemini_key", lambda self: None)
    assert orch._tiers() == (2, 3)
    monkeypatch.setattr(AutoApplyOrchestrator, "_gemini_key", lambda self: "k")
    assert orch._tiers() == (2, 3, 4)
    orch.local_busy = lambda: True
    assert orch._tiers() == (4,)
    assert orch.tier2_runner.gemini_api_key == "k"
