"""Pick the browser tab an auto-fill run should work in.

The automation Chrome often holds several tabs: the posting, a sign-in page the
site opened in a new tab, an earlier job, Chrome's own New Tab page, and blank
tabs left by the browser agent. Taking "the newest tab" picked chrome://new-tab-page/
after a Workday sign-in while the form sat in another tab.
"""

from __future__ import annotations

import asyncio
from typing import Any
from urllib.parse import urlsplit

from app.services.auto_apply.frames import eval_with_timeout, readable_frames

# Never an application page.
_INTERNAL_PREFIXES = (
    "about:", "chrome:", "chrome-extension:", "chrome-search:", "chrome-untrusted:",
    "devtools:", "edge:", "data:", "view-source:", "blob:",
)
# WayPoint's own UI / API.
_WAYPOINT_PORTS = {"3000", "8000"}
_ATS_HOST_HINTS = (
    "myworkdayjobs", "workday", "successfactors", "greenhouse", "lever.co", "ashbyhq",
    "icims", "taleo", "ultipro", "ukg", "eightfold", "smartrecruiters", "jobvite",
    "bamboohr", "workable", "oraclecloud", "avature", "phenom",
)

# Visible application fields, the same idea as Tier 1's page probe but cheap:
# skips search bars, job-alert boxes and hidden inputs.
_COUNT_FORM_FIELDS_JS = """
() => {
  const vis = (el) => {
    const s = window.getComputedStyle(el);
    if (s.display === 'none' || s.visibility === 'hidden') return false;
    const r = el.getBoundingClientRect();
    return r.width > 0 && r.height > 0;
  };
  const skip = /(search|keyword|query|filter|newsletter|subscribe|frequency|alert)/i;
  let n = 0;
  for (const el of document.querySelectorAll('input, select, textarea')) {
    const t = (el.getAttribute('type') || el.tagName).toLowerCase();
    if (['hidden', 'submit', 'button', 'reset', 'image', 'search'].includes(t)) continue;
    if (el.disabled || !vis(el)) continue;
    const hint = [el.name, el.id, el.className, el.getAttribute('aria-label') || ''].join(' ');
    if (skip.test(hint)) continue;
    if (el.closest('header, nav, footer, [role="search"]')) continue;
    n += 1;
  }
  return n;
}
"""


def is_work_url(url: str | None) -> bool:
    """False for blank, browser-internal and WayPoint's own pages."""
    if not url:
        return False
    low = url.strip().lower()
    if low.startswith(_INTERNAL_PREFIXES):
        return False
    parts = urlsplit(low)
    host = parts.hostname or ""
    if host in ("localhost", "127.0.0.1", "[::1]", "::1") and str(parts.port or "") in _WAYPOINT_PORTS:
        return False
    return parts.scheme in ("http", "https", "file")


def _host(url: str | None) -> str:
    try:
        return (urlsplit(url or "").hostname or "").lower()
    except ValueError:
        return ""


def _site(host: str) -> str:
    """Registrable-ish domain: last two labels (careers.acme.com -> acme.com)."""
    labels = [p for p in host.split(".") if p]
    return ".".join(labels[-2:]) if len(labels) >= 2 else host


def _same_url(a: str | None, b: str | None) -> bool:
    return bool(a and b) and a.split("#")[0].rstrip("/") == b.split("#")[0].rstrip("/")


def score_page(
    url: str,
    *,
    job_url: str | None = None,
    last_url: str | None = None,
    field_count: int = 0,
    is_last_target: bool = False,
) -> int:
    """Higher = more likely the tab holding this job's application."""
    if not is_work_url(url):
        return -1
    score = 0
    if is_last_target:
        score += 1000  # the very tab the last run used (its URL may have changed)
    if _same_url(url, last_url):
        score += 200
    host = _host(url)
    job_host = _host(job_url)
    if job_host and host == job_host:
        score += 40
    elif job_host and _site(host) == _site(job_host):
        score += 30
    if any(h in host for h in _ATS_HOST_HINTS):
        score += 20
    if field_count > 0:
        score += 60
    return score


async def _target_id(page: Any) -> str | None:
    # Every CDP call is capped: a frozen background tab (Chrome Memory Saver)
    # can leave it unanswered forever.
    try:
        session = await asyncio.wait_for(page.context.new_cdp_session(page), 3)
    except Exception:  # noqa: BLE001
        return None
    try:
        info = await asyncio.wait_for(session.send("Target.getTargetInfo"), 3)
        return (info.get("targetInfo") or {}).get("targetId")
    except Exception:  # noqa: BLE001
        return None
    finally:
        try:
            await asyncio.wait_for(session.detach(), 2)
        except Exception:  # noqa: BLE001
            pass


async def page_target_id(page: Any) -> str | None:
    """Chrome's id for a tab: stays the same while the tab navigates."""
    return await _target_id(page)


