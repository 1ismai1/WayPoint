"""Intern / co-op jobs from AIHawk's public job database.

AIHawk (github.com/feder-cr/Jobs_Applier_AI_Agent_AIHawk, MIT) publishes a
merged job database on Hugging Face (dataset ``feder-cr/jobs``), rebuilt about
every 5 hours from ~40 public sources: Greenhouse / Lever / Ashby / Workday
feeds, Simplify and other intern lists, aggregators. Links point at the
employer's own posting, so no LinkedIn step is needed.

The full build is several GB, so this never downloads all of it:

* First run (or after a long gap): only the newest chunks, which cover the last
  ``days`` days (chunks are sorted newest first).
* Later runs: only the delta files published since the last build we read
  ("add" rows only).

Files are read in place with HTTP Range requests, and only the small columns
(url, title, company, location, country, date): descriptions are most of each
file and are skipped (the grader fetches the JD from the posting). That is
roughly 1-3 MB per file instead of ~30 MB. Rows are then filtered (CA/US,
intern/co-op title, role keywords, last ``days`` days). Only AIHawk's data is used, none of its
code: AIHawk itself fills *and submits* forms, which WayPoint never does.

The data's licences vary by source (ODbL, CC BY, CC BY-NC, ...): fine for
finding jobs to apply to, but don't republish the postings.
"""
from __future__ import annotations

import asyncio
import io
import json
import logging
import re
import tempfile
from collections.abc import Callable, Iterable
from dataclasses import dataclass
from datetime import date, datetime, timedelta, timezone
from pathlib import Path
from typing import Any

import httpx

from app.services.auto_apply.choice_answers import job_country
from app.services.gatekeeper import is_student_role

logger = logging.getLogger(__name__)

DEFAULT_MANIFEST_URL = (
    "https://huggingface.co/datasets/feder-cr/jobs/resolve/main/library/manifest.json"
)
SOURCE_NAME = "aihawk-db"
_STATE_FILE = "state.json"
# Deltas beyond this many builds (~2.5 days) cost more than re-reading the newest chunks.
_MAX_DELTAS = 12
_COLUMNS = ("url", "title", "company", "location", "country", "posted_at", "description", "op")

# Same targets as the JobSpy searches: firmware / embedded / hardware / silicon.
DEFAULT_ROLE_KEYWORDS = (
    "firmware", "embedded", "rtos", "hardware", "pcb", "electrical", "electronic",
    "electronics", "board design", "silicon", "post-silicon", "fpga", "asic", "rtl",
    "vlsi", "soc", "design verification", "hardware validation", "circuit", "analog",
    "mixed-signal", "digital design", "power electronics", "semiconductor",
    "mechatronics", "robotics", "computer engineering", "microcontroller", "iot",
)
_COUNTRY_CODES = {"CA": "Canada", "CAN": "Canada", "US": "US", "USA": "US"}


@dataclass(slots=True)
class DatabasePosting:
    title: str
    company: str
    url: str
    location: str
    country: str  # "Canada" or "US"
    posted_at: str | None  # YYYY-MM-DD
    description: str | None


def _keyword_re(keywords: Iterable[str]) -> re.Pattern[str]:
    words = [re.escape(k.strip().lower()) for k in keywords if k and k.strip()]
    return re.compile(r"\b(?:" + "|".join(words) + r")\b", re.IGNORECASE)


def _as_datetime(value: Any) -> datetime | None:
    if value is None or value == "":
        return None
    if isinstance(value, datetime):
        dt = value
    elif isinstance(value, date):
        dt = datetime(value.year, value.month, value.day)
    else:
        try:
            dt = datetime.fromisoformat(str(value).strip().replace("Z", "+00:00"))
        except ValueError:
            return None
    return dt if dt.tzinfo else dt.replace(tzinfo=timezone.utc)


def _text(value: Any) -> str:
    return "" if value is None else str(value).strip()


def posting_country(country: Any, location: str, url: str) -> str | None:
    """'Canada' / 'US' from the row's country code, else from the location text."""
    code = _text(country).upper()
    if code:
        return _COUNTRY_CODES.get(code)
    return job_country(location, url)


