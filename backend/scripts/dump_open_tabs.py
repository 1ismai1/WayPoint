"""Save the open job-site tabs of WayPoint's Chrome for debugging auto-fill.

Usage (backend folder, Chrome started with launch_waypoint_chrome.bat):
    .venv\\Scripts\\python.exe scripts\\dump_open_tabs.py [url-substring ...]

Writes <repo>/debug_dumps/<n>_<host>.html (page + frames) and .json (what
Tier 1 sees: fields with labels/options, buttons). The folder is git-ignored:
the dumps hold whatever personal data is typed into the forms.
"""

from __future__ import annotations

import asyncio
import json
import re
import sys
from pathlib import Path
from urllib.parse import urlsplit

from playwright.async_api import async_playwright

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from app.services.auto_apply.tier1.page_inspect import (  # noqa: E402
    _INSPECT_CONTROLS_JS,
    _PAGE_STATE_JS,
)

OUT = Path(__file__).resolve().parents[2] / "debug_dumps"
DEFAULT_MATCH = ("successfactors", "sapsf", "myworkdayjobs", "workday", "career")


async def main(cdp_url: str, needles: tuple[str, ...]) -> None:
    OUT.mkdir(exist_ok=True)
    async with async_playwright() as p:
        browser = await p.chromium.connect_over_cdp(cdp_url)
        try:
            pages = [pg for ctx in browser.contexts for pg in ctx.pages]
            n = 0
            for page in pages:
                url = page.url
                if not any(s in url.lower() for s in needles):
                    continue
                n += 1
                host = re.sub(r"[^a-z0-9.]+", "_", urlsplit(url).hostname or "page")
                stem = OUT / f"{n}_{host}"
                html_parts = []
                report = {"url": url, "title": await page.title(), "frames": []}
                for i, frame in enumerate(page.frames):
                    entry = {"index": i, "url": frame.url, "name": frame.name}
                    try:
                        html_parts.append(f"<!-- FRAME {i} {frame.url} -->\n" + await frame.content())
                        entry["fields"] = await frame.evaluate(_INSPECT_CONTROLS_JS)
                        entry["state"] = await frame.evaluate(_PAGE_STATE_JS)
                    except Exception as exc:  # noqa: BLE001
                        entry["error"] = repr(exc)
                    report["frames"].append(entry)
                stem.with_suffix(".html").write_text("\n\n".join(html_parts), encoding="utf-8")
                stem.with_suffix(".json").write_text(json.dumps(report, indent=1), encoding="utf-8")
                print(f"saved {stem.name}: {url[:120]}")
            if not n:
                print("no matching tabs; open tabs:", [pg.url[:100] for pg in pages])
        finally:
            await browser.close()


if __name__ == "__main__":
    args = tuple(a.lower() for a in sys.argv[1:]) or DEFAULT_MATCH
    asyncio.run(main("http://127.0.0.1:9222", args))
