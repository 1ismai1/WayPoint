"""Fetch a posting's full job description from the ATS's public JSON API.

career-ops reports postings as URL + title only. Scoring a job from its title
alone gives near-random fit scores, so the worker fills the description in
before the Gatekeeper runs.
"""
from __future__ import annotations

import html
import logging
import re
from urllib.parse import urlparse

import httpx

logger = logging.getLogger(__name__)

_TAG_RE = re.compile(r"<[^>]+>")
_WS_RE = re.compile(r"\s+")
MAX_CHARS = 20000


def html_to_text(raw: str) -> str:
    text = html.unescape(raw or "")  # Greenhouse double-escapes its HTML
    text = re.sub(r"(?i)<\s*(br|/p|/li|/h\d)\s*/?>", "\n", text)
    text = _TAG_RE.sub(" ", text)
    text = html.unescape(text)
    lines = [_WS_RE.sub(" ", ln).strip() for ln in text.splitlines()]
    return "\n".join(ln for ln in lines if ln)[:MAX_CHARS]


def _segments(url: str) -> tuple[str, list[str]]:
    parsed = urlparse(url)
    return (parsed.hostname or "").lower(), [s for s in parsed.path.split("/") if s]


async def fetch_job_description(url: str, client: httpx.AsyncClient) -> str | None:
    """Best-effort JD text for Greenhouse, Lever, Ashby, SmartRecruiters (else plain HTML)."""
    host, seg = _segments(url)
    try:
        if host.endswith("greenhouse.io") and "jobs" in seg:
            board = seg[seg.index("jobs") - 1] if seg.index("jobs") > 0 else ""
            job_id = seg[seg.index("jobs") + 1] if len(seg) > seg.index("jobs") + 1 else ""
            if board and job_id:
                r = await client.get(f"https://boards-api.greenhouse.io/v1/boards/{board}/jobs/{job_id}")
                r.raise_for_status()
                return html_to_text(r.json().get("content") or "") or None

        if host == "jobs.lever.co" and len(seg) >= 2:
            r = await client.get(f"https://api.lever.co/v0/postings/{seg[0]}/{seg[1]}")
            r.raise_for_status()
            data = r.json()
            parts = [data.get("descriptionPlain") or ""]
            for block in data.get("lists") or []:
                parts.append(str(block.get("text") or ""))
                parts.append(html_to_text(str(block.get("content") or "")))
            parts.append(data.get("additionalPlain") or "")
            return "\n".join(p for p in parts if p).strip()[:MAX_CHARS] or None

        if host == "jobs.ashbyhq.com" and len(seg) >= 2:
            r = await client.get(f"https://api.ashbyhq.com/posting-api/job-board/{seg[0]}")
            r.raise_for_status()
            for job in r.json().get("jobs") or []:
                if str(job.get("id")) == seg[1] or str(job.get("jobUrl", "")).rstrip("/").endswith(seg[1]):
                    return (job.get("descriptionPlain") or "").strip()[:MAX_CHARS] or None
            return None

        if host.endswith("smartrecruiters.com") and len(seg) >= 2:
            company, posting_id = seg[0], seg[1].split("-")[0]
            r = await client.get(
                f"https://api.smartrecruiters.com/v1/companies/{company}/postings/{posting_id}"
            )
            r.raise_for_status()
            sections = ((r.json().get("jobAd") or {}).get("sections") or {}).values()
            text = "\n".join(html_to_text(str(s.get("text") or "")) for s in sections if isinstance(s, dict))
            return text.strip()[:MAX_CHARS] or None

        r = await client.get(url, follow_redirects=True)
        r.raise_for_status()
        if "html" not in r.headers.get("content-type", "html").lower():
            return None
        body = re.sub(r"(?is)<(script|style|noscript)\b.*?</\1>", " ", r.text[:500_000])
        return html_to_text(body) or None
    except Exception as exc:  # noqa: BLE001 - scoring falls back to the title
        logger.info("Could not fetch job description for %s: %s", url, exc)
        return None
