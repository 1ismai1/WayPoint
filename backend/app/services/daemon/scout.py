from __future__ import annotations

import asyncio
import json
import logging
import re
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import httpx
import jobspy
import pandas as pd
from pydantic import BaseModel, Field
from sqlalchemy import select
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import sessionmaker

from app.services.auto_apply.choice_answers import home_area, job_country
from app.db.models import DaemonState, Job, JobStatus
from app.services.ats_detector import detect_ats
from app.services.career_ops_bridge import CareerOpsBridge, posting_date
from app.services.direct_link_finder import (
    is_job_board_skip_reason,
    DirectLinkFinder,
    default_portal_paths,
    load_portal_boards,
)
from app.services.jd_fetcher import is_job_board_url
from app.services.job_database import SOURCE_NAME as JOB_DATABASE_SOURCE, JobDatabaseSource
from app.services.url_utils import _canonicalize_url, unwrap_and_canonicalize

logger = logging.getLogger(__name__)


class ScoutSummary(BaseModel):
    """Summary counters and non-fatal errors from one autopilot scout cycle."""

    discovered: int = 0
    inserted: int = 0
    duplicates: int = 0
    direct_links_checked: int = 0
    direct_links_found: int = 0
    errors: list[str] = Field(default_factory=list)


@dataclass(slots=True)
class _RawPosting:
    title: str
    company: str
    url: str
    location: str = ""
    source: str = "scout"
    description: str | None = None
    posted_at: str | None = None


_COMPANY_SUFFIX_RE = re.compile(
    r"\b(?:inc|incorporated|ltd|limited|llc|llp|corp|corporation|co|company|plc|gmbh|ulc)\b\.?",
    re.IGNORECASE,
)


def posting_key(title: str | None, company: str | None, location: str | None) -> tuple[str, str, str]:
    """Same job from two sources ("Kepler Communications" on Lever vs "...Inc." on LinkedIn).

    Title + company without legal suffixes + city (first part of the location), so the
    same title in two cities stays two jobs.
    """

    def norm(text: str | None) -> str:
        return " ".join(re.sub(r"[^a-z0-9]+", " ", (text or "").lower()).split())

    city = (location or "").split(",")[0]
    return norm(title), norm(_COMPANY_SUFFIX_RE.sub(" ", company or "")), norm(city)


