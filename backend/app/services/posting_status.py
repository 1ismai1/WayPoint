"""Is a posting still open? Checked before grading and before the browser opens.

Only clear signals count as closed (adapted from AIHawk's docs/sites.md notes):

* Greenhouse / Lever / SmartRecruiters: their public job API answers 404.
* Greenhouse: the posting redirects to ``/<board>?error=true``.
* Ashby: the board's API lists jobs, and this one isn't among them.
* BambooHR: the posting redirects to the plain ``/careers`` list.
* Any site: the posting page itself answers 404 or 410.

Anything else (timeouts, 403 bot walls, unknown sites) counts as open, so a
live job is never skipped by mistake.
"""
from __future__ import annotations

import logging
from urllib.parse import parse_qs, urlparse

import httpx

logger = logging.getLogger(__name__)

_GONE = (404, 410)


def _parts(url: str) -> tuple[str, list[str]]:
    parsed = urlparse(url)
    return (parsed.hostname or "").lower(), [s for s in parsed.path.split("/") if s]


def _greenhouse_ids(host: str, seg: list[str], url: str) -> tuple[str, str] | None:
    if not host.endswith("greenhouse.io"):
        return None
    if "jobs" in seg:
        i = seg.index("jobs")
        if 0 < i < len(seg) - 1:
            return seg[i - 1], seg[i + 1]
    # boards.greenhouse.io/embed/job_app?for=<board>&token=<id>
    q = parse_qs(urlparse(url).query)
    board, token = (q.get("for") or [""])[0], (q.get("token") or [""])[0]
    if board and token:
        return board, token
    return None


async def closed_reason(url: str, client: httpx.AsyncClient) -> str | None:
    """A short reason when the posting has clearly closed, else None."""
    host, seg = _parts(url)
    try:
        gh = _greenhouse_ids(host, seg, url)
        if gh:
            r = await client.get(f"https://boards-api.greenhouse.io/v1/boards/{gh[0]}/jobs/{gh[1]}")
            if r.status_code in _GONE:
                return "Greenhouse says this posting no longer exists"
            return None

        if host == "jobs.lever.co" and len(seg) >= 2:
            r = await client.get(f"https://api.lever.co/v0/postings/{seg[0]}/{seg[1]}")
            if r.status_code in _GONE:
                return "Lever says this posting no longer exists"
            return None

        if host == "jobs.ashbyhq.com" and len(seg) >= 2:
            r = await client.get(f"https://api.ashbyhq.com/posting-api/job-board/{seg[0]}")
            if r.status_code != 200:
                return None
            jobs = r.json().get("jobs")
            if not isinstance(jobs, list) or not jobs:
                return None  # empty/odd board answer: not proof enough
            want = seg[1].lower()
            for job in jobs:
                if str(job.get("id", "")).lower() == want or str(job.get("jobUrl", "")).rstrip("/").lower().endswith(want):
                    return None
            return "No longer on the company's Ashby job board"

        if host.endswith("smartrecruiters.com") and len(seg) >= 2 and host.startswith("jobs."):
            posting_id = seg[1].split("-")[0]
            r = await client.get(
                f"https://api.smartrecruiters.com/v1/companies/{seg[0]}/postings/{posting_id}"
            )
            if r.status_code in _GONE:
                return "SmartRecruiters says this posting no longer exists"
            return None

        r = await client.get(url, follow_redirects=True)
        if r.status_code in _GONE:
            return f"The posting page is gone (HTTP {r.status_code})"
        final_host, final_seg = _parts(str(r.url))
        final_q = parse_qs(urlparse(str(r.url)).query)
        if final_host.endswith("greenhouse.io") and (final_q.get("error") or [""])[0] == "true":
            return "Greenhouse redirected to the board with error=true (posting closed)"
        if (
            host.endswith("bamboohr.com")
            and len(seg) >= 2
            and seg[0] == "careers"
            and final_host.endswith("bamboohr.com")
            and [s.lower() for s in final_seg] in (["careers"], ["careers", "list"], [])
        ):
            return "BambooHR redirected to its job list (posting closed)"
        return None
    except (httpx.HTTPError, ValueError) as exc:
        logger.info("Could not check whether %s is still open: %r", url, exc)
        return None
