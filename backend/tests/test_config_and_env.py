import pytest
from app.config import Settings


def test_settings_enforce_local_ollama_and_threshold_70():
    s = Settings(_env_file=None)
    assert s.ollama_base_url.startswith("http://localhost:11434")
    assert s.fit_score_threshold == 70
    assert s.ollama_reasoning_model == "qwen4:35b-a3b"
    assert s.ollama_agent_model == "qwen3:8b"
    assert s.ollama_keep_alive == "5m"
    assert s.cdp_port == 9222


def test_settings_reject_non_loopback_ollama_base_url():
    with pytest.raises(ValueError):
        Settings(_env_file=None, ollama_base_url="https://api.openai.com/v1")
