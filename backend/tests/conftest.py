from __future__ import annotations

import pandas as pd
import pytest


@pytest.fixture(autouse=True)
def _no_live_jobspy(monkeypatch: pytest.MonkeyPatch) -> None:
    """JobSpy is ON by default; never let a unit test scrape LinkedIn/Indeed for real."""
    import jobspy

    monkeypatch.setattr(jobspy, "scrape_jobs", lambda **_kwargs: pd.DataFrame())


@pytest.fixture(autouse=True)
def _no_live_jd_fetch(monkeypatch: pytest.MonkeyPatch) -> None:
    """The worker fetches missing job descriptions over HTTP; keep unit tests offline."""
    from app.services.daemon import worker

    async def _none(_url, _client):
        return None

    monkeypatch.setattr(worker, "fetch_job_description", _none)
    monkeypatch.setattr(worker, "closed_reason", _none)


@pytest.fixture(autouse=True)
def _no_live_closed_check(monkeypatch: pytest.MonkeyPatch) -> None:
    """Fills check whether the posting closed over HTTP; keep unit tests offline."""
    from app.services.auto_apply import orchestrator

    async def _open(_url, _client):
        return None

    monkeypatch.setattr(orchestrator, "closed_reason", _open)


@pytest.fixture(autouse=True)
def _no_live_ollama_in_orchestrator(
    request: pytest.FixtureRequest,
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    """Prevent offline orchestrator tests from hitting a live local Ollama daemon."""
    if request.node.get_closest_marker("live_local") is not None:
        return

    from app.services.auto_apply.orchestrator import AutoApplyOrchestrator
    from app.services.auto_apply.tier2_browser_use import Tier2BrowserUseRunner

    async def _empty_pick(*_args, **_kwargs) -> dict[int, str]:
        return {}

    async def _noop_unload(*_args, **_kwargs) -> None:
        return None

    monkeypatch.setattr(AutoApplyOrchestrator, "_pick_answers", _empty_pick)
    monkeypatch.setattr(Tier2BrowserUseRunner, "unload_model", _noop_unload)


@pytest.fixture(autouse=True)
def _training_log_in_tmp(tmp_path, monkeypatch: pytest.MonkeyPatch) -> None:
    """Tests never write to the real backend/training_data/ logs."""
    monkeypatch.setenv("WAYPOINT_TRAINING_DIR", str(tmp_path / "training_data"))
    # The edit watcher holds a CDP connection; only its own tests turn it on.
    monkeypatch.setenv("WAYPOINT_EDIT_WATCH", "0")


@pytest.fixture(autouse=True)
def _failure_reports_in_tmp(tmp_path_factory: pytest.TempPathFactory, monkeypatch: pytest.MonkeyPatch) -> None:
    """Automatic failure reports from orchestrator tests go to a temp folder, not the repo."""
    from app.services.auto_apply import failure_report

    monkeypatch.setattr(failure_report, "REPORTS_DIR", tmp_path_factory.mktemp("failure_reports"))


@pytest.fixture(autouse=True)
def _no_live_job_database(request: pytest.FixtureRequest, monkeypatch: pytest.MonkeyPatch) -> None:
    """Scans read AIHawk's job database from Hugging Face; keep unit tests offline."""
    if request.node.get_closest_marker("job_database_live_ok") is not None:
        return
    from app.services.job_database import JobDatabaseSource

    async def _nothing(self, errors):
        return []

    monkeypatch.setattr(JobDatabaseSource, "fetch", _nothing)
