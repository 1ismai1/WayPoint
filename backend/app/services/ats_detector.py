from __future__ import annotations

import re
from typing import Literal
from urllib.parse import urlparse

ATSType = Literal[
    "workday",
    "greenhouse",
    "lever",
    "ashby",
    "amd_icims",
    "tesla_custom",
    "ukg",
    "generic",
]


# Tesla serves localized career paths such as /en_CA/careers/... or /fr/careers/...
_TESLA_CAREERS_PATH_RE = re.compile(r"^/(?:[a-z]{2}(?:[_-][a-z]{2})?/)?careers(?:/|$)")


def detect_ats(url: str) -> ATSType:
    """Classify a canonicalized job URL into its target ATS platform."""
    parsed = urlparse((url or "").strip())
    host = (parsed.hostname or "").lower()
    path = (parsed.path or "").lower()

    if not host:
        return "generic"

    if (
        host == "myworkdayjobs.com"
        or host.endswith(".myworkdayjobs.com")
        or host.endswith(".myworkdaysite.com")
    ):
        return "workday"

    if host == "careers.amd.com" or host == "icims.com" or host.endswith(".icims.com"):
        return "amd_icims"

    if (
        host in {"tesla.com", "www.tesla.com"} and _TESLA_CAREERS_PATH_RE.match(path)
    ) or host == "careers.tesla.com":
        return "tesla_custom"

    if host == "greenhouse.io" or host.endswith(".greenhouse.io"):
        return "greenhouse"

    if host == "lever.co" or host.endswith(".lever.co"):
        return "lever"

    if host == "ashbyhq.com" or host.endswith(".ashbyhq.com"):
        return "ashby"

    # UKG Pro Recruiting (formerly UltiPro): recruiting.ultipro.com / .ca and
    # tenant hosts like abmgrp.rec.pro.ukg.net.
    if (
        host.endswith(".ultipro.com")
        or host.endswith(".ultipro.ca")
        or host.endswith(".ukg.net")
        or host == "ukg.net"
    ):
        return "ukg"

    return "generic"
