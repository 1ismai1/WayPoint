"""US jobs only at companies known to host J-1 interns (user rule, 2026-12-08).

The candidate is a Canadian student: a US internship needs a J-1 visa, which works
only if the employer agrees to host one. US jobs at companies not on the list in
app/data/j1_hosts.json are rejected before grading (no AI call). A posting that
mentions J-1 passes, and your own grade of 70+ always wins.
"""

from __future__ import annotations

import json
import re
from functools import lru_cache
from pathlib import Path

from app.services.auto_apply.choice_answers import job_country

HOSTS_FILE = Path(__file__).resolve().parents[1] / "data" / "j1_hosts.json"
J1_REJECT_REASON = "US job at a company not known to host J-1 interns."

_SUFFIX_RE = re.compile(
    r"\b(?:inc|incorporated|ltd|limited|llc|llp|corp|corporation|co|company|plc|gmbh|ulc)\b\.?",
    re.IGNORECASE,
)
_J1_MENTION_RE = re.compile(r"\bJ-?1\b(?:\s*visa|\s*intern|\s*student|\s*sponsor)?", re.IGNORECASE)


def _norm(text: str | None) -> str:
    text = _SUFFIX_RE.sub(" ", text or "")
    return " ".join(re.sub(r"[^a-z0-9]+", " ", text.lower()).split())


@lru_cache(maxsize=1)
def load_hosts() -> tuple[str, ...]:
    try:
        raw = json.loads(HOSTS_FILE.read_text(encoding="utf-8"))
    except (OSError, json.JSONDecodeError):
        return ()
    return tuple(h for h in (_norm(x) for x in raw.get("hosts", [])) if h)


def is_known_j1_host(company: str | None) -> bool:
    name = f" {_norm(company)} "
    return any(f" {host} " in name for host in load_hosts())


def j1_block_reason(
    company: str | None, location: str | None, url: str | None, jd_text: str | None
) -> str | None:
    """Reason to reject a US job up front, or None when it may be graded."""
    if job_country(location, url) != "US":
        return None
    if is_known_j1_host(company) or _J1_MENTION_RE.search(jd_text or ""):
        return None
    return J1_REJECT_REASON
