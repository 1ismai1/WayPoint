from __future__ import annotations

import pandas as pd
import pytest


@pytest.fixture(autouse=True)
def _no_live_jobspy(monkeypatch: pytest.MonkeyPatch) -> None:
    """JobSpy is ON by default; never let a unit test scrape LinkedIn/Indeed for real."""
    import jobspy

    monkeypatch.setattr(jobspy, "scrape_jobs", lambda **_kwargs: pd.DataFrame())
