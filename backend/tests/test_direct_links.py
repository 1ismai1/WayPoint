"""Finding the employer's own posting for LinkedIn / Indeed jobs."""

import json
from datetime import datetime, timezone

import httpx
import pytest

from app.db.models import Job, JobStatus
from app.db.session import init_db
from app.services.direct_link_finder import (
    Board,
    DirectLinkFinder,
    Posting,
    best_match,
    board_from_careers_url,
    company_key,
    title_score,
)


# ---- title matching -------------------------------------------------------


@pytest.mark.parametrize(
    "a,b",
    [
        ("Software Engineering Intern - Embedded Platforms (May - December 2027)",
         "Software Engineering Intern - Embedded Platforms"),
        ("Intern, SSD Firmware Development", "SSD Firmware Development Intern"),
        ("2027 Spring Electrical Engineering Co-op (R20789)", "Electrical Engineering Co-op - Spring 2027"),
        ("Embedded Software Engineer Intern – Summer 2027", "Embedded Software Engineer Intern"),
    ],
)
def test_same_job_titles_match(a, b):
    assert title_score(a, b) >= 0.75


@pytest.mark.parametrize(
    "a,b",
    [
        ("Embedded Software Engineer Intern", "Hardware Engineer Intern"),
        ("Firmware Engineering Intern", "Firmware Engineer"),  # not a student role
        ("Electrical Engineering Co-op Student", "Mechanical Engineering Co-op Student"),
        ("Software QA Specialist - Coop", "Software Developer Co-op"),
    ],
)
def test_different_jobs_do_not_match(a, b):
    assert title_score(a, b) < 0.75


def test_best_match_prefers_same_city_and_exact_title():
    postings = [
        Posting("Software Engineering Intern - Embedded Platforms (Summer 2027)", "https://x/irvine", "Irvine, CA"),
        Posting("Software Engineering Intern - Embedded Platforms (Summer 2027)", "https://x/palo", "Palo Alto, CA"),
        Posting("Hardware Engineering Intern", "https://x/hw", "Palo Alto, CA"),
    ]
    hit = best_match(
        "Software Engineering Intern - Embedded Platforms (Summer 2027)", "Palo Alto, CA, USA", postings
    )
    assert hit is not None and hit.url == "https://x/palo"
    assert best_match("Firmware Intern", None, postings) is None


def test_board_parsing_and_company_keys():
    assert board_from_careers_url("https://nvidia.wd5.myworkdayjobs.com/NVIDIAExternalCareerSite") == Board(
        "workday", "nvidia", host="nvidia.wd5.myworkdayjobs.com", site="NVIDIAExternalCareerSite"
    )
    assert board_from_careers_url("https://job-boards.greenhouse.io/skydio").kind == "greenhouse"
    assert company_key("Insulet Corporation") == "insulet"
    assert company_key("MKS Inc.") == "mks"


# ---- lookups with a fake internet -----------------------------------------


def _client(routes):
    def handler(request: httpx.Request) -> httpx.Response:
        key = f"{request.method} {request.url.host}{request.url.path}"
        for prefix, payload in routes.items():
            if key.startswith(prefix):
                status, body = payload
                if isinstance(body, str):
                    return httpx.Response(status, text=body)
                return httpx.Response(status, json=body)
        return httpx.Response(404, text="nope")

    return httpx.AsyncClient(transport=httpx.MockTransport(handler))


@pytest.mark.asyncio
async def test_linkedin_apply_link_used_first():
    page = '<code id="applyUrl"><!--"https://www.linkedin.com/jobs/view/externalApply/1?url=https%3A%2F%2Fjob-boards.greenhouse.io%2Fskydio%2Fjobs%2F42"--></code>'
    async with _client({"GET www.linkedin.com/jobs/view/4496132409": (200, page)}) as c:
        finder = DirectLinkFinder(c, web_search=False)
        url = await finder.find(
            "https://www.linkedin.com/jobs/view/4496132409", "Skydio", "Embedded Intern"
        )
    assert url == "https://job-boards.greenhouse.io/skydio/jobs/42"
    assert finder.stats["linkedin"] == 1


