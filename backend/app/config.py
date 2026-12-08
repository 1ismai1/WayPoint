from pathlib import Path
from urllib.parse import urlparse

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

BACKEND_DIR = Path(__file__).resolve().parents[1]
REPO_ROOT = BACKEND_DIR.parent


class Settings(BaseSettings):
    """Application settings strictly bound to local Ollama inference."""

    model_config = SettingsConfigDict(
        env_file=BACKEND_DIR / ".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    ollama_base_url: str = "http://localhost:11434"
    ollama_reasoning_model: str = "qwen4:35b-a3b"
    ollama_agent_model: str = "qwen3:8b"
    # Model that grades jobs during scans (fit score, term, drafted answers).
    # 8B is ~3-4x faster; set OLLAMA_SCORING_MODEL=qwen4:35b-a3b in backend/.env to go back.
    ollama_scoring_model: str = "qwen3:8b"
    ollama_keep_alive: str = "5m"
    # Seconds to wait for one Ollama reply (cold model loads can take minutes).
    ollama_timeout_s: float = 300.0
    ollama_num_ctx: int = 12288
    # Browser agents: Tier 3 runs a copy of the 35B model with this context
    # window (the page DOM is long); history is compacted past 75% of the chars.
    agent_num_ctx: int = 32768
    agent_max_context_chars: int = 80000
    # Optional cloud Tier 4 (after the local 35B). Key lives in the keyring
    # (Profile -> Credentials, scope "gemini"); GEMINI_API_KEY in .env also works.
    # Free tier: 3.5 Flash-Lite = 15 RPM / 500 per day (3.8 Flash is only 5 RPM / 20 per day).
    gemini_model: str = "gemini-3.5-flash-lite"
    # Who grades jobs: "local" (Ollama, OLLAMA_SCORING_MODEL) or "gemini" (cloud,
    # uses the Gemini key and the same free-tier quota as auto-fill's Tier 4).
    grading_provider: str = "local"
    # Gemini model for grading (empty = same as GEMINI_MODEL, which auto-fill uses).
    gemini_grading_model: str = ""
    # Backstop: max Gemini requests per UTC day across grading + auto-fill (0 = no cap).
    gemini_daily_cap: int = 300
    # Seconds between Gemini requests. 4.5 suits the free tier (15/min); paid can go ~1.
    gemini_min_interval_s: float = 4.5
    # Optional free-tier key, used first (own daily limit + spacing); the billed key
    # (Profile -> Credentials / GEMINI_API_KEY) takes over when it runs out.
    gemini_free_api_key: str = ""
    # Auto-fill Tier 3 = local 35B. Set AUTOFILL_USE_35B=false when it can't load
    # (not enough RAM): fills go 8B -> Gemini instead of hanging on the load.
    autofill_use_35b: bool = False
    gemini_free_daily_limit: int = 500
    gemini_free_min_interval_s: float = 4.5
    gemini_api_key: str = ""
    fit_score_threshold: int = 70
    cdp_port: int = 9222
    # "chrome" = your installed Google Chrome with its own WayPoint profile
    # (chrome_profile/); falls back to Playwright's Chromium if Chrome isn't found.
    # "chromium" = always Playwright's bundled Chrome for Testing.
    browser: str = "chrome"
    chrome_path: str = ""  # optional: full path to chrome.exe
    # AIHawk's public job database (Hugging Face feder-cr/jobs) as an extra scan
    # source: CA/US intern + co-op roles matching the keywords, direct employer links.
    # Reads only the title/date/location columns over HTTP ranges (no descriptions):
    # a few MB per scan. First scan covers the last N days, later scans only new rows.
    job_database_enabled: bool = True
    job_database_manifest_url: str = (
        "https://huggingface.co/datasets/feder-cr/jobs/resolve/main/library/manifest.json"
    )
    job_database_days: int = 7
    job_database_max_jobs: int = 200  # per scan, so grading isn't flooded
    job_database_max_download_mb: int = 400
    # Comma-separated title keywords (empty = firmware/embedded/hardware/silicon defaults).
    job_database_keywords: str = ""
    job_database_cache_dir: Path = BACKEND_DIR / ".cache" / "job_database"
    sqlite_path: Path = BACKEND_DIR / "auto_applier.db"
    resumes_dir: Path = REPO_ROOT / "resumes"
    career_ops_dir: Path = REPO_ROOT / "career-ops"

    @field_validator("ollama_base_url")
    @classmethod
    def validate_loopback_ollama_url(cls, value: str) -> str:
        parsed = urlparse(value)
        if parsed.scheme not in {"http", "https"} or parsed.hostname not in {
            "localhost",
            "127.0.0.1",
        }:
            raise ValueError(
                "ollama_base_url must target loopback (localhost or 127.0.0.1) — cloud LLM endpoints are disallowed."
            )
        return value.rstrip("/")


settings = Settings()