def _load_boards_config(career_ops_dir: Path) -> dict[str, list[Any]]:
    boards_file = career_ops_dir / "boards.json"
    if not boards_file.is_file():
        return {}
    try:
        raw = json.loads(boards_file.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return {}
    if not isinstance(raw, dict):
        return {}
    cfg: dict[str, list[Any]] = {}
    for key, val in raw.items():
        if not isinstance(val, list):
            continue
        if key == "jobspy_searches":
            cfg[key] = [i for i in val if isinstance(i, dict) and str(i.get("term", "")).strip()]
        else:
            cfg[key] = [str(item).strip() for item in val if str(item).strip()]
    return cfg


def _safe_text(value: Any) -> str:
    if value is None:
        return ""
    try:
        if pd.isna(value):
            return ""
    except (TypeError, ValueError):
        pass
    return str(value).strip()


_INTERN_TERMS = "(intern OR internship OR co-op OR coop)"
_JOBSPY_ROLE_GROUPS = (
    '(firmware OR embedded OR "embedded software" OR RTOS)',
    '(hardware OR PCB OR "electrical engineering" OR "board design")',
    '(silicon OR "post-silicon" OR FPGA OR ASIC OR RTL OR "design verification" OR "hardware validation")',
)
# Canada gets a 4th group: most Canadian co-op titles say "Electrical/Computer
# Engineering Co-op" rather than firmware/embedded.
_CANADA_ROLE_GROUPS = _JOBSPY_ROLE_GROUPS + (
    '("electrical engineering" OR "computer engineering" OR electronics OR mechatronics)',
)
# Canada-only city searches: LinkedIn/Indeed cap a "Canada" search at a few dozen
# results, so the big hubs each get their own pass.
_CANADA_HUBS = (
    "Toronto, ON", "Ottawa, ON", "Kitchener, ON", "Montreal, QC", "Vancouver, BC", "Calgary, AB",
)
_HUB_TERM = f"(firmware OR embedded OR hardware OR electrical OR electronics) {_INTERN_TERMS}"
# Canada first and wider (more results, a week back); the US stays narrow because
# only J-1 host companies are kept there. Override with "jobspy_searches" in
# career-ops/boards.json.
DEFAULT_JOBSPY_SEARCHES: list[dict[str, Any]] = (
    [
        {"term": f"{roles} {_INTERN_TERMS}", "location": "Canada", "country_indeed": "canada",
         "results_wanted": 50, "hours_old": 168}
        for roles in _CANADA_ROLE_GROUPS
    ]
    + [
        {"term": _HUB_TERM, "location": hub, "country_indeed": "canada", "distance": 50,
         "results_wanted": 30, "hours_old": 168}
        for hub in _CANADA_HUBS
    ]
    + [
        {"term": f"{roles} {_INTERN_TERMS}", "location": "United States", "country_indeed": "usa",
         "results_wanted": 25, "hours_old": 72}
        for roles in _JOBSPY_ROLE_GROUPS
    ]
)


def default_jobspy_searches(home: tuple[str, str]) -> list[dict[str, Any]]:
    """Searches near your profile's city first (~60 mi), then Canada, then the US."""
    city, prov = home
    local: list[dict[str, Any]] = []
    if city and job_country(f"{city}, {prov}") == "Canada":
        local = [
            {"term": f"{roles} {_INTERN_TERMS}", "location": f"{city}, {prov}",
             "country_indeed": "canada", "distance": 60, "results_wanted": 30, "hours_old": 168}
            for roles in _CANADA_ROLE_GROUPS
        ]
    return local + DEFAULT_JOBSPY_SEARCHES


class ScoutService:
    """Polls career-ops, direct ATS JSON endpoints, and opt-in JobSpy into SQLite."""

    def __init__(
        self,
        db_session_factory: sessionmaker,
        career_ops_bridge: CareerOpsBridge,
        *,
        greenhouse_boards: Sequence[str] | None = None,
        lever_companies: Sequence[str] | None = None,
        ashby_companies: Sequence[str] | None = None,
        http_client_factory: Callable[[], httpx.AsyncClient] | None = None,
        jobspy_runner: Callable[..., Any] | None = None,
        jobspy_searches: Sequence[dict[str, Any]] | None = None,
        jobspy_pause_s: float = 2.0,
        direct_link_finder_factory: Callable[[httpx.AsyncClient], DirectLinkFinder] | None = None,
        direct_links_per_cycle: int = 100,
        telemetry: Any = None,
        job_database: JobDatabaseSource | None = None,
    ) -> None:
        self.db_session_factory = db_session_factory
        self.telemetry = telemetry
        self.job_database = job_database
        portal_boards = load_portal_boards(
            default_portal_paths(career_ops_bridge.settings.career_ops_dir)
        )
        self._finder_factory = direct_link_finder_factory or (
            lambda client: DirectLinkFinder(client, portal_boards)
        )
        self.direct_links_per_cycle = direct_links_per_cycle
        self.career_ops_bridge = career_ops_bridge

        boards_cfg = _load_boards_config(career_ops_bridge.settings.career_ops_dir)
        self.greenhouse_boards = list(
            greenhouse_boards if greenhouse_boards is not None else boards_cfg.get("greenhouse", [])
        )
        self.lever_companies = list(
            lever_companies if lever_companies is not None else boards_cfg.get("lever", [])
        )
        self.ashby_companies = list(
            ashby_companies if ashby_companies is not None else boards_cfg.get("ashby", [])
        )
        self._http_client_factory = http_client_factory or (
            lambda: httpx.AsyncClient(timeout=10.0)
        )
        self._jobspy_runner = jobspy_runner or jobspy.scrape_jobs
        self.jobspy_searches = list(
            jobspy_searches
            if jobspy_searches is not None
            else boards_cfg.get("jobspy_searches") or default_jobspy_searches(home_area())
        )
        self._jobspy_pause_s = jobspy_pause_s

    async def _fetch_greenhouse_board(
        self, client: httpx.AsyncClient, board: str
    ) -> list[_RawPosting]:
        url = f"https://boards-api.greenhouse.io/v1/boards/{board}/jobs?content=true"
        resp = await client.get(url)
        resp.raise_for_status()
        payload = resp.json()
        postings: list[_RawPosting] = []
        for item in payload.get("jobs") or []:
            if not isinstance(item, dict):
                continue
            job_url = str(item.get("absolute_url") or "").strip()
            if not job_url:
                continue
            loc = item.get("location")
            location = str(loc.get("name") or "").strip() if isinstance(loc, dict) else ""
            postings.append(
                _RawPosting(
                    title=str(item.get("title") or "Firmware / Hardware Intern").strip(),
                    company=board.replace("-", " ").title(),
                    url=job_url,
                    location=location,
                    source="greenhouse_api",
                    description=str(item.get("content") or "").strip() or None,
                    posted_at=posting_date(item.get("first_published") or item.get("updated_at")),
                )
            )
        return postings

    async def _fetch_lever_company(
        self, client: httpx.AsyncClient, company: str
    ) -> list[_RawPosting]:
        url = f"https://api.lever.co/v0/postings/{company}?mode=json"
        resp = await client.get(url)
        resp.raise_for_status()
        payload = resp.json()
        if not isinstance(payload, list):
            return []
        postings: list[_RawPosting] = []
        for item in payload:
            if not isinstance(item, dict):
                continue
            job_url = str(item.get("hostedUrl") or "").strip()
            if not job_url:
                continue
            cats = item.get("categories")
            location = str(cats.get("location") or "").strip() if isinstance(cats, dict) else ""
            postings.append(
                _RawPosting(
                    title=str(item.get("text") or "Firmware / Hardware Intern").strip(),
                    company=company.replace("-", " ").title(),
                    url=job_url,
                    location=location,
                    source="lever_api",
                    description=str(item.get("descriptionPlain") or "").strip() or None,
                    posted_at=posting_date(item.get("createdAt")),
                )
            )
        return postings

    async def _fetch_ashby_company(
        self, client: httpx.AsyncClient, company: str
    ) -> list[_RawPosting]:
        url = f"https://api.ashbyhq.com/posting-api/job-board/{company}"
        resp = await client.get(url)
        resp.raise_for_status()
        payload = resp.json()
        postings: list[_RawPosting] = []
        for item in payload.get("jobs") or []:
            if not isinstance(item, dict):
                continue
            job_url = str(item.get("jobUrl") or "").strip()
            if not job_url:
                continue
            postings.append(
                _RawPosting(
                    title=str(item.get("title") or "Firmware / Hardware Intern").strip(),
                    company=company.replace("-", " ").title(),
                    url=job_url,
                    location=str(item.get("location") or "").strip(),
                    source="ashby_api",
                    description=str(item.get("descriptionPlain") or "").strip() or None,
                    posted_at=posting_date(item.get("publishedAt")),
                )
            )
        return postings

    async def _poll_direct_ats_endpoints(self, errors: list[str]) -> list[_RawPosting]:
        if not (self.greenhouse_boards or self.lever_companies or self.ashby_companies):
            return []

        collected: list[_RawPosting] = []
        async with self._http_client_factory() as client:
            for board in self.greenhouse_boards:
                try:
                    collected.extend(await self._fetch_greenhouse_board(client, board))
                except Exception as exc:  # noqa: BLE001
                    errors.append(f"greenhouse[{board}]: {exc}")

            for company in self.lever_companies:
                try:
                    collected.extend(await self._fetch_lever_company(client, company))
                except Exception as exc:  # noqa: BLE001
                    errors.append(f"lever[{company}]: {exc}")

            for company in self.ashby_companies:
                try:
                    collected.extend(await self._fetch_ashby_company(client, company))
                except Exception as exc:  # noqa: BLE001
                    errors.append(f"ashby[{company}]: {exc}")

        return collected

    async def _poll_job_database(self, errors: list[str]) -> list[_RawPosting]:
        """New CA/US intern postings from AIHawk's job database (direct employer links)."""
        if self.job_database is None:
            return []
        try:
            found = await self.job_database.fetch(errors)
        except Exception as exc:  # noqa: BLE001
            errors.append(f"{JOB_DATABASE_SOURCE}: {exc!r}")
            return []
        return [
            _RawPosting(
                title=p.title,
                company=p.company,
                url=p.url,
                location=p.location,
                source=JOB_DATABASE_SOURCE,
                description=p.description,
                posted_at=p.posted_at,
            )
            for p in found
        ]

    async def _poll_jobspy(self, errors: list[str]) -> list[_RawPosting]:
        postings: list[_RawPosting] = []
        seen_urls: set[str] = set()
        for idx, search in enumerate(self.jobspy_searches):
            if idx and self._jobspy_pause_s:
                # Space out LinkedIn/Indeed requests to avoid rate limiting.
                await asyncio.sleep(self._jobspy_pause_s)
            for posting in await self._run_jobspy_search(search, errors):
                if posting.url in seen_urls:
                    continue
                seen_urls.add(posting.url)
                postings.append(posting)
        return postings

    async def _run_jobspy_search(
        self, search: dict[str, Any], errors: list[str]
    ) -> list[_RawPosting]:
        try:
            df = await asyncio.to_thread(
                self._jobspy_runner,
                site_name=list(search.get("sites") or ["indeed", "linkedin"]),
                search_term=search["term"],
                location=search.get("location", "Canada"),
                country_indeed=search.get("country_indeed", "canada"),
                results_wanted=int(search.get("results_wanted", 40)),
                hours_old=int(search.get("hours_old", 72)),
                distance=int(search.get("distance", 50)),
                fetch_description=True,
                verbose=0,
            )
        except Exception as exc:  # noqa: BLE001
            errors.append(f"jobspy[{search.get('term')} @ {search.get('location')}]: {exc}")
            return []

        if df is None or getattr(df, "empty", True):
            return []

        postings: list[_RawPosting] = []
        for row in df.to_dict(orient="records"):
            job_url = _safe_text(row.get("job_url_direct")) or _safe_text(row.get("job_url"))
            if not job_url:
                continue
            postings.append(
                _RawPosting(
                    title=_safe_text(row.get("title")) or "Engineering Intern",
                    company=_safe_text(row.get("company")) or "Unknown",
                    url=job_url,
                    location=_safe_text(row.get("location")),
                    source=f"jobspy:{_safe_text(row.get('site')) or 'board'}",
                    description=_safe_text(row.get("description")) or None,
                    posted_at=posting_date(row.get("date_posted")),
                )
            )
        return postings

    async def _canonicalize_posting_url(self, raw_url: str) -> str:
        # Direct ATS links (Greenhouse, Lever, Workday, ...) never redirect through
        # trackers; skip the network round-trip and just strip tracking params.
        if detect_ats(raw_url) != "generic":
            return _canonicalize_url(raw_url)
        try:
            return await unwrap_and_canonicalize(raw_url)
        except httpx.HTTPError:
            return _canonicalize_url(raw_url)

    async def run_cycle(self, enable_jobspy: bool = False) -> ScoutSummary:
        """Run one discovery cycle across career-ops, direct ATS APIs, and opt-in JobSpy.

        Each source is saved as soon as it finishes, so jobs show up in the UI
        (and get scored) even while the slower JobSpy searches are still running.
        """
        summary = ScoutSummary()
        if self.telemetry is not None:
            self.telemetry.start_scout()

        career_ops_postings: list[_RawPosting] = []
        try:
            scanned = await self.career_ops_bridge.run_scan()
            items = self._from_scanned(scanned)
            career_ops_postings.extend(items)
            if self.telemetry is not None and items:
                self.telemetry.record_scout_source("career-ops", len(items))
        except Exception as exc:  # noqa: BLE001
            summary.errors.append(f"career-ops: {exc}")
        # career-ops records every posting it reports in its own history and never
        # reports it again; its pending pipeline is the durable copy, so re-read it
        # every cycle (already-imported URLs are skipped as duplicates).
        try:
            pending_items = self._from_scanned(self.career_ops_bridge.read_pending_pipeline())
            career_ops_postings.extend(pending_items)
        except Exception as exc:  # noqa: BLE001
            summary.errors.append(f"career-ops pipeline: {exc}")
        ats_items = await self._poll_direct_ats_endpoints(summary.errors)
        career_ops_postings.extend(ats_items)
        if self.telemetry is not None and ats_items:
            self.telemetry.record_scout_source("ats-feeds", len(ats_items))
        await self._store_postings(career_ops_postings, summary)

        if self.job_database is not None:
            db_items = await self._poll_job_database(summary.errors)
            if self.telemetry is not None and db_items:
                self.telemetry.record_scout_source(JOB_DATABASE_SOURCE, len(db_items))
            await self._store_postings(db_items, summary)

        if enable_jobspy:
            jobspy_items = await self._poll_jobspy(summary.errors)
            if self.telemetry is not None and jobspy_items:
                self.telemetry.record_scout_source("jobspy", len(jobspy_items))
            await self._store_postings(jobspy_items, summary)

        try:
            await self.resolve_direct_links(summary)
        except Exception as exc:  # noqa: BLE001
            summary.errors.append(f"direct links: {exc}")
        if self.telemetry is not None:
            self.telemetry.finish_scout(summary.inserted, summary.duplicates, summary.errors)
        return summary

    async def resolve_direct_links(self, summary: ScoutSummary | None = None) -> ScoutSummary:
        """Point LinkedIn / Indeed jobs at the employer's own posting.

        The listing stays in Job.listing_url. A job whose employer posting is
        already in the queue is dropped as a duplicate (if untouched). Jobs with
        no direct link found are re-checked after 3 days.
        """
        summary = summary or ScoutSummary()
        active = (
            JobStatus.SCOUTED.value,
            JobStatus.READY_FOR_REVIEW.value,
            JobStatus.NEEDS_HUMAN_AUTH.value,
        )
        retry_before = datetime.now(timezone.utc) - timedelta(days=3)
        with self.db_session_factory() as session:
            rows = session.scalars(
                select(Job)
                .where(Job.status.in_(active))
                .order_by(Job.fit_score.desc().nulls_last(), Job.created_at.desc())
            ).all()
            todo = []
            for job in rows:
                if not is_job_board_url(job.url):
                    continue
                checked = job.direct_link_checked_at
                if checked is not None and checked.tzinfo is None:
                    checked = checked.replace(tzinfo=timezone.utc)
                if checked is not None and checked > retry_before:
                    continue
                todo.append((job.id, job.url, job.company, job.title, job.location))
                if len(todo) >= self.direct_links_per_cycle:
                    break
        if not todo:
            return summary

        sem = asyncio.Semaphore(6)
        async with httpx.AsyncClient(timeout=15.0, follow_redirects=True) as client:
            finder = self._finder_factory(client)

            async def _one(item: tuple) -> tuple[int, str, str | None]:
                job_id, url, company, title, location = item
                async with sem:
                    try:
                        found = await finder.find(url, company, title, location)
                    except Exception as exc:  # noqa: BLE001
                        logger.info("Direct link lookup failed for job %s: %r", job_id, exc)
                        found = None
                return job_id, url, found

            results = await asyncio.gather(*(_one(item) for item in todo))

        now = datetime.now(timezone.utc)
        with self.db_session_factory() as session:
            for job_id, listing, direct in results:
                job = session.get(Job, job_id)
                if job is None or job.url != listing:
                    continue
                summary.direct_links_checked += 1
                job.direct_link_checked_at = now
                if not direct:
                    continue
                direct = _canonicalize_url(direct)
                summary.direct_links_found += 1
                other = session.scalar(select(Job).where(Job.url == direct, Job.id != job_id))
                if other is not None:
                    # Employer posting already queued: remember the listing there so
                    # the next scan skips it, and drop this copy if it's untouched.
                    other.listing_url = other.listing_url or listing
                    if job.status == JobStatus.SCOUTED.value and job.user_fit_score is None:
                        session.delete(job)
                    continue
                job.listing_url = listing
                job.url = direct
                job.ats_type = detect_ats(direct)
                if is_job_board_skip_reason(job.dealbreaker_reason):
                    job.dealbreaker_reason = None
            session.commit()
        logger.info(
            "Direct links: %s found of %s checked (%s)",
            summary.direct_links_found,
            summary.direct_links_checked,
            getattr(finder, "stats", {}),
        )
        return summary

    @staticmethod
    def _from_scanned(scanned: Sequence[Any]) -> list[_RawPosting]:
        return [
            _RawPosting(
                title=item.title or "Engineering Intern",
                company=item.company or "Unknown",
                url=item.url,
                location=item.location,
                source=item.source or "career-ops",
                posted_at=getattr(item, "posted_at", None),
            )
            for item in scanned
        ]

    async def _store_postings(self, raw_postings: list[_RawPosting], summary: ScoutSummary) -> None:
        summary.discovered += len(raw_postings)

        canonicalized: list[tuple[str, _RawPosting]] = []
        for item in raw_postings:
            try:
                canon = await self._canonicalize_posting_url(item.url)
                canonicalized.append((canon, item))
            except Exception as exc:  # noqa: BLE001
                summary.errors.append(f"url[{item.url}]: {exc}")

        seen_in_batch: set[str] = set()
        with self.db_session_factory() as session:
            existing_urls = set(session.scalars(select(Job.url)).all())
            existing_urls |= {
                u for u in session.scalars(select(Job.listing_url)).all() if u
            }
            existing_keys = {
                posting_key(t, c, loc)
                for t, c, loc in session.execute(select(Job.title, Job.company, Job.location)).all()
            }

            for canon_url, item in canonicalized:
                key = posting_key(item.title, item.company, item.location)
                if canon_url in seen_in_batch or canon_url in existing_urls or (
                    key[0] and key[1] not in ("", "unknown") and key in existing_keys
                ):
                    summary.duplicates += 1
                    continue

                seen_in_batch.add(canon_url)
                existing_urls.add(canon_url)
                existing_keys.add(key)
                # Savepoint per row: a URL staged concurrently from the UI raises
                # IntegrityError here and must not roll back the whole scout batch.
                try:
                    with session.begin_nested():
                        session.add(
                            Job(
                                url=canon_url,
                                title=item.title or "Engineering Intern",
                                company=item.company or "Unknown",
                                location=item.location or None,
                                source=item.source,
                                ats_type=detect_ats(canon_url),
                                description=item.description,
                                posted_at=item.posted_at,
                                status=JobStatus.SCOUTED.value,
                            )
                        )
                except IntegrityError:
                    summary.duplicates += 1
                    continue
                summary.inserted += 1

            daemon_state = session.get(DaemonState, 1)
            if daemon_state is not None:
                daemon_state.last_scout_at = datetime.now(timezone.utc)
            session.commit()