async def _field_count(page: Any) -> int:
    # Extension iframes (password managers) and frozen tabs never answer:
    # skip the first, time out the second.
    best = 0
    frames = readable_frames(page) if hasattr(page, "frames") else [page]
    for frame in frames or [page]:
        n = await eval_with_timeout(frame, _COUNT_FORM_FIELDS_JS, timeout=2.0, default=0)
        try:
            best = max(best, int(n or 0))
        except (TypeError, ValueError):
            continue
    return best


async def pick_work_page(
    pages: list[Any],
    *,
    job_url: str | None = None,
    last_url: str | None = None,
    last_target_id: str | None = None,
) -> Any | None:
    """The tab to keep filling in, or None when only blank/internal tabs are open.

    Ranks: the tab the last run used > the last URL > a tab with form fields >
    the job's own site > a known ATS site > newer tabs.
    """
    best = None
    best_key: tuple[int, int] | None = None
    for idx, page in enumerate(pages):
        try:
            if page.is_closed():
                continue
            url = page.url
        except Exception:  # noqa: BLE001
            continue
        if not is_work_url(url):
            continue
        is_last = bool(last_target_id) and (await _target_id(page)) == last_target_id
        score = score_page(
            url,
            job_url=job_url,
            last_url=last_url,
            field_count=await _field_count(page),
            is_last_target=is_last,
        )
        key = (score, idx)  # ties: the newer tab
        if best_key is None or key > best_key:
            best, best_key = page, key
    return best


def pick_work_page_sync(pages: list[Any], page_url: str | None) -> Any | None:
    """No-await version for callers that only know a URL: exact URL first,
    else the newest real (non-blank, non-internal) tab."""
    open_pages = []
    for page in pages:
        try:
            if not page.is_closed() and is_work_url(page.url):
                open_pages.append(page)
        except Exception:  # noqa: BLE001
            continue
    if page_url:
        for page in open_pages:
            if _same_url(page.url, page_url):
                return page
    return open_pages[-1] if open_pages else None


# Path pieces that never identify one posting.
_GENERIC_SEGMENTS = {
    "apply", "applymanually", "autofillwithresume", "useMyLastApplication".lower(),
    "job", "jobs", "careers", "career", "en-us", "en", "posting", "postings",
    "application", "details", "view", "index.html", "",
}


def _job_keys(job_url: str | None) -> list[str]:
    """Pieces of the job URL that name this one posting: the last specific path
    segment (Workday slug ..._2024111, Greenhouse id) and long ids in the query."""
    from urllib.parse import parse_qsl, unquote

    try:
        parts = urlsplit(job_url or "")
    except ValueError:
        return []
    keys: list[str] = []
    for seg in reversed([unquote(s).lower() for s in parts.path.split("/")]):
        if seg in _GENERIC_SEGMENTS:
            continue
        if len(seg) >= 5 and any(ch.isdigit() for ch in seg):
            keys.append(seg)
        break
    for _, value in parse_qsl(parts.query):
        v = unquote(value).lower()
        if len(v) >= 4 and any(ch.isdigit() for ch in v) and "/" not in v:
            keys.append(v)
    return keys


def is_job_tab(url: str | None, job_url: str | None) -> bool:
    """True when an open tab is (a later step of) this job's own posting:
    same host and the posting's id in its URL. Workday adds /en-US/ and
    %2C to the path, so a plain startswith(job_url) missed the open form."""
    from urllib.parse import unquote

    if not is_work_url(url) or not job_url:
        return False
    if _same_url(url, job_url) or (url or "").startswith(job_url.rstrip("/")):
        return True
    if _host(url) != _host(job_url):
        return False
    low = unquote(url or "").lower()
    return any(k in low for k in _job_keys(job_url))


async def find_job_tab(
    pages: list[Any],
    *,
    job_url: str | None,
    last_url: str | None = None,
    last_target_id: str | None = None,
) -> Any | None:
    """The tab already holding THIS job (from an earlier run, a failed run or
    the human), or None. Stricter than pick_work_page: never another job's tab.

    Order: the tab the last run used > the last URL > a tab on the posting
    (with form fields first, then newer)."""
    best = None
    best_key: tuple[int, int] | None = None
    for idx, page in enumerate(pages):
        try:
            if page.is_closed():
                continue
            url = page.url
        except Exception:  # noqa: BLE001
            continue
        if not is_work_url(url):
            continue
        score = 0
        if last_target_id and (await _target_id(page)) == last_target_id:
            score += 1000
        if _same_url(url, last_url):
            score += 200
        if is_job_tab(url, job_url):
            score += 100
        if score == 0:
            continue
        if await _field_count(page) > 0:
            score += 60
        key = (score, idx)
        if best_key is None or key > best_key:
            best, best_key = page, key
    return best