@pytest.mark.asyncio
async def test_guessed_greenhouse_board_matched_by_title():
    jobs = {"jobs": [
        {"title": "Hardware Engineer Intern", "absolute_url": "https://gh/1", "location": {"name": "San Mateo"}},
        {"title": "Embedded Software Engineer Intern", "absolute_url": "https://gh/2", "location": {"name": "San Mateo"}},
    ]}
    async with _client({"GET boards-api.greenhouse.io/v1/boards/skydio/jobs": (200, jobs)}) as c:
        finder = DirectLinkFinder(c, web_search=False)
        url = await finder.find(
            "https://www.linkedin.com/jobs/view/1", "Skydio",
            "Embedded Software Engineer Intern - Winter 2027", "San Mateo, CA, USA",
        )
    assert url == "https://gh/2"
    assert finder.stats["board"] == 1


@pytest.mark.asyncio
async def test_tracked_workday_board_searched():
    body = {"jobPostings": [
        {"title": "Software Engineering Intern - Embedded Platforms (Summer 2027)",
         "externalPath": "/job/Palo-Alto/SWE-Intern_R1", "locationsText": "Palo Alto, CA"},
    ]}
    portal = {"rivian": Board("workday", "rivian", host="rivian.wd1.myworkdayjobs.com", site="Rivian")}
    async with _client({"POST rivian.wd1.myworkdayjobs.com/wday/cxs/rivian/Rivian/jobs": (200, body)}) as c:
        finder = DirectLinkFinder(c, portal_boards=portal, web_search=False)
        url = await finder.find(
            "https://www.linkedin.com/jobs/view/2", "Rivian and Volkswagen Group Technologies",
            "Software Engineering Intern - Embedded Platforms (Summer 2027)", "Palo Alto, CA, USA",
        )
    assert url == "https://rivian.wd1.myworkdayjobs.com/Rivian/job/Palo-Alto/SWE-Intern_R1"


@pytest.mark.asyncio
async def test_web_search_only_trusts_ats_or_company_sites():
    results = (
        '<a class="result__a" href="//duckduckgo.com/l/?uddg=https%3A%2F%2Fwww.glassdoor.com%2Fjob%2F1">'
        "Digital Firmware Engineer Intern - Glassdoor</a>"
        '<a class="result__a" href="//duckduckgo.com/l/?uddg=https%3A%2F%2Fspam.example%2Fjob">'
        "Digital Firmware Engineer Intern</a>"
        '<a class="result__a" href="//duckduckgo.com/l/?uddg=https%3A%2F%2Ftactilemedical.wd1.myworkdayjobs.com%2FTM%2Fjob%2FMN%2FDigital-Firmware-Engineer-Intern_R9">'
        "Digital Firmware Engineer Intern - Tactile Medical Careers</a>"
    )
    async with _client({"GET html.duckduckgo.com/html": (200, results)}) as c:
        finder = DirectLinkFinder(c, search_pause_s=0)
        url = await finder.find(
            "https://www.indeed.com/viewjob?jk=1", "Tactile Medical", "Digital Firmware Engineer Intern"
        )
    assert url == "https://tactilemedical.wd1.myworkdayjobs.com/TM/job/MN/Digital-Firmware-Engineer-Intern_R9"
    assert finder.stats["search"] == 1


@pytest.mark.asyncio
async def test_nothing_found_returns_none():
    async with _client({}) as c:
        finder = DirectLinkFinder(c, search_pause_s=0)
        assert await finder.find("https://www.linkedin.com/jobs/view/3", "Nobody", "Firmware Intern") is None
    assert finder.stats["miss"] == 1


# ---- scan-time rewrite ------------------------------------------------------


class _FakeFinder:
    def __init__(self, mapping):
        self.mapping = mapping
        self.stats = {}

    async def find(self, url, company, title, location=None):
        return self.mapping.get(url)


