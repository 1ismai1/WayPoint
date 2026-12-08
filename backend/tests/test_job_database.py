"""AIHawk job database source (fake manifest + parquet files, no network)."""
from __future__ import annotations

import io
import json
from datetime import datetime, timezone
from pathlib import Path

import httpx
import pyarrow as pa
import pyarrow.parquet as pq
import pytest

from app.services.job_database import JobDatabaseSource

NOW = datetime(2026, 12, 8, 16, 0, tzinfo=timezone.utc)
BASE = "https://hf.example/library"


def _parquet(rows: list[dict]) -> bytes:
    cols = {k: [r.get(k) for r in rows] for k in rows[0]}
    if "posted_at" in cols:
        cols["posted_at"] = pa.array(cols["posted_at"], type=pa.timestamp("us"))
    buf = io.BytesIO()
    pq.write_table(pa.table(cols), buf)
    return buf.getvalue()


ROWS = [
    # match: Canada, co-op, firmware
    {"url": "https://job-boards.greenhouse.io/acme/jobs/1", "title": "Firmware Co-op (Winter 2027)",
     "company": "Acme", "location": "Toronto, ON", "country": "CA",
     "posted_at": datetime(2026, 12, 7, 12), "description": "STM32 and RTOS work"},
    # match: US intern, FPGA; no country code -> from location
    {"url": "https://jobs.lever.co/zed/abc", "title": "FPGA Engineering Intern",
     "company": "Zed", "location": "Austin, TX", "country": None,
     "posted_at": datetime(2026, 12, 8, 9), "description": None},
    # wrong role (not hardware)
    {"url": "https://x.example/2", "title": "Marketing Intern", "company": "X",
     "location": "Toronto, ON", "country": "CA", "posted_at": datetime(2026, 12, 8), "description": "d"},
    # not a student role
    {"url": "https://x.example/3", "title": "Senior Firmware Engineer", "company": "X",
     "location": "Ottawa, ON", "country": "CA", "posted_at": datetime(2026, 12, 8), "description": "d"},
    # wrong country
    {"url": "https://x.example/4", "title": "Embedded Intern", "company": "X",
     "location": "Berlin", "country": "DE", "posted_at": datetime(2026, 12, 8), "description": "d"},
    # too old
    {"url": "https://x.example/5", "title": "Embedded Intern", "company": "X",
     "location": "Waterloo, ON", "country": "CA", "posted_at": datetime(2026, 11, 1), "description": "d"},
]


def _manifest(build: str, deltas: list[dict] | None = None) -> dict:
    return {
        "schema": 3,
        "build": build,
        "base_url": f"{BASE}/builds/{build}",
        "chunks": [
            {"name": "jobs_0.parquet", "bytes": 100, "rows": 6, "titles_only": False,
             "newest": "2026-12-08T15:00:00", "oldest": "2026-12-07T00:00:00"},
            {"name": "jobs_9.parquet", "bytes": 100, "rows": 1, "titles_only": False,
             "newest": "2026-11-01T00:00:00", "oldest": "2026-10-01T00:00:00"},
        ],
        "deltas": deltas or [],
    }


def _source(tmp_path: Path, files: dict[str, bytes], manifest: dict, hits: list[str]) -> JobDatabaseSource:
    def handler(request: httpx.Request) -> httpx.Response:
        url = str(request.url)
        hits.append(url)
        if url.endswith("manifest.json"):
            return httpx.Response(200, json=manifest)
        if url in files:
            return httpx.Response(200, content=files[url])
        return httpx.Response(404)

    return JobDatabaseSource(
        tmp_path / "cache",
        manifest_url=f"{BASE}/manifest.json",
        days=4,
        http_client_factory=lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler)),
        now=lambda: NOW,
    )


@pytest.mark.asyncio
@pytest.mark.job_database_live_ok
async def test_first_run_reads_newest_chunks_and_filters(tmp_path: Path) -> None:
    build = "jobs-20261208-160346"
    files = {f"{BASE}/builds/{build}/jobs_0.parquet": _parquet(ROWS)}
    hits: list[str] = []
    src = _source(tmp_path, files, _manifest(build), hits)
    errors: list[str] = []

    found = await src.fetch(errors)

    assert errors == []
    assert [p.url for p in found] == [
        "https://job-boards.greenhouse.io/acme/jobs/1",  # Canada first
        "https://jobs.lever.co/zed/abc",
    ]
    assert found[0].posted_at == "2026-12-07" and found[0].description == "STM32 and RTOS work"
    assert found[1].country == "US"
    # Old chunk (newest 2026-11-01) is never downloaded.
    assert not any("jobs_9" in h for h in hits)
    assert src.last_build() == build
    # Temp files are cleaned up; only the state file stays.
    assert [p.name for p in (tmp_path / "cache").iterdir()] == ["state.json"]


