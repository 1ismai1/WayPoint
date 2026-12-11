"""Watch the open form while you fix it, so every step's edits reach the training log.

Mark submitted only sees the page that is open at that moment: on multi-step
forms (Workday) edits on earlier steps were lost, and so was everything once the
site showed its "Thanks for applying" page. While a filled job waits for you
(AWAITING_SUBMIT), this reads the form every few seconds:

- a field that changed and then stayed the same for one more look is saved
  right away (how="edit"), so closing the tab loses nothing;
- when the step changes (new URL or mostly new fields), the whole previous step
  is saved as you left it (how="step"): what you didn't touch counts as confirmed.

It only reads. It never clicks or types.
"""

from __future__ import annotations

import asyncio
import logging
import os
from typing import Any

from playwright.async_api import Error as PlaywrightError
from playwright.async_api import async_playwright

from app.services import training_data
from app.services.auto_apply.page_picker import pick_work_page
from app.services.auto_apply.tier1.interventions import answered_field
from app.services.auto_apply.tier1.page_inspect import _INSPECT_CONTROLS_JS
from app.services.auto_apply.frames import readable_frames

logger = logging.getLogger(__name__)

POLL_SECONDS = 2.5
MAX_WATCH_SECONDS = 3 * 60 * 60  # a forgotten tab stops being watched after 3 h


def enabled() -> bool:
    return os.environ.get("WAYPOINT_EDIT_WATCH", "1").strip().lower() not in {"0", "false", "no", "off"}


Snapshot = dict[str, dict[str, Any]]  # label key -> {label, field_type, answer}


def _key(label: str) -> str:
    return " ".join((label or "").lower().split())


def is_new_step(old_url: str, old: Snapshot, new_url: str, new: Snapshot) -> bool:
    """Another page of the form: the URL moved, or most of the fields are new."""
    if not old:
        return False
    if old_url.split("#")[0] != new_url.split("#")[0]:
        return True
    if not new:
        return False
    shared = len(set(old) & set(new))
    return shared < 0.5 * min(len(old), len(new))


class StepTracker:
    """The pure part of the watcher: feed it snapshots, it says what to save."""

    def __init__(self) -> None:
        self.url = ""
        self.snap: Snapshot = {}
        self.pending: dict[str, str] = {}  # changed once, waiting to settle

    def observe(self, url: str, snap: Snapshot) -> tuple[list[dict[str, Any]], list[dict[str, Any]]]:
        """Returns (settled edits, whole finished step)."""
        finished: list[dict[str, Any]] = []
        edits: list[dict[str, Any]] = []
        if is_new_step(self.url, self.snap, url, snap):
            finished = list(self.snap.values())
            self.pending = {}
        elif self.snap:
            for k, f in snap.items():
                before = self.snap.get(k)
                if before is not None and before["answer"] == f["answer"]:
                    if self.pending.get(k) == f["answer"]:
                        edits.append(f)  # changed, then stayed put for one more look
                        self.pending.pop(k)
                    continue
                self.pending[k] = f["answer"]
        if not self.snap or finished or snap:
            self.url, self.snap = url, snap
        return edits, finished

    def flush(self) -> list[dict[str, Any]]:
        out, self.snap, self.pending = list(self.snap.values()), {}, {}
        return out


async def read_snapshot(page: Any) -> Snapshot:
    snap: Snapshot = {}
    for frame in readable_frames(page):
        try:
            fields = await asyncio.wait_for(frame.evaluate(_INSPECT_CONTROLS_JS), 5)
        except (PlaywrightError, asyncio.TimeoutError):
            continue
        for field in fields or []:
            seen = answered_field(field)
            if seen is not None:
                snap[_key(seen["label"])] = {k: seen[k] for k in ("label", "field_type", "answer")}
    return snap


class EditWatcher:
    """One background task per job that is waiting for you."""

    def __init__(
        self,
        job_id: int,
        cdp_url: str,
        job_url: str | None,
        last_url: str | None,
        last_target_id: str | None,
        ats: str = "",
        host: str = "",
    ) -> None:
        self.job_id = job_id
        self.cdp_url = cdp_url
        self.job_url = job_url
        self.last_url = last_url
        self.last_target_id = last_target_id
        self.ats, self.host = ats, host
        self.tracker = StepTracker()
        self.task: asyncio.Task | None = None
        self._stop = asyncio.Event()

    def start(self) -> None:
        self.task = asyncio.ensure_future(self._run())

    async def stop(self) -> None:
        """Save the step that is open now, then stop (Resume / Mark submitted)."""
        self._stop.set()
        if self.task is not None:
            try:
                await asyncio.wait_for(asyncio.shield(self.task), timeout=POLL_SECONDS * 4)
            except (asyncio.TimeoutError, asyncio.CancelledError):
                self.task.cancel()
            except Exception:  # noqa: BLE001
                pass
        self._save(self.tracker.flush(), "step")

    def _save(self, rows: list[dict[str, Any]], how: str) -> None:
        if rows:
            training_data.log_final_answers(self.job_id, rows, how=how)

    async def _run(self) -> None:
        training_data.set_current_job(self.job_id, self.ats, self.host)
        loop = asyncio.get_running_loop()
        deadline = loop.time() + MAX_WATCH_SECONDS
        try:
            async with async_playwright() as p:
                try:
                    browser = await p.chromium.connect_over_cdp(self.cdp_url)
                except (PlaywrightError, OSError, TimeoutError):
                    return
                try:
                    while not self._stop.is_set() and loop.time() < deadline:
                        pages = [pg for ctx in browser.contexts for pg in ctx.pages]
                        page = await pick_work_page(
                            pages, job_url=self.job_url, last_url=self.last_url,
                            last_target_id=self.last_target_id,
                        )
                        if page is None:
                            break  # tab closed: keep what was saved
                        self.last_url = page.url
                        snap = await read_snapshot(page)
                        edits, finished = self.tracker.observe(page.url, snap)
                        self._save(finished, "step")
                        self._save(edits, "edit")
                        try:
                            await asyncio.wait_for(self._stop.wait(), timeout=POLL_SECONDS)
                        except asyncio.TimeoutError:
                            pass
                finally:
                    try:
                        await browser.close()  # disconnect only
                    except (PlaywrightError, OSError):
                        pass
        except (PlaywrightError, OSError, TimeoutError) as exc:
            logger.debug("Edit watcher for job %s ended: %r", self.job_id, exc)
        except Exception as exc:  # noqa: BLE001 - never surfaces to the user
            logger.warning("Edit watcher for job %s failed: %r", self.job_id, exc)
