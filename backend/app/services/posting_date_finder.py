"""Find when a job was posted, for jobs whose scan source gave no date.

Tries, in order, for each URL we have (employer posting first, then the
job-board listing it came from):
  1. the ATS's public JSON API (Greenhouse, Lever, Ashby, SmartRecruiters, Workday),
  2. LinkedIn's public guest page ("2 weeks ago"),
  3. the page itself: schema.org JobPosting "datePosted" (most career sites embed it
     for Google Jobs), date meta tags, embedded JSON, or "Posted N days ago" text.

Everything is best-effort: any failure just means "no date".
"""
from __future__ import annotations

import json
import logging
import re
from collections.abc import Iterable
from datetime import date, datetime, timedelta, timezone
from typing import Any
from urllib.parse import urlparse

import httpx

from app.services.jd_fetcher import is_job_board_url

logger = logging.getLogger(__name__)

_MAX_AGE_DAYS = 730
_ISO_DATE_RE = re.compile(r"(\d{4})-(\d{2})-(\d{2})")
_JSON_LD_RE = re.compile(
    r'<script[^>]+type=["\']application/ld\+json["\'][^>]*>(.*?)</script>', re.I | re.S
)
_META_RE = re.compile(
    r'<meta[^>]+(?:itemprop|property|name)=["\']'
    r'(?:datePosted|article:published_time|og:published_time|published_time)["\']'
    r'[^>]*content=["\']([^"\']+)["\']',
    re.I,
)
_META_REV_RE = re.compile(
    r'<meta[^>]+content=["\']([^"\']+)["\'][^>]*(?:itemprop|property|name)=["\']'
    r'(?:datePosted|article:published_time|og:published_time)["\']',
    re.I,
)
_EMBEDDED_JSON_RE = re.compile(
    r'"(?:datePosted|postedDate|posted_date|postingDate|datePublished|publishedAt|'
    r'firstPublished|first_published|releasedDate|t_create)"\s*:\s*"?([^",}]{8,40})',
    re.I,
)
_LINKEDIN_AGO_RE = re.compile(r'posted-time-ago__text[^>]*>\s*([^<]+?)\s*<', re.I)
_LINKEDIN_ID_RE = re.compile(r"/jobs/view/(?:[^/?#]*?-)?(\d{6,})")
_RELATIVE_RE = re.compile(
    r"\b(?:posted|reposted|published|active)\s*:?\s*(?:on\s+)?"
    r"(today|just now|yesterday|\d+\+?\s*(?:minute|hour|day|week|month)s?\s+ago)",
    re.I,
)
_AGO_RE = re.compile(r"(\d+)(\+?)\s*(minute|hour|day|week|month)s?\s+ago", re.I)
_MONTHS = {
    m: i
    for i, names in enumerate(
        (("jan", "january"), ("feb", "february"), ("mar", "march"), ("apr", "april"),
         ("may",), ("jun", "june"), ("jul", "july"), ("aug", "august"),
         ("sep", "sept", "september"), ("oct", "october"), ("nov", "november"),
         ("dec", "december")),
        start=1,
    )
    for m in names
}
_MON = r"(jan(?:uary)?|feb(?:ruary)?|mar(?:ch)?|apr(?:il)?|may|june?|july?|aug(?:ust)?|sept?(?:ember)?|oct(?:ober)?|nov(?:ember)?|dec(?:ember)?)\.?"
# "Nov 21, 2026" / "November 21 2026" / "Sat Nov 21 02:01:00 UTC 2026" (Java Date.toString,
# SuccessFactors' datePosted meta) / "21 Nov 2026" / "21-Nov-2026"
_MON_DAY_YEAR_RE = re.compile(
    _MON + r"\s+(\d{1,2})(?:st|nd|rd|th)?,?\s+(?:\d{1,2}:\d{2}(?::\d{2})?\s+(?:[A-Z]{2,5}\s+)?)?(\d{4})\b", re.I
)
_DAY_MON_YEAR_RE = re.compile(r"\b(\d{1,2})(?:st|nd|rd|th)?[\s-]+" + _MON + r",?[\s-]+(\d{4})\b", re.I)
# A labelled posting date in the page text: "Date: Nov 21, 2026", "Posted on 21 Nov 2026",
# "Date Posted: 2026-11-21". Bare "Date:" counts (SuccessFactors/Radancy job headers);
# "Start date" / "Closing date" / "Updated" never do.
_LABELLED_DATE_RE = re.compile(
    r"(?<![A-Za-z])(?<!start )(?<!end )(?<!closing )(?<!close )(?<!expiry )(?<!expiration )"
    r"(?<!application )(?<!deadline )(?<!updated )(?<!effective )"
    r"(?:date\s+posted|posting\s+start\s+date|posting\s+date|job\s+posting\s+date|posted\s+date|posted\s+on|"
    r"date\s+published|published\s+on|date\s+de\s+publication|date\s+d.affichage|publi[ée]e?\s+le|posted|date)"
    r"\s*:?\s*([^\n<]{6,40})",
    re.I,
)


