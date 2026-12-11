"""Read pages and frames without letting one bad frame freeze a whole fill.

The automation Chrome is the user's real Chrome: password-manager extensions
inject chrome-extension:// iframes into forms (Cisco Workday, 2026-12-11),
background tabs get frozen by Memory Saver, and cross-site widgets may never
give an execution context. A plain ``evaluate`` on any of those can wait
forever, which left Resume / the Workday Save-and-Continue re-run stuck right
after "Starting Tier 1".
"""

from __future__ import annotations

import asyncio
from typing import Any

# Frames worth reading: the page itself and http(s) / same-document children.
_READABLE_SCHEMES = ("http:", "https:", "file:", "about:blank", "about:srcdoc")


def is_readable_frame(frame: Any, page: Any | None = None) -> bool:
    """False for extension / devtools / data frames (never part of a form)."""
    try:
        if page is not None and frame == page.main_frame:
            return True
        url = (frame.url or "").strip().lower()
    except Exception:  # noqa: BLE001 - a detached frame
        return False
    if not url:
        return True  # a fresh same-origin iframe without a URL yet
    return url.startswith(_READABLE_SCHEMES)


def readable_frames(page: Any) -> list[Any]:
    """page.frames minus extension and other non-web frames, main frame first."""
    try:
        frames = list(page.frames)
    except Exception:  # noqa: BLE001
        return []
    return [f for f in frames if is_readable_frame(f, page)]


async def eval_with_timeout(
    target: Any, script: str, *args: Any, timeout: float = 4.0, default: Any = None
) -> Any:
    """``target.evaluate`` that gives up after ``timeout`` seconds (or on any
    error) and returns ``default``."""
    try:
        return await asyncio.wait_for(target.evaluate(script, *args), timeout)
    except Exception:  # noqa: BLE001 - Playwright errors, timeouts, closed targets
        return default
