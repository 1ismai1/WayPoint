"""Open (and close again) SuccessFactors form widgets in WayPoint's Chrome and
save what they render, for building the SuccessFactors adapter.

Changes no answers: dropdowns are opened and closed with Escape, the resume
dialog is opened and cancelled, a Work Experience row is added and removed.
Output: <repo>/debug_dumps/sf_probe.json (git-ignored).
"""

from __future__ import annotations

import asyncio
import json
from pathlib import Path

from playwright.async_api import async_playwright

OUT = Path(__file__).resolve().parents[2] / "debug_dumps"

VISIBLE_POPUPS_JS = """
() => {
  const vis = (el) => { const s = getComputedStyle(el); const r = el.getBoundingClientRect();
    return s.display !== 'none' && s.visibility !== 'hidden' && r.width > 0 && r.height > 0; };
  const out = [];
  const sel = '[role="listbox"], [role="option"], [role="dialog"], [role="menu"], .sfDialogBox, .fd-popover__body, .fd-list, ul[id$="_listSelect"], div[id$="_listSelect"], input[type="file"]';
  const seen = new Set();
  for (const el of document.querySelectorAll(sel)) {
    if (el.type !== 'file' && !vis(el)) continue;
    let top = el;
    while (top.parentElement && top.parentElement.matches && top.parentElement.matches(sel)) top = top.parentElement;
    if (seen.has(top)) continue;
    seen.add(top);
    out.push({ tag: top.tagName, id: top.id, role: top.getAttribute('role'), cls: String(top.className).slice(0, 120),
      html: top.outerHTML.replace(/\\s+/g, ' ').slice(0, 5000) });
  }
  return out;
}
"""


async def probe(page) -> dict:
    report: dict = {"url": page.url, "picklists": [], "comboboxes": [], "resume": None, "work_row": None}

    pick = page.locator("input.rcmpaginatedselectinput")
    for i in range(min(await pick.count(), 4)):
        loc = pick.nth(i)
        entry = {"label": await loc.get_attribute("aria-label"), "controls": await loc.get_attribute("aria-controls")}
        try:
            await loc.click(timeout=3000)
            await page.wait_for_timeout(1200)
            entry["popups"] = await page.evaluate(VISIBLE_POPUPS_JS)
            ctl = entry["controls"]
            if ctl:
                entry["controlled"] = await page.evaluate(
                    "(id) => { const el = document.getElementById(id); return el ? el.outerHTML.replace(/\\s+/g, ' ').slice(0, 6000) : null; }",
                    ctl,
                )
            await loc.press("Escape")
            await page.wait_for_timeout(300)
            entry["value_after"] = await loc.input_value()
        except Exception as exc:  # noqa: BLE001
            entry["error"] = repr(exc)
        report["picklists"].append(entry)

    combo = page.locator('input[role="combobox"][aria-autocomplete="list"]')
    for i in range(min(await combo.count(), 2)):
        loc = combo.nth(i)
        entry = {"label": await loc.get_attribute("aria-label"), "owns": await loc.get_attribute("aria-owns"),
                 "value_before": await loc.input_value()}
        try:
            toggle = page.locator(f'[id="{await loc.get_attribute("id")}_toggle"]')
            if await toggle.count():
                await toggle.click(timeout=3000)
            else:
                await loc.click(timeout=3000)
            await page.wait_for_timeout(1500)
            entry["popups"] = await page.evaluate(VISIBLE_POPUPS_JS)
            owns = entry["owns"]
            if owns:
                entry["owned"] = await page.evaluate(
                    "(id) => { const el = document.getElementById(id); return el ? el.outerHTML.replace(/\\s+/g, ' ').slice(0, 6000) : null; }",
                    owns,
                )
            await loc.press("Escape")
            await page.wait_for_timeout(300)
            entry["value_after"] = await loc.input_value()
        except Exception as exc:  # noqa: BLE001
            entry["error"] = repr(exc)
        report["comboboxes"].append(entry)

    try:
        icon = page.locator(".addAttachments").first
        await icon.click(timeout=3000)
        await page.wait_for_timeout(1500)
        report["resume"] = {"popups": await page.evaluate(VISIBLE_POPUPS_JS)}
        await page.keyboard.press("Escape")
        await page.wait_for_timeout(500)
        cancel = page.locator('[role="dialog"] button:has-text("Cancel")')
        if await cancel.count():
            await cancel.first.click(timeout=2000)
    except Exception as exc:  # noqa: BLE001
        report["resume"] = {"error": repr(exc)}

    try:
        add = page.locator('.addRowButton').first
        before = await page.locator("input, select, textarea").count()
        await add.click(timeout=3000)
        await page.wait_for_timeout(1500)
        section = page.locator(".rcmFormSection").filter(has=page.locator(".addRowButton")).first
        report["work_row"] = {
            "inputs_before": before,
            "inputs_after": await page.locator("input, select, textarea").count(),
            "section_html": (await section.evaluate("(el) => el.outerHTML.replace(/\\s+/g, ' ')"))[:20000],
        }
        remove = section.locator('[title="Delete Row"]:visible')
        if await remove.count():
            await remove.first.click(timeout=2000)
            await page.wait_for_timeout(800)
            confirm = page.locator('[role="dialog"] button:has-text("Yes"), [role="dialog"] button:has-text("OK")')
            if await confirm.count():
                await confirm.first.click(timeout=2000)
        report["work_row"]["inputs_final"] = await page.locator("input, select, textarea").count()
    except Exception as exc:  # noqa: BLE001
        report["work_row"] = {"error": repr(exc)}
    return report


async def main() -> None:
    OUT.mkdir(exist_ok=True)
    async with async_playwright() as p:
        browser = await p.chromium.connect_over_cdp("http://127.0.0.1:9222")
        try:
            pages = [pg for ctx in browser.contexts for pg in ctx.pages]
            target = None
            for pg in pages:
                if ("sapsf" in pg.url or "successfactors" in pg.url) and await pg.locator(
                    "input.rcmpaginatedselectinput"
                ).count():
                    target = pg
                    break
            if target is None:
                print("no SuccessFactors application form open:", [pg.url[:90] for pg in pages])
                return
            report = await probe(target)
            (OUT / "sf_probe.json").write_text(json.dumps(report, indent=1), encoding="utf-8")
            print("saved sf_probe.json for", target.url[:100])
            for k in ("picklists", "comboboxes"):
                for e in report[k]:
                    print(k, e.get("label"), "popups:", len(e.get("popups") or []), "error:", e.get("error"))
            print("resume:", (report["resume"] or {}).keys(), "work_row:", {k: v for k, v in (report["work_row"] or {}).items() if k != "section_html"})
        finally:
            await browser.close()


if __name__ == "__main__":
    asyncio.run(main())