# "10/9/26", "09.10.2026", "9-10-2026": order depends on the page's locale.
_NUMERIC_DATE_RE = re.compile(r"^\s*(\d{1,2})[/.-](\d{1,2})[/.-](\d{2}|\d{4})\b")
_LANG_RE = re.compile(r'\blang=["\']([a-z]{2})[-_]([A-Za-z]{2})["\']', re.I)
_URL_LOCALE_RE = re.compile(r"[/_-]([a-z]{2})[_-]([A-Z]{2})(?:[/?#]|$)")
# Locales that write month first (SuccessFactors en_US: "10/9/26" = Oct 9).
_MONTH_FIRST = {"US", "PH", "FM", "MH", "PW"}


def page_month_first(page: str, url: str | None = None) -> bool | None:
    """True = M/D/Y, False = D/M/Y, None = unknown, from the page's lang tags / URL locale."""
    countries = [m.group(2).upper() for m in _LANG_RE.finditer(page[:400_000])]
    if url:
        m = _URL_LOCALE_RE.search(urlparse(url).path)
        if m:
            countries.insert(0, m.group(2).upper())
    for country in countries:
        return country in _MONTH_FIRST
    return None


def numeric_date(text: str, today: date | None = None, month_first: bool | None = None) -> str | None:
    """'10/9/26' → 2026-10-09 (M/D on US pages). With no locale, a reading that lands in
    the future or is impossible is dropped; if both fit, month-first wins (most ATSs)."""
    today = today or _today()
    m = _NUMERIC_DATE_RE.match(text or "")
    if not m:
        return None
    a, b, year = int(m.group(1)), int(m.group(2)), int(m.group(3))
    if year < 100:
        year += 2000
    readings = []
    order = [(a, b), (b, a)] if month_first is not False else [(b, a), (a, b)]
    for month, day in order:
        try:
            readings.append(_sane(date(year, month, day), today))
        except ValueError:
            readings.append(None)
    if month_first is not None:
        return readings[0]
    return readings[0] or readings[1]


def board_dated(source: str | None, url: str | None, listing_url: str | None) -> bool:
    """True when a job's date came from a job board, not from the employer's posting."""
    return (
        (source or "").lower().startswith("jobspy")
        or is_job_board_url(listing_url or "")
        or is_job_board_url(url or "")
    )


def _today() -> date:
    return datetime.now(timezone.utc).date()


def _sane(d: date | None, today: date) -> str | None:
    if d is None:
        return None
    if d > today + timedelta(days=1) or (today - d).days > _MAX_AGE_DAYS:
        return None
    return d.isoformat()


def normalize_date(value: Any, today: date | None = None) -> str | None:
    """ISO string / epoch seconds or ms / relative "3 days ago" → YYYY-MM-DD, or None."""
    today = today or _today()
    if value is None or value == "" or isinstance(value, bool):
        return None
    try:
        if isinstance(value, (int, float)):
            if value != value or value <= 0:
                return None
            secs = value / 1000 if value > 1e11 else value
            return _sane(datetime.fromtimestamp(secs, tz=timezone.utc).date(), today)
        text = str(value).strip()
        if text.isdigit() and len(text) >= 9:
            return normalize_date(int(text), today)
        m = _ISO_DATE_RE.search(text)
        if m:
            return _sane(date(int(m.group(1)), int(m.group(2)), int(m.group(3))), today)
        written = _written_date(text)
        if written is not None:
            return _sane(written, today)
        return relative_to_date(text, today)
    except (ValueError, OverflowError, OSError):
        return None


