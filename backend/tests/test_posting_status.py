"""Closed-posting checks (fake HTTP, no network)."""
from __future__ import annotations

import httpx
import pytest

from app.services.posting_status import closed_reason


def _client(routes: dict[str, httpx.Response | str]) -> httpx.AsyncClient:
    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        target = routes.get(url)
        if isinstance(target, str):  # redirect
            return httpx.Response(302, headers={"Location": target})
        if target is None:
            return httpx.Response(200, text="<html>ok</html>")
        return target

    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


@pytest.mark.asyncio
async def test_greenhouse_api_404_is_closed_200_is_open() -> None:
    async with _client({
        "https://boards-api.greenhouse.io/v1/boards/acme/jobs/1": httpx.Response(404),
        "https://boards-api.greenhouse.io/v1/boards/acme/jobs/2": httpx.Response(200, json={}),
    }) as c:
        assert await closed_reason("https://job-boards.greenhouse.io/acme/jobs/1", c)
        assert await closed_reason("https://job-boards.greenhouse.io/acme/jobs/2", c) is None
        # embed form URL uses ?for=&token=
        assert await closed_reason("https://boards.greenhouse.io/embed/job_app?for=acme&token=1", c)


@pytest.mark.asyncio
async def test_lever_and_smartrecruiters_404() -> None:
    async with _client({
        "https://api.lever.co/v0/postings/zed/abc": httpx.Response(404),
        "https://api.smartrecruiters.com/v1/companies/wd/postings/7441": httpx.Response(404),
    }) as c:
        assert await closed_reason("https://jobs.lever.co/zed/abc", c)
        assert await closed_reason("https://jobs.lever.co/zed/abc/apply", c)
        assert await closed_reason("https://jobs.smartrecruiters.com/wd/7441-firmware-intern", c)


@pytest.mark.asyncio
async def test_ashby_missing_from_board_is_closed_empty_board_is_not_proof() -> None:
    board = {"jobs": [{"id": "keep-me", "jobUrl": "https://jobs.ashbyhq.com/co/keep-me"}]}
    async with _client({
        "https://api.ashbyhq.com/posting-api/job-board/co": httpx.Response(200, json=board),
        "https://api.ashbyhq.com/posting-api/job-board/empty": httpx.Response(200, json={"jobs": []}),
    }) as c:
        assert await closed_reason("https://jobs.ashbyhq.com/co/keep-me", c) is None
        assert await closed_reason("https://jobs.ashbyhq.com/co/gone-1", c)
        assert await closed_reason("https://jobs.ashbyhq.com/empty/x", c) is None


@pytest.mark.asyncio
async def test_redirect_signals_and_generic_404() -> None:
    async with _client({
        "https://acme.bamboohr.com/careers/55": "https://acme.bamboohr.com/careers",
        "https://acme.bamboohr.com/careers/56": httpx.Response(200, text="open"),
        "https://acme.com/careers/gh?gh_jid=9": "https://job-boards.greenhouse.io/acme?error=true",
        "https://acme.com/jobs/old": httpx.Response(410),
        "https://acme.com/jobs/blocked": httpx.Response(403),
    }) as c:
        assert await closed_reason("https://acme.bamboohr.com/careers/55", c)
        assert await closed_reason("https://acme.bamboohr.com/careers/56", c) is None
        assert await closed_reason("https://acme.com/careers/gh?gh_jid=9", c)
        assert await closed_reason("https://acme.com/jobs/old", c)
        assert await closed_reason("https://acme.com/jobs/blocked", c) is None  # bot wall != closed


@pytest.mark.asyncio
async def test_network_error_counts_as_open() -> None:
    def boom(_request: httpx.Request) -> httpx.Response:
        raise httpx.ConnectError("down")

    async with httpx.AsyncClient(transport=httpx.MockTransport(boom)) as c:
        assert await closed_reason("https://jobs.lever.co/zed/abc", c) is None
        assert await closed_reason("https://acme.com/jobs/1", c) is None


@pytest.mark.asyncio
async def test_closed_posting_is_rejected_before_the_browser_opens(tmp_path, monkeypatch) -> None:
    from unittest.mock import AsyncMock

    from app.db.models import Job, JobStatus
    from app.services.auto_apply import Tier1Result
    from tests.test_bugfix_regressions import _orchestrator_env

    orch, sf, job_id, calls = _orchestrator_env(
        tmp_path, monkeypatch, "https://boards.greenhouse.io/keysight/jobs/42", Tier1Result()
    )
    orch._closed_reason = AsyncMock(return_value="Greenhouse says this posting no longer exists")

    assert await orch.run_job(job_id, sf) == JobStatus.REJECTED
    assert calls["tier1"] == 0
    with sf() as session:
        job = session.get(Job, job_id)
        assert job.status == JobStatus.REJECTED.value
        assert job.dealbreaker_reason.startswith("Posting closed:")


@pytest.mark.asyncio
async def test_grading_skips_closed_postings(tmp_path, monkeypatch) -> None:
    from unittest.mock import AsyncMock

    from app.db.models import Job, JobStatus
    from app.services.daemon import AutopilotWorker
    from app.services.daemon import worker as worker_mod
    from app.services.gatekeeper import GatekeeperResult
    from tests.test_daemon_and_api import _build_test_deps

    deps = _build_test_deps(tmp_path, monkeypatch)
    sf = deps["session_factory"]
    with sf() as session:
        session.add_all([
            Job(url="https://jobs.lever.co/zed/gone", title="Firmware Intern", company="Zed",
                status=JobStatus.SCOUTED.value),
            Job(url="https://jobs.lever.co/zed/open", title="Embedded Intern", company="Zed",
                status=JobStatus.SCOUTED.value, description="4-month STM32 C firmware co-op."),
        ])
        session.commit()

    async def fake_closed(url, _client):
        return "Lever says this posting no longer exists" if url.endswith("gone") else None

    monkeypatch.setattr(worker_mod, "closed_reason", fake_closed)
    gatekeeper = AsyncMock()
    gatekeeper.evaluate.return_value = GatekeeperResult(
        decision="SCOUTED", term_months="4", term_unknown=False, fit_score=60, career_ops_tier=3)
    w = AutopilotWorker(db_session_factory=sf, gatekeeper=gatekeeper, orchestrator=deps["orchestrator"])
    await w.run_batch_and_dispatch(live_mode=False)

    assert gatekeeper.evaluate.call_count == 1
    assert gatekeeper.evaluate.call_args.kwargs["job_title"] == "Embedded Intern"
    with sf() as session:
        gone = session.query(Job).filter(Job.url.endswith("gone")).one()
        assert gone.status == JobStatus.REJECTED.value
        assert "no longer exists" in gone.dealbreaker_reason
