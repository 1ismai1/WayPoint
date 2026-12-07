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