class JobDatabaseSource:
    """Reads new CA/US intern + co-op postings from AIHawk's database."""

    def __init__(
        self,
        cache_dir: Path,
        *,
        manifest_url: str = DEFAULT_MANIFEST_URL,
        days: int = 7,
        max_jobs: int = 200,
        max_download_mb: int = 400,
        role_keywords: Iterable[str] | None = None,
        http_client_factory: Callable[[], httpx.Client] | None = None,
        now: Callable[[], datetime] | None = None,
    ) -> None:
        self.cache_dir = Path(cache_dir)
        self.manifest_url = manifest_url
        self.days = max(1, int(days))
        self.max_jobs = max(1, int(max_jobs))
        self.max_download_bytes = max(1, int(max_download_mb)) * 1024 * 1024
        keywords = [k for k in (role_keywords or ()) if k and k.strip()]
        self._role_re = _keyword_re(keywords or DEFAULT_ROLE_KEYWORDS)
        self.last_fetched_bytes = 0
        self._http_client_factory = http_client_factory or (
            lambda: httpx.Client(
                timeout=httpx.Timeout(60.0, read=120.0),
                follow_redirects=True,
                headers={"User-Agent": "WayPoint"},
            )
        )
        self._now = now or (lambda: datetime.now(timezone.utc))

    # --- state -------------------------------------------------------------
    def _state_path(self) -> Path:
        return self.cache_dir / _STATE_FILE

    def last_build(self) -> str | None:
        try:
            data = json.loads(self._state_path().read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return None
        build = data.get("build") if isinstance(data, dict) else None
        return str(build) if build else None

    def _save_build(self, build: str) -> None:
        self.cache_dir.mkdir(parents=True, exist_ok=True)
        self._state_path().write_text(
            json.dumps({"build": build, "read_at": self._now().isoformat()}), encoding="utf-8"
        )

    # --- planning ----------------------------------------------------------
    def plan_files(self, manifest: dict[str, Any], last_build: str | None) -> list[str]:
        """URLs to read: deltas since ``last_build``, else the newest chunks."""
        build = _text(manifest.get("build"))
        if not build or build == last_build:
            return []
        deltas = [d for d in manifest.get("deltas") or [] if isinstance(d, dict)]
        if last_build:
            chain: list[dict[str, Any]] = []
            after = last_build
            by_after = {_text(d.get("after")): d for d in deltas}
            while after in by_after and len(chain) <= _MAX_DELTAS:
                step = by_after[after]
                chain.append(step)
                after = _text(step.get("build"))
                if after == build:
                    break
            if chain and after == build and len(chain) <= _MAX_DELTAS:
                urls = [_text(d.get("url")) for d in chain]
                if all(urls):
                    return urls
        return self._newest_chunk_urls(manifest)

    def _newest_chunk_urls(self, manifest: dict[str, Any]) -> list[str]:
        base = _text(manifest.get("base_url")).rstrip("/")
        if not base:
            base = self.manifest_url.rsplit("/", 1)[0] + "/builds/" + _text(manifest.get("build"))
        cutoff = self._now() - timedelta(days=self.days)
        urls: list[str] = []
        budget = self.max_download_bytes
        chunks = [c for c in manifest.get("chunks") or [] if isinstance(c, dict)]
        # Full chunks (with descriptions) first, then the small titles-only ones.
        chunks.sort(key=lambda c: bool(c.get("titles_only")))
        for chunk in chunks:
            name = _text(chunk.get("name"))
            newest = _as_datetime(chunk.get("newest"))
            if not name or (newest is not None and newest < cutoff):
                continue
            size = int(chunk.get("bytes") or 0)
            if urls and size > budget:
                continue
            budget -= size
            urls.append(f"{base}/{name}")
        return urls

    # --- filtering ---------------------------------------------------------
    def matches(self, row: dict[str, Any], cutoff: datetime) -> DatabasePosting | None:
        op = _text(row.get("op")).lower()
        if op and op != "add":
            return None
        url = _text(row.get("url"))
        title = _text(row.get("title"))
        if not url.startswith(("http://", "https://")) or not title:
            return None
        if not is_student_role(title, "") or not self._role_re.search(title):
            return None
        location = _text(row.get("location"))
        country = posting_country(row.get("country"), location, url)
        if country not in ("Canada", "US"):
            return None
        posted = _as_datetime(row.get("posted_at"))
        if posted is not None and posted < cutoff:
            return None
        return DatabasePosting(
            title=title,
            company=_text(row.get("company")) or "Unknown",
            url=url,
            location=location,
            country=country,
            posted_at=posted.date().isoformat() if posted else None,
            description=_text(row.get("description")) or None,
        )

    def filter_parquet(self, source: Any, cutoff: datetime) -> list[DatabasePosting]:
        """Matching rows of one parquet file (a path or a seekable file object).

        Only the small columns are read; job descriptions are skipped (the grader
        fetches the JD from the posting itself), which is most of each file.
        """
        import pyarrow.parquet as pq

        pf = pq.ParquetFile(source, pre_buffer=True)
        names = set(pf.schema_arrow.names)
        if "url" not in names or "title" not in names:
            raise ValueError(f"no url/title columns ({sorted(names)})")
        columns = [c for c in _COLUMNS if c in names and c != "description"]
        data = pf.read(columns=columns).to_pydict()
        found: list[DatabasePosting] = []
        for i, title in enumerate(data["title"]):
            # Cheap title check before building the whole row.
            if not title or not self._role_re.search(title) or not is_student_role(title, ""):
                continue
            hit = self.matches({c: data[c][i] for c in columns}, cutoff)
            if hit is not None:
                found.append(hit)
        return found

    def _read_remote(self, client: httpx.Client, url: str, cutoff: datetime) -> tuple[list[DatabasePosting], int]:
        """Filter a remote parquet file with HTTP range reads. Returns (hits, bytes fetched)."""
        try:
            reader = _RangeReader(client, url)
        except _NoRangeSupport:
            # Server ignored Range: fall back to downloading the whole file once.
            self.cache_dir.mkdir(parents=True, exist_ok=True)
            with tempfile.TemporaryDirectory(dir=self.cache_dir) as tmp:
                dest = Path(tmp) / "part.parquet"
                size = 0
                with client.stream("GET", url) as resp, dest.open("wb") as fh:
                    resp.raise_for_status()
                    for part in resp.iter_bytes(256 * 1024):
                        fh.write(part)
                        size += len(part)
                return self.filter_parquet(dest, cutoff), size
        with reader:
            return self.filter_parquet(reader, cutoff), reader.bytes_fetched

    # --- fetch -------------------------------------------------------------
    async def fetch(self, errors: list[str]) -> list[DatabasePosting]:
        """New matching postings since the last run (Canada first, newest first)."""
        return await asyncio.to_thread(self._fetch_sync, errors)

    def _fetch_sync(self, errors: list[str]) -> list[DatabasePosting]:
        cutoff = self._now() - timedelta(days=self.days)
        with self._http_client_factory() as client:
            try:
                resp = client.get(self.manifest_url)
                resp.raise_for_status()
                manifest = resp.json()
            except Exception as exc:  # noqa: BLE001
                errors.append(f"{SOURCE_NAME}: manifest: {exc!r}")
                return []
            if not isinstance(manifest, dict):
                errors.append(f"{SOURCE_NAME}: manifest is not an object")
                return []
            build = _text(manifest.get("build"))
            urls = self.plan_files(manifest, self.last_build())
            if not urls:
                return []

            seen: set[str] = set()
            found: list[DatabasePosting] = []
            failed = False
            fetched = 0
            for url in urls:
                name = url.rsplit("/", 1)[-1] or url
                try:
                    hits, size = self._read_remote(client, url, cutoff)
                except Exception as exc:  # noqa: BLE001
                    failed = True
                    errors.append(f"{SOURCE_NAME}: {name}: {exc!r}")
                    continue
                fetched += size
                for hit in hits:
                    if hit.url not in seen:
                        seen.add(hit.url)
                        found.append(hit)
            self.last_fetched_bytes = fetched
            if not failed and build:
                self._save_build(build)

        found.sort(key=lambda p: (p.country != "Canada", -(_ord(p.posted_at))))
        logger.info(
            "%s: %s matching posting(s) from %s file(s), %.1f MB downloaded",
            SOURCE_NAME, len(found), len(urls), fetched / 1e6,
        )
        return found[: self.max_jobs]


class _NoRangeSupport(Exception):
    pass


class _RangeReader(io.RawIOBase):
    """Seekable read-only view of a remote file; every read is an HTTP Range request."""

    def __init__(self, client: httpx.Client, url: str) -> None:
        super().__init__()
        self._client = client
        resp = client.get(url, headers={"Range": "bytes=0-0"})
        if resp.status_code != 206 or "/" not in resp.headers.get("content-range", ""):
            resp.close()
            raise _NoRangeSupport(url)
        total = resp.headers["content-range"].rsplit("/", 1)[1]
        if not total.isdigit():
            raise _NoRangeSupport(url)
        self._url = str(resp.url)  # after redirects (HF resolve -> CDN)
        self.size = int(total)
        self.bytes_fetched = len(resp.content)
        self._pos = 0

    def readable(self) -> bool:
        return True

    def seekable(self) -> bool:
        return True

    def tell(self) -> int:
        return self._pos

    def seek(self, offset: int, whence: int = io.SEEK_SET) -> int:
        base = {io.SEEK_SET: 0, io.SEEK_CUR: self._pos, io.SEEK_END: self.size}[whence]
        self._pos = max(0, base + offset)
        return self._pos

    def readinto(self, buffer: Any) -> int:
        want = min(len(buffer), self.size - self._pos)
        if want <= 0:
            return 0
        resp = self._client.get(
            self._url, headers={"Range": f"bytes={self._pos}-{self._pos + want - 1}"}
        )
        if resp.status_code != 206:
            raise OSError(f"range read failed: HTTP {resp.status_code}")
        data = resp.content[:want]
        buffer[: len(data)] = data
        self._pos += len(data)
        self.bytes_fetched += len(data)
        return len(data)


def _ord(posted_at: str | None) -> int:
    try:
        return date.fromisoformat(posted_at).toordinal() if posted_at else 0
    except ValueError:
        return 0
