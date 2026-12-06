from __future__ import annotations

import re
from collections.abc import Awaitable, Callable
from urllib.parse import parse_qsl, urlencode, urlparse, urlunparse

import httpx

_ALLOWED_SCHEMES = {"http", "https"}
_TRACKING_PARAM_PREFIXES = ("utm_",)
_TRACKING_PARAM_NAMES = {
    "gh_src",
    "ref",
    "fbclid",
    "gclid",
    "mc_cid",
    "mc_eid",
    "igshid",
}

_META_REFRESH_RE = re.compile(
    r'<meta\b[^>]*http-equiv\s*=\s*["\']?\s*refresh\s*["\']?[^>]*>',
    re.IGNORECASE,
)
_JS_REDIRECT_RE = re.compile(
    r"(?:window\.)?location(?:\.href|\.replace|\.assign)?\s*[=(]",
    re.IGNORECASE,
)
_JS_STUB_MAX_BYTES = 8192
_FALLBACK_STATUS_CODES = {401, 403, 429, 503}


def _validate_and_canonicalize(url: str) -> str:
    """Validate http(s) scheme/host and strip tracking query parameters."""
    raw = (url or "").strip()
    parsed = urlparse(raw)
    scheme = parsed.scheme.lower()
    netloc = parsed.netloc.lower()

    if scheme not in _ALLOWED_SCHEMES or not netloc:
        raise ValueError(f"Disallowed or invalid URL (must be http/https): {url!r}")

    filtered_params = [
        (key, value)
        for key, value in parse_qsl(parsed.query, keep_blank_values=True)
        if not key.lower().startswith(_TRACKING_PARAM_PREFIXES)
        and key.lower() not in _TRACKING_PARAM_NAMES
    ]
    cleaned_query = urlencode(filtered_params, doseq=True)
    return urlunparse((scheme, netloc, parsed.path, "", cleaned_query, ""))


def _is_js_or_meta_redirect_stub(body: str) -> bool:
    """Detect lightweight HTML stubs that redirect via meta refresh or JS location."""
    if not body:
        return False
    if _META_REFRESH_RE.search(body):
        return True
    if len(body) < _JS_STUB_MAX_BYTES and _JS_REDIRECT_RE.search(body):
        return True
    return False


async def unwrap_and_canonicalize(
    url: str,
    playwright_fallback: Callable[[str], Awaitable[str]] | None = None,
) -> str:
    """Follow HTTP redirects, strip tracking params, and fall back to Playwright on JS stubs."""
    canonical_input = _validate_and_canonicalize(url)

    try:
        async with httpx.AsyncClient(follow_redirects=True, timeout=8.0) as client:
            response = await client.get(canonical_input)
    except httpx.HTTPError:
        if playwright_fallback is not None:
            resolved = await playwright_fallback(canonical_input)
            return _validate_and_canonicalize(resolved)
        raise

    final_url = _validate_and_canonicalize(str(response.url))

    if response.status_code in _FALLBACK_STATUS_CODES and playwright_fallback is not None:
        resolved = await playwright_fallback(final_url)
        return _validate_and_canonicalize(resolved)

    content_type = response.headers.get("content-type", "").lower()
    if (not content_type or "html" in content_type) and _is_js_or_meta_redirect_stub(
        response.text
    ):
        if playwright_fallback is not None:
            resolved = await playwright_fallback(final_url)
            return _validate_and_canonicalize(resolved)

    return final_url