@pytest.mark.asyncio
async def test_scan_rewrites_job_board_jobs_and_drops_duplicates(tmp_path):
    from types import SimpleNamespace

    from app.services.daemon.scout import ScoutService, _RawPosting

    factory = init_db(tmp_path / "s.db")
    li_a = "https://www.linkedin.com/jobs/view/111"
    li_b = "https://www.linkedin.com/jobs/view/222"
    li_c = "https://www.linkedin.com/jobs/view/333"
    with factory() as s:
        s.add_all([
            Job(url=li_a, title="Firmware Intern", company="Acme", status=JobStatus.SCOUTED.value),
            Job(url=li_b, title="Hardware Intern", company="Acme", status=JobStatus.SCOUTED.value),
            Job(url=li_c, title="PCB Intern", company="Acme", status=JobStatus.SCOUTED.value),
            Job(url="https://job-boards.greenhouse.io/acme/jobs/2", title="Hardware Intern",
                company="Acme", status=JobStatus.SCOUTED.value),
        ])
        s.commit()

    bridge = SimpleNamespace(settings=SimpleNamespace(career_ops_dir=tmp_path))
    scout = ScoutService(
        factory, bridge,
        direct_link_finder_factory=lambda client: _FakeFinder({
            li_a: "https://job-boards.greenhouse.io/acme/jobs/1",
            li_b: "https://job-boards.greenhouse.io/acme/jobs/2",
        }),
    )
    summary = await scout.resolve_direct_links()
    assert (summary.direct_links_checked, summary.direct_links_found) == (3, 2)

    with factory() as s:
        a = s.query(Job).filter_by(title="Firmware Intern").one()
        assert a.url == "https://job-boards.greenhouse.io/acme/jobs/1"
        assert a.listing_url == li_a and a.ats_type == "greenhouse"
        hw = s.query(Job).filter_by(title="Hardware Intern").all()
        assert len(hw) == 1 and hw[0].listing_url == li_b  # LinkedIn copy dropped
        c = s.query(Job).filter_by(title="PCB Intern").one()
        assert c.url == li_c and c.direct_link_checked_at is not None

    # Not re-checked within 3 days, and the dropped listing is not re-imported.
    assert (await scout.resolve_direct_links()).direct_links_checked == 0
    summary2 = type(summary)()
    await scout._store_postings(
        [_RawPosting(title="Hardware Intern", company="Acme", url=li_b, location=None,
                     source="jobspy:linkedin", description=None)],
        summary2,
    )
    assert summary2.duplicates == 1


# ---- "Grade 10 jobs" ----------------------------------------------------------


def test_grade_endpoint_scores_requested_count_in_background(tmp_path, monkeypatch):
    import time

    from fastapi.testclient import TestClient

    from app.main import create_app
    from app.services.daemon import AutopilotWorker
    from tests.test_daemon_and_api import _build_test_deps

    deps = _build_test_deps(tmp_path, monkeypatch)
    worker = AutopilotWorker(
        db_session_factory=deps["session_factory"],
        gatekeeper=deps["gatekeeper"],
        orchestrator=deps["orchestrator"],
    )
    limits: list[int | None] = []

    async def fake_scoring(limit=None):
        limits.append(limit)
        return {"evaluated": 10, "promoted": 2, "rejected": 5, "kept_scouted": 3, "errors": 0}

    monkeypatch.setattr(worker, "_run_qwen4_scoring_batch", fake_scoring)
    app = create_app(
        settings=deps["settings"],
        db_session_factory=deps["session_factory"],
        gatekeeper=deps["gatekeeper"],
        orchestrator=deps["orchestrator"],
        career_ops_bridge=deps["career_ops_bridge"],
        profile_store=deps["profile_store"],
        memory_store=deps["memory_store"],
        credential_store=deps["credential_store"],
        worker=worker,
        start_scheduler=False,
    )
    with TestClient(app) as client:
        assert client.post("/api/daemon/grade?count=10").json()["started"] is True
        for _ in range(50):
            status = client.get("/api/daemon/status").json()
            if not status["grade_running"]:
                break
            time.sleep(0.05)
        assert limits == [10]
        assert status["last_grade_result"]["promoted"] == 2


# ---- Run button works from any sensible state -------------------------------


