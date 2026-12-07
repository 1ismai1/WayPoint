"""Find the employer's own posting behind a LinkedIn / Indeed listing.

Order: (1) LinkedIn's "Apply on company website" link, (2) the company's own
career board (tracked in career-ops/portals.yml, or guessed Greenhouse / Lever
/ Ashby / SmartRecruiters slugs) searched for the same title, (3) the
company's own careers site (careers.<company>.com / jobs.<company>.com) searched
through its Eightfold or Radancy job search, (4) a web search restricted to ATS
/ employer pages. Titles must match closely so a different
job at the same company is never picked.
"""

from __future__ import annotations

import asyncio
import html
import logging
import re
import unicodedata
from dataclasses import dataclass
from pathlib import Path
from typing import Any
from urllib.parse import parse_qs, quote_plus, unquote, urlparse

import httpx

from app.services.jd_fetcher import is_job_board_url, resolve_job_board_apply_url

logger = logging.getLogger(__name__)

_NOISE = {
    "the", "a", "an", "and", "of", "for", "to", "in", "at", "on", "with", "or",
    "intern", "interns", "internship", "internships", "co", "op", "coop", "ops",
    "student", "students", "stagiaire", "stage", "summer", "fall", "winter", "spring",
    "autumn", "term", "terms", "month", "months", "year", "round", "onsite", "remote",
    "hybrid", "canada", "usa", "us", "new", "grad", "graduate", "i", "ii", "iii", "iv",
    "january", "february", "march", "april", "may", "june", "july", "august",
    "september", "october", "november", "december", "jan", "feb", "mar", "apr", "jun",
    "jul", "aug", "sep", "sept", "oct", "nov", "dec", "careers", "career", "jobs", "job",
    "apply", "now", "opening", "position", "role", "en", "de", "la", "le", "des", "du",
}
_STUDENT_RE = re.compile(r"\b(intern|internship|co-?op|student|stagiaire|stage|placement)\b", re.I)
_COMPANY_SUFFIXES = {
    "inc", "incorporated", "corp", "corporation", "co", "company", "ltd", "limited",
    "llc", "plc", "gmbh", "ag", "sa", "group", "technologies", "technology", "holdings",
    "the", "canada", "usa", "us", "international",
}
_TRUSTED_ATS_HOSTS = (
    "myworkdayjobs.com", "myworkdaysite.com", "greenhouse.io", "lever.co", "ashbyhq.com",
    "smartrecruiters.com", "icims.com", "ultipro.com", "ultipro.ca", "ukg.net",
    "successfactors.com", "successfactors.eu", "taleo.net", "oraclecloud.com",
    "jobvite.com", "bamboohr.com", "workable.com", "recruitee.com", "dayforcehcm.com",
    "eightfold.ai", "phenompeople.com", "breezy.hr", "pinpointhq.com", "teamtailor.com",
)
_DDG_URL = "https://html.duckduckgo.com/html/?q="
_DDG_RESULT_RE = re.compile(r'<a[^>]+class="result__a"[^>]+href="([^"]+)"[^>]*>(.*?)</a>', re.S)
_RADANCY_LINK_RE = re.compile(r'<a[^>]+href="(/job/[^"]+)"[^>]*>(.*?)</a>', re.S)
_HEADERS = {
    "User-Agent": "Mozilla/5.0 (Windows NT 10.0; Win64; x64) AppleWebKit/537.36 "
    "(KHTML, like Gecko) Chrome/131.0 Safari/537.36",
    "Accept-Language": "en-US,en;q=0.9",
}


def _ascii(text: str) -> str:
    return unicodedata.normalize("NFKD", text or "").encode("ascii", "ignore").decode().lower()


def _tokens(text: str) -> list[str]:
    return re.findall(r"[a-z0-9]+", _ascii(text).replace("&", " and "))


def company_key(name: str) -> str:
    return "".join(t for t in _tokens(name) if t not in _COMPANY_SUFFIXES)


def _core(title: str, company: str = "") -> set[str]:
    drop = set(_tokens(company)) - {"engineering", "software", "hardware", "systems"}
    return {
        t for t in _tokens(title)
        if t not in _NOISE and t not in drop and not re.search(r"\d", t)
    }