@pytest.mark.asyncio
@pytest.mark.job_database_live_ok
async def test_same_build_downloads_nothing(tmp_path: Path) -> None:
    build = "jobs-20261208-160346"
    hits: list[str] = []
    src = _source(tmp_path, {}, _manifest(build), hits)
    src._save_build(build)
    assert await src.fetch([]) == []
    assert hits == [f"{BASE}/manifest.json"]


@pytest.mark.asyncio
@pytest.mark.job_database_live_ok
async def test_later_run_reads_only_new_deltas(tmp_path: Path) -> None:
    old, mid, new = "jobs-a", "jobs-b", "jobs-c"
    delta_rows = [dict(ROWS[0], op="add"), dict(ROWS[1], op="drop")]
    files = {f"{BASE}/deltas/delta-{mid}.parquet": _parquet(delta_rows),
             f"{BASE}/deltas/delta-{new}.parquet": _parquet([dict(ROWS[2], op="add")])}
    deltas = [
        {"build": mid, "after": old, "url": f"{BASE}/deltas/delta-{mid}.parquet"},
        {"build": new, "after": mid, "url": f"{BASE}/deltas/delta-{new}.parquet"},
    ]
    hits: list[str] = []
    src = _source(tmp_path, files, _manifest(new, deltas), hits)
    src._save_build(old)

    found = await src.fetch([])

    assert [p.url for p in found] == ["https://job-boards.greenhouse.io/acme/jobs/1"]
    assert not any("jobs_0" in h for h in hits)  # no full chunk re-read
    assert src.last_build() == new


def test_unknown_last_build_falls_back_to_chunks(tmp_path: Path) -> None:
    src = JobDatabaseSource(tmp_path, manifest_url=f"{BASE}/manifest.json", now=lambda: NOW)
    urls = src.plan_files(_manifest("jobs-c", [{"build": "jobs-c", "after": "jobs-b", "url": "u"}]), "jobs-x")
    assert urls == [f"{BASE}/builds/jobs-c/jobs_0.parquet"]


@pytest.mark.asyncio
@pytest.mark.job_database_live_ok
async def test_failed_file_keeps_old_state_so_next_scan_retries(tmp_path: Path) -> None:
    build = "jobs-20261208-160346"
    hits: list[str] = []
    src = _source(tmp_path, {}, _manifest(build), hits)  # chunk answers 404
    errors: list[str] = []
    assert await src.fetch(errors) == []
    assert errors and "jobs_0.parquet" in errors[0]
    assert src.last_build() is None


@pytest.mark.asyncio
@pytest.mark.job_database_live_ok
async def test_manifest_error_is_reported_not_raised(tmp_path: Path) -> None:
    def handler(_request: httpx.Request) -> httpx.Response:
        return httpx.Response(503)

    src = JobDatabaseSource(
        tmp_path,
        manifest_url=f"{BASE}/manifest.json",
        http_client_factory=lambda: httpx.AsyncClient(transport=httpx.MockTransport(handler)),
    )
    errors: list[str] = []
    assert await src.fetch(errors) == []
    assert errors and "manifest" in errors[0]


def test_custom_keywords(tmp_path: Path) -> None:
    src = JobDatabaseSource(tmp_path, role_keywords=["mechanical"], now=lambda: NOW)
    row = {"url": "https://a.example/1", "title": "Mechanical Engineering Co-op",
           "location": "Toronto, ON", "country": "CA", "posted_at": None}
    assert src.matches(row, NOW) is not None
    assert src.matches(dict(row, title="Firmware Co-op"), NOW) is None


@pytest.mark.asyncio
@pytest.mark.job_database_live_ok
async def test_scout_stores_database_jobs(tmp_path: Path) -> None:
    from unittest.mock import MagicMock

    from app.db.models import Job
    from app.db.session import init_db
    from app.services.daemon.scout import ScoutService

    build = "jobs-20261208-160346"
    files = {f"{BASE}/builds/{build}/jobs_0.parquet": _parquet(ROWS)}
    src = _source(tmp_path, files, _manifest(build), [])
    sf = init_db(tmp_path / "t.db")
    bridge = MagicMock()
    bridge.settings.career_ops_dir = tmp_path / "career-ops"

    async def _scan():
        return []

    bridge.run_scan = _scan
    bridge.read_pending_pipeline = lambda: []
    scout = ScoutService(sf, bridge, job_database=src, greenhouse_boards=[], lever_companies=[],
                         ashby_companies=[])
    summary = await scout.run_cycle(enable_jobspy=False)

    assert summary.inserted == 2
    with sf() as session:
        jobs = session.query(Job).order_by(Job.id).all()
        assert {j.source for j in jobs} == {"aihawk-db"}
        assert jobs[0].description == "STM32 and RTOS work"
        assert jobs[0].posted_at == "2026-12-07"