def test_run_starts_from_scouted_and_stale_filling_but_not_submitted(tmp_path, monkeypatch):
    from fastapi.testclient import TestClient

    from app.main import create_app
    from tests.test_daemon_and_api import _build_test_deps

    deps = _build_test_deps(tmp_path, monkeypatch)
    factory = deps["session_factory"]
    ids = {}
    with factory() as s:
        for name, status in (("scouted", "SCOUTED"), ("stale", "FILLING"), ("done", "SUBMITTED")):
            job = Job(url=f"https://boards.greenhouse.io/a/jobs/{name}", title="Firmware Intern",
                      company="Acme", status=status)
            s.add(job)
            s.flush()
            ids[name] = job.id
        s.commit()

    orch = deps["orchestrator"]
    seen: list[str] = []

    async def fake_run(job_id, session_factory):
        with session_factory() as s:
            seen.append(s.get(Job, job_id).status)
        return JobStatus.AWAITING_SUBMIT

    monkeypatch.setattr(orch, "run_job", fake_run)
    app = create_app(
        settings=deps["settings"], db_session_factory=factory, gatekeeper=deps["gatekeeper"],
        orchestrator=orch, career_ops_bridge=deps["career_ops_bridge"],
        profile_store=deps["profile_store"], memory_store=deps["memory_store"],
        credential_store=deps["credential_store"], start_scheduler=False,
    )
    with TestClient(app) as client:
        assert client.post(f"/api/auto-apply/{ids['scouted']}").status_code == 200
        assert client.post(f"/api/auto-apply/{ids['stale']}").status_code == 200
        resp = client.post(f"/api/auto-apply/{ids['done']}")
        assert resp.status_code == 409 and "submitted" in resp.json()["detail"]
        orch._active_job_ids.add(ids["stale"])
        with factory() as s:
            s.get(Job, ids["stale"]).status = "FILLING"
            s.commit()
        busy = client.post(f"/api/auto-apply/{ids['stale']}")
        assert busy.status_code == 409 and "already running" in busy.json()["detail"]
    assert seen == ["READY_FOR_REVIEW", "READY_FOR_REVIEW"]


@pytest.mark.asyncio
async def test_company_radancy_careers_site_searched():
    page = (
        '<a class="search-results-list__job-link" href="/job/santa-clara/2027-summer-electrical-engineer-intern-master-s/95/1">'
        "2027 Summer Electrical Engineer Intern- Master&#x27;s (Santa Clara, CA)</a>"
        '<a class="search-results-list__job-link" href="/job/santa-clara/2027-summer-intern-electrical-engineer-bs-ms/95/2">'
        "2027 Summer Intern - Electrical Engineer - BS/MS Degree, (Santa Clara)</a>"
    )
    async with _client({"GET jobs.appliedmaterials.com/search-jobs": (200, page)}) as c:
        finder = DirectLinkFinder(c, web_search=False)
        url = await finder.find(
            "https://www.linkedin.com/jobs/view/9", "Applied Materials",
            "2027 Summer Intern - Electrical Engineer - BS/MS Degree, (Santa Clara)", "Santa Clara, CA, USA",
        )
    assert url == "https://jobs.appliedmaterials.com/job/santa-clara/2027-summer-intern-electrical-engineer-bs-ms/95/2"
    assert finder.stats["site"] == 1


@pytest.mark.asyncio
async def test_company_eightfold_careers_site_searched():
    body = {"data": {"positions": [
        {"name": "2027 Summer Intern - Mechanical Engineer - BS/MS Degree, (Santa Clara)",
         "positionUrl": "/careers/job/1", "standardizedLocations": ["Santa Clara, CA, US"]},
        {"name": "2027 Summer Intern - Electrical Engineer - BS/MS Degree, (Santa Clara)",
         "positionUrl": "/careers/job/790318630278", "standardizedLocations": ["Santa Clara, CA, US"]},
    ]}}
    async with _client({"GET careers.appliedmaterials.com/api/pcsx/search": (200, body)}) as c:
        finder = DirectLinkFinder(c, web_search=False)
        url = await finder.find(
            "https://www.linkedin.com/jobs/view/9", "Applied Materials",
            "2027 Summer Intern - Electrical Engineer - BS/MS Degree, (Santa Clara)",
        )
    assert url == "https://careers.appliedmaterials.com/careers/job/790318630278?domain=appliedmaterials.com"