def _written_date(text: str) -> date | None:
    """'Nov 21, 2026' / 'Sat Nov 21 02:01:00 UTC 2026' / '21 November 2026' → date."""
    m = _MON_DAY_YEAR_RE.search(text)
    if m:
        mon, day, year = m.group(1), m.group(2), m.group(3)
    else:
        m = _DAY_MON_YEAR_RE.search(text)
        if not m:
            return None
        day, mon, year = m.group(1), m.group(2), m.group(3)
    month = _MONTHS.get(mon.lower().rstrip("."))
    if month is None:
        return None
    try:
        return date(int(year), month, int(day))
    except ValueError:
        return None


def relative_to_date(text: str, today: date | None = None) -> str | None:
    """'Posted 3 Days Ago' / 'yesterday' / '2 weeks ago' → date. '30+ days ago' → None."""
    today = today or _today()
    low = (text or "").strip().lower()
    if not low:
        return None
    if "today" in low or "just now" in low:
        return today.isoformat()
    if "yesterday" in low:
        return (today - timedelta(days=1)).isoformat()
    m = _AGO_RE.search(low)
    if not m:
        return None
    if m.group(2):  # "30+ days ago" only says "old", not when
        return None
    n, unit = int(m.group(1)), m.group(3)
    days = {"minute": 0, "hour": 0, "day": n, "week": 7 * n, "month": 30 * n}[unit]
    return _sane(today - timedelta(days=days), today)


def _walk_json_ld(node: Any) -> Iterable[dict[str, Any]]:
    if isinstance(node, list):
        for item in node:
            yield from _walk_json_ld(item)
    elif isinstance(node, dict):
        yield node
        for key in ("@graph", "itemListElement", "item"):
            if key in node:
                yield from _walk_json_ld(node[key])


def date_from_html(html_text: str, today: date | None = None, url: str | None = None) -> str | None:
    """Posting date from a job page's HTML, or None."""
    today = today or _today()
    page = html_text[:800_000]
    for block in _JSON_LD_RE.findall(page):
        try:
            data = json.loads(block.strip())
        except (ValueError, TypeError):
            continue
        for node in _walk_json_ld(data):
            kind = node.get("@type")
            kinds = kind if isinstance(kind, list) else [kind]
            if "JobPosting" in kinds and node.get("datePosted"):
                found = normalize_date(node["datePosted"], today)
                if found:
                    return found
    for rx in (_META_RE, _META_REV_RE):
        m = rx.search(page)
        if m:
            found = normalize_date(m.group(1), today)
            if found:
                return found
    m = _LINKEDIN_AGO_RE.search(page)
    if m:
        found = relative_to_date(m.group(1), today)
        if found:
            return found
    for m in _EMBEDDED_JSON_RE.finditer(page):
        found = normalize_date(m.group(1), today)
        if found:
            return found
    text = re.sub(r"<[^>]+>", " ", page)
    text = re.sub(r"&nbsp;|&#160;", " ", text)
    text = re.sub(r"[ \t\r\f\v]+", " ", text)
    m = _RELATIVE_RE.search(text)
    if m:
        found = relative_to_date(m.group(1), today)
        if found:
            return found
    month_first: bool | None = None
    for m in _LABELLED_DATE_RE.finditer(text):
        value = m.group(1)
        if _ISO_DATE_RE.match(value.strip()) or _written_date(value[:30]) is not None:
            found = normalize_date(value[:30], today)
            if found:
                return found
        elif _NUMERIC_DATE_RE.match(value):
            if month_first is None:
                month_first = page_month_first(page, url)
            found = numeric_date(value, today, month_first)
            if found:
                return found
    return None


