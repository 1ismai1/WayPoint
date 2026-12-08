from __future__ import annotations

import ipaddress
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
_SCRIPT_BLOCK_RE = re.compile(r"<script\b[^>]*>(.*?)</script>", re.IGNORECASE | re.DOTALL)
_JS_REDIRECT_RE = re.compile(
    r"\b(?:window\.|document\.|top\.|self\.)?location(?:\.href|\.replace|\.assign)?\s*(?:=(?!=)|\()",
    re.IGNORECASE,
)
_JS_STUB_MAX_BYTES = 8192
_MAX_BODY_BYTES = 512 * 1024  # never buffer large PDFs/binaries just to sniff redirects
_FALLBACK_STATUS_CODES = {401, 403, 429, 503}


def assert_safe_url(url: str, *, allow_local: bool = True) -> str:
    """Reject link-local / cloud metadata IPs and optionally private/loopback targets."""
    parsed = urlparse((url or "").strip())
    host = (parsed.hostname or "").strip().lower()
    if not host:
        raise ValueError(f"Disallowed or invalid URL (missing host): {url!r}")
    try:
        ip = ipaddress.ip_address(host)
    except ValueError:
        if not allow_local and host in {"localhost", "localhost.localdomain"}:
            raise ValueError(f"Disallowed local host in outbound URL: {url!r}")
        return url

    if ip.is_link_local or ip.is_unspecified or ip.is_multicast:
        raise ValueError(f"Disallowed link-local/metadata IP in URL: {url!r}")
    if not allow_local and (ip.is_loopback or ip.is_private or ip.is_reserved):
        raise ValueError(f"Disallowed private/loopback IP in outbound URL: {url!r}")
    return url


def _validate_url(url: str) -> str:
    """Validate http(s) scheme and non-empty host without stripping query parameters."""
    raw = (url or "").strip()
    parsed = urlparse(raw)
    scheme = parsed.scheme.lower()
    netloc = parsed.netloc.lower()

    if scheme not in _ALLOWED_SCHEMES or not netloc:
        raise ValueError(f"Disallowed or invalid URL (must be http/https): {url!r}")

    assert_safe_url(raw, allow_local=True)
    return urlunparse((scheme, netloc, parsed.path, parsed.params, parsed.query, ""))


def _canonicalize_url(url: str) -> str:
    """Validate http(s) scheme/host and strip tracking query parameters."""
    validated = _validate_url(url)
    parsed = urlparse(validated)

    filtered_params = [
        (key, value)
        for key, value in parse_qsl(parsed.query, keep_blank_values=True)
        if not key.lower().startswith(_TRACKING_PARAM_PREFIXES)
        and key.lower() not in _TRACKING_PARAM_NAMES
    ]
    cleaned_query = urlencode(filtered_params, doseq=True)
    return urlunparse((parsed.scheme, parsed.netloc, parsed.path, "", cleaned_query, ""))


def _is_js_or_meta_redirect_stub(body: str) -> bool:
    """Detect lightweight HTML stubs that redirect via meta refresh or JS location."""
    if not body:
        return False
    if _META_REFRESH_RE.search(body):
        return True
    if len(body) < _JS_STUB_MAX_BYTES and any(
        _JS_REDIRECT_RE.search(script) for script in _SCRIPT_BLOCK_RE.findall(body)
    ):
        return True
    return False


async def unwrap_and_canonicalize(
    url: str,
    playwright_fallback: Callable[[str], Awaitable[str]] | None = None,
) -> str:
    """Follow HTTP redirects with raw params intact, then strip tracking params at the end."""
    validated_raw = _validate_url(url)

    try:
        async with httpx.AsyncClient(follow_redirects=True, timeout=8.0) as client:
            async with client.stream("GET", validated_raw) as response:
                content_type = response.headers.get("content-type", "").lower()
                body_bytes = b""
                if not content_type or "html" in content_type:
                    async for chunk in response.aiter_bytes():
                        body_bytes += chunk
                        if len(body_bytes) >= _MAX_BODY_BYTES:
                            break
                encoding = response.encoding or "utf-8"
    except httpx.HTTPError:
        if playwright_fallback is not None:
            resolved = await playwright_fallback(validated_raw)
            return _canonicalize_url(resolved)
        raise

    resolved_response_url = _validate_url(str(response.url))

    if response.status_code in _FALLBACK_STATUS_CODES and playwright_fallback is not None:
        resolved = await playwright_fallback(resolved_response_url)
        return _canonicalize_url(resolved)

    body_text = body_bytes.decode(encoding, errors="replace")
    if (not content_type or "html" in content_type) and _is_js_or_meta_redirect_stub(body_text):
        if playwright_fallback is not None:
            resolved = await playwright_fallback(resolved_response_url)
            return _canonicalize_url(resolved)

    return _canonicalize_url(resolved_response_url)