def title_score(wanted: str, candidate: str, company: str = "") -> float:
    """0..1 similarity of two job titles, ignoring season / term / req-id noise.

    0 when one is a student role and the other isn't.
    """
    if bool(_STUDENT_RE.search(wanted)) and not _STUDENT_RE.search(candidate):
        return 0.0
    a, b = _core(wanted, company), _core(candidate, company)
    if not a or not b:
        return 1.0 if _tokens(wanted) == _tokens(candidate) else 0.0
    inter = len(a & b)
    jaccard = inter / len(a | b)
    if (a <= b or b <= a) and inter >= 2:
        jaccard = max(jaccard, 0.8 if len(a ^ b) <= 1 else 0.7)
    return jaccard


MATCH_THRESHOLD = 0.75

_SKIP_REASON_RE = re.compile(
    r"job-board listing|company's own site|linkedin easy apply|no company application link", re.I
)


def is_job_board_skip_reason(reason: str | None) -> bool:
    """True for the 'couldn't find the employer's posting' note, stale once a link is found."""
    return bool(reason) and bool(_SKIP_REASON_RE.search(reason or ""))


def _site_query(title: str, company: str = "") -> str:
    """Short keyword search for a careers site: the title's core words (+ intern/co-op)."""
    words = [t for t in _tokens(title) if t in _core(title, company)]
    words = list(dict.fromkeys(words))[:5]
    if _STUDENT_RE.search(title):
        words.append("intern")
    return " ".join(words) or title


@dataclass
class Posting:
    title: str
    url: str
    location: str = ""


def best_match(
    title: str, location: str | None, postings: list[Posting], company: str = ""
) -> Posting | None:
    scored = [(title_score(title, p.title, company), p) for p in postings]
    scored = [(s, p) for s, p in scored if s >= MATCH_THRESHOLD]
    if not scored:
        return None
    top = max(s for s, _ in scored)
    tied = [p for s, p in scored if s == top]
    if len(tied) > 1 and location:
        city = (_tokens(location.split(",")[0]) or [""])[0]
        for p in tied:
            if city and city in _tokens(p.location):
                return p
    return tied[0]


@dataclass
class Board:
    kind: str  # greenhouse | lever | ashby | smartrecruiters | workday
    slug: str
    host: str = ""
    site: str = ""


def board_from_careers_url(url: str) -> Board | None:
    parsed = urlparse(url or "")
    host = (parsed.hostname or "").lower()
    parts = [p for p in parsed.path.split("/") if p and not re.fullmatch(r"[a-z]{2}-[A-Z]{2}", p)]
    if host.endswith("myworkdayjobs.com") and parts:
        return Board("workday", host.split(".")[0], host=host, site=parts[0])
    if host.endswith("greenhouse.io") and parts:
        return Board("greenhouse", parts[0])
    if host.endswith("lever.co") and parts:
        return Board("lever", parts[0])
    if host.endswith("ashbyhq.com") and parts:
        return Board("ashby", parts[0])
    if host.endswith("smartrecruiters.com") and parts:
        return Board("smartrecruiters", parts[0])
    return None


def default_portal_paths(career_ops_dir: Path | None = None) -> list[Path]:
    from app.config import BACKEND_DIR, Settings

    base = career_ops_dir or Settings().career_ops_dir
    return [base / "portals.yml", BACKEND_DIR / "app" / "data" / "career_ops_seed" / "portals.yml"]


def load_portal_boards(paths: list[Path]) -> dict[str, Board]:
    """company_key -> Board from career-ops portals.yml tracked_companies."""
    try:
        import yaml
    except ImportError:  # pragma: no cover
        return {}
    boards: dict[str, Board] = {}
    for path in paths:
        if not path.is_file():
            continue
        try:
            data = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
        except (OSError, yaml.YAMLError):
            continue
        for entry in data.get("tracked_companies") or []:
            if not isinstance(entry, dict) or not entry.get("name"):
                continue
            board = board_from_careers_url(str(entry.get("careers_url") or ""))
            if board is not None:
                boards.setdefault(company_key(str(entry["name"])), board)
        if boards:
            break
    return boards