def _segments(url: str) -> tuple[str, list[str]]:
    parsed = urlparse(url)
    return (parsed.hostname or "").lower(), [s for s in parsed.path.split("/") if s]


_LOCALE_RE = re.compile(r"^[a-z]{2}(?:-[A-Za-z]{2})?$")


async def _date_from_api(url: str, client: httpx.AsyncClient, today: date) -> str | None:
    host, seg = _segments(url)
    if host.endswith("greenhouse.io") and "jobs" in seg:
        i = seg.index("jobs")
        board = seg[i - 1] if i > 0 else ""
        job_id = seg[i + 1] if len(seg) > i + 1 else ""
        if board and job_id:
            r = await client.get(f"https://boards-api.greenhouse.io/v1/boards/{board}/jobs/{job_id}")
            r.raise_for_status()
            data = r.json()
            return normalize_date(data.get("first_published") or data.get("updated_at"), today)
    if host == "jobs.lever.co" and len(seg) >= 2:
        r = await client.get(f"https://api.lever.co/v0/postings/{seg[0]}/{seg[1]}")
        r.raise_for_status()
        return normalize_date(r.json().get("createdAt"), today)
    if host == "jobs.ashbyhq.com" and len(seg) >= 2:
        r = await client.get(f"https://api.ashbyhq.com/posting-api/job-board/{seg[0]}")
        r.raise_for_status()
        for job in r.json().get("jobs") or []:
            if str(job.get("id")) == seg[1] or str(job.get("jobUrl", "")).rstrip("/").endswith(seg[1]):
                return normalize_date(job.get("publishedAt"), today)
        return None
    if host.endswith("smartrecruiters.com") and len(seg) >= 2:
        posting_id = seg[1].split("-")[0]
        r = await client.get(f"https://api.smartrecruiters.com/v1/companies/{seg[0]}/postings/{posting_id}")
        r.raise_for_status()
        return normalize_date(r.json().get("releasedDate"), today)
    if (host.endswith("myworkdayjobs.com") or host.endswith("myworkdaysite.com")) and "job" in seg:
        rest = [s for s in seg if not _LOCALE_RE.match(s)]
        if rest and rest[0] == "recruiting" and len(rest) > 2:  # myworkdaysite.com/recruiting/<tenant>/<site>/...
            tenant, rest = rest[1], rest[2:]
        else:
            tenant = host.split(".")[0]
        if len(rest) >= 2 and "job" in rest:
            site = rest[0]
            tail = "/".join(rest[rest.index("job"):])
            r = await client.get(
                f"https://{host}/wday/cxs/{tenant}/{site}/{tail}", headers={"Accept": "application/json"}
            )
            r.raise_for_status()
            info = r.json().get("jobPostingInfo") or {}
            return normalize_date(info.get("startDate"), today) or relative_to_date(
                str(info.get("postedOn") or ""), today
            )
    if host.endswith("linkedin.com"):
        m = _LINKEDIN_ID_RE.search(urlparse(url).path)
        if m:
            r = await client.get(f"https://www.linkedin.com/jobs-guest/jobs/api/jobPosting/{m.group(1)}")
            r.raise_for_status()
            return date_from_html(r.text, today)
    return None


async def find_posted_date(
    urls: Iterable[str | None], client: httpx.AsyncClient, today: date | None = None
) -> str | None:
    """Best-effort YYYY-MM-DD a job was posted, trying every URL we know for it."""
    today = today or _today()
    seen: set[str] = set()
    for url in urls:
        if not url or url in seen or not url.startswith("http"):
            continue
        seen.add(url)
        try:
            found = await _date_from_api(url, client, today)
            if found:
                return found
        except Exception as exc:  # noqa: BLE001
            logger.info("Posted-date API lookup failed for %s: %s", url, exc)
        try:
            r = await client.get(url, follow_redirects=True)
            r.raise_for_status()
            if "html" in r.headers.get("content-type", "html").lower():
                found = date_from_html(r.text, today, str(r.url))
                if found:
                    return found
        except Exception as exc:  # noqa: BLE001
            logger.info("Posted-date page lookup failed for %s: %s", url, exc)
    return None