class DirectLinkFinder:
    def __init__(
        self,
        client: httpx.AsyncClient,
        portal_boards: dict[str, Board] | None = None,
        web_search: bool = True,
        search_pause_s: float = 2.0,
    ) -> None:
        self.client = client
        self.portal_boards = portal_boards or {}
        self.web_search = web_search
        self.search_pause_s = search_pause_s
        self._board_cache: dict[tuple[str, str], list[Posting] | None] = {}
        self._search_lock = asyncio.Lock()
        self._site_cache: dict[tuple[str, str], list[Posting] | None] = {}
        self.stats = {"linkedin": 0, "board": 0, "site": 0, "search": 0, "miss": 0}

    # -- public ---------------------------------------------------------------

    async def find(
        self, listing_url: str, company: str, title: str, location: str | None = None
    ) -> str | None:
        url = await self._from_listing(listing_url)
        if url:
            self.stats["linkedin"] += 1
            return url
        url = await self._from_company_board(company, title, location)
        if url:
            self.stats["board"] += 1
            return url
        url = await self._from_career_site(company, title, location)
        if url:
            self.stats["site"] += 1
            return url
        if self.web_search:
            url = await self._from_web_search(company, title, location)
            if url:
                self.stats["search"] += 1
                return url
        self.stats["miss"] += 1
        return None

    # -- 1. the listing's own apply link -------------------------------------

    async def _from_listing(self, listing_url: str) -> str | None:
        try:
            url = await resolve_job_board_apply_url(listing_url, self.client)
        except Exception as exc:  # noqa: BLE001
            logger.info("LinkedIn apply link lookup failed: %r", exc)
            return None
        if not url:
            return None
        # Ad-network wrappers (appcast, jobs2careers, ...) redirect to the employer.
        host = (urlparse(url).hostname or "").lower()
        if not any(host == h or host.endswith("." + h) for h in _TRUSTED_ATS_HOSTS):
            try:
                resp = await self.client.get(url, headers=_HEADERS, follow_redirects=True)
                final = str(resp.url)
                if final.startswith("http") and not is_job_board_url(final):
                    url = final
            except httpx.HTTPError:
                pass
        return url

    # -- 2. the company's career board ----------------------------------------

    def _boards_for(self, company: str) -> list[Board]:
        key = company_key(company)
        if not key:
            return []
        boards: list[Board] = []
        for name, board in self.portal_boards.items():
            if name == key or (len(name) >= 4 and (key.startswith(name) or name.startswith(key))):
                boards.append(board)
        words = [t for t in _tokens(company) if t not in _COMPANY_SUFFIXES]
        slugs = {key, "-".join(words)}
        for slug in sorted(s for s in slugs if len(s) >= 3):
            for kind in ("greenhouse", "lever", "ashby", "smartrecruiters"):
                boards.append(Board(kind, slug))
        return boards

    async def _from_company_board(
        self, company: str, title: str, location: str | None
    ) -> str | None:
        for board in self._boards_for(company):
            postings = await self._board_postings(board, title)
            if postings:
                hit = best_match(title, location, postings, company)
                if hit:
                    return hit.url
        return None

    async def _board_postings(self, board: Board, title: str) -> list[Posting] | None:
        # Workday / SmartRecruiters are searched per title; the others list everything.
        per_title = board.kind in ("workday", "smartrecruiters")
        cache_key = (f"{board.kind}:{board.host}:{board.slug}", title if per_title else "")
        if cache_key in self._board_cache:
            return self._board_cache[cache_key]
        postings: list[Posting] | None = None
        try:
            postings = await self._fetch_board(board, title)
        except (httpx.HTTPError, ValueError, KeyError, TypeError) as exc:
            logger.debug("Board %s/%s failed: %r", board.kind, board.slug, exc)
        self._board_cache[cache_key] = postings
        return postings

    async def _fetch_board(self, board: Board, title: str) -> list[Posting] | None:
        c = self.client
        if board.kind == "greenhouse":
            r = await c.get(f"https://boards-api.greenhouse.io/v1/boards/{board.slug}/jobs")
            if r.status_code != 200:
                return None
            return [
                Posting(j["title"], j["absolute_url"], (j.get("location") or {}).get("name", ""))
                for j in r.json().get("jobs", [])
            ]
        if board.kind == "lever":
            r = await c.get(f"https://api.lever.co/v0/postings/{board.slug}?mode=json")
            if r.status_code != 200 or not isinstance(r.json(), list):
                return None
            return [
                Posting(j["text"], j["hostedUrl"], (j.get("categories") or {}).get("location", ""))
                for j in r.json()
            ]
        if board.kind == "ashby":
            r = await c.get(f"https://api.ashbyhq.com/posting-api/job-board/{board.slug}")
            if r.status_code != 200:
                return None
            return [
                Posting(j["title"], j["jobUrl"], j.get("location", "") or "")
                for j in r.json().get("jobs", [])
            ]
        if board.kind == "smartrecruiters":
            r = await c.get(
                f"https://api.smartrecruiters.com/v1/companies/{board.slug}/postings",
                params={"q": " ".join(sorted(_core(title))) or title, "limit": 100},
            )
            if r.status_code != 200:
                return None
            return [
                Posting(
                    j["name"],
                    f"https://jobs.smartrecruiters.com/{board.slug}/{j['id']}",
                    (j.get("location") or {}).get("city", "") or "",
                )
                for j in r.json().get("content", [])
            ]
        if board.kind == "workday":
            r = await c.post(
                f"https://{board.host}/wday/cxs/{board.slug}/{board.site}/jobs",
                json={
                    "appliedFacets": {},
                    "limit": 20,
                    "offset": 0,
                    "searchText": " ".join(_tokens(title))[:120],
                },
                headers={"Accept": "application/json", **_HEADERS},
            )
            if r.status_code != 200:
                return None
            return [
                Posting(
                    j["title"],
                    f"https://{board.host}/{board.site}{j['externalPath']}",
                    j.get("locationsText", "") or "",
                )
                for j in r.json().get("jobPostings", [])
                if j.get("externalPath")
            ]
        return None

    # -- 3. the company's own careers site --------------------------------------

    def _career_hosts(self, company: str) -> list[str]:
        key = company_key(company)
        if len(key) < 3:
            return []
        return [f"careers.{key}.com", f"jobs.{key}.com"]

    async def _from_career_site(
        self, company: str, title: str, location: str | None
    ) -> str | None:
        query = _site_query(title, company)
        for host in self._career_hosts(company):
            cache_key = (host, query)
            if cache_key not in self._site_cache:
                postings: list[Posting] | None = None
                try:
                    postings = await self._search_career_site(host, query)
                except (httpx.HTTPError, ValueError, KeyError, TypeError) as exc:
                    logger.debug("Careers site %s failed: %r", host, exc)
                self._site_cache[cache_key] = postings
            postings = self._site_cache[cache_key]
            if postings:
                hit = best_match(title, location, postings, company)
                if hit:
                    return hit.url
        return None

    async def _search_career_site(self, host: str, query: str) -> list[Posting] | None:
        """Eightfold (/api/pcsx/search) or Radancy TalentBrew (/search-jobs?k=) search."""
        c = self.client
        domain = ".".join(host.split(".")[-2:])
        r = await c.get(
            f"https://{host}/api/pcsx/search",
            params={"domain": domain, "query": query, "location": "", "start": 0},
            headers={"Accept": "application/json", **_HEADERS},
        )
        if r.status_code == 200 and "json" in r.headers.get("content-type", ""):
            positions = ((r.json() or {}).get("data") or {}).get("positions") or []
            if positions:
                return [
                    Posting(
                        p["name"],
                        f"https://{host}{p['positionUrl']}?domain={domain}",
                        ", ".join(p.get("standardizedLocations") or p.get("locations") or []),
                    )
                    for p in positions
                    if p.get("name") and p.get("positionUrl")
                ]
        r = await c.get(f"https://{host}/search-jobs", params={"k": query}, headers=_HEADERS)
        if r.status_code != 200:
            return None
        postings = []
        for href, label in _RADANCY_LINK_RE.findall(r.text):
            text = html.unescape(re.sub(r"<[^>]+>", " ", label)).strip()
            if text:
                postings.append(Posting(text, f"https://{host}{href}"))
        return postings or None

    # -- 3. web search ---------------------------------------------------------

    async def _from_web_search(
        self, company: str, title: str, location: str | None
    ) -> str | None:
        query = f'"{company}" {title} careers apply'
        async with self._search_lock:  # one search at a time, politely spaced
            try:
                resp = await self.client.get(_DDG_URL + quote_plus(query), headers=_HEADERS)
            except httpx.HTTPError as exc:
                logger.info("Web search failed: %r", exc)
                return None
            finally:
                await asyncio.sleep(self.search_pause_s)
        if resp.status_code != 200:
            return None
        key = company_key(company)
        postings: list[Posting] = []
        for href, label in _DDG_RESULT_RE.findall(resp.text)[:10]:
            target = parse_qs(urlparse(html.unescape(href)).query).get("uddg", [href])[0]
            target = unquote(target)
            host = (urlparse(target).hostname or "").lower()
            if not target.startswith("https://") or is_job_board_url(target):
                continue
            trusted = any(host == h or host.endswith("." + h) for h in _TRUSTED_ATS_HOSTS)
            own_site = bool(key) and key[:6] in host.replace("-", "").replace(".", "")
            if not (trusted or own_site):
                continue
            text = re.sub(r"<[^>]+>", " ", html.unescape(label))
            postings.append(Posting(text, target))
        hit = best_match(title, location, postings, company)
        return hit.url if hit else None
