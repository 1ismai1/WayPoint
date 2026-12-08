"""Per-step capture of the human's edits while a filled form waits (training data)."""

from __future__ import annotations

import asyncio
import functools
import http.server
import socket
import threading
from pathlib import Path

import pytest
from playwright.async_api import async_playwright

from app.services import training_data as td
from app.services.auto_apply.browser_manager import BrowserManager
from app.services.auto_apply.edit_watcher import EditWatcher, StepTracker, is_new_step


def _f(label, answer, kind="text"):
    return {"label": label, "field_type": kind, "answer": answer}


def _snap(*fields):
    return {f["label"].lower(): f for f in fields}


def test_step_change_by_url_or_new_fields():
    a = _snap(_f("First Name", "Alex"), _f("Email", "a@example.com"))
    b = _snap(_f("School", "Example U"), _f("Degree", "BEng"))
    assert not is_new_step("", {}, "u1", a)
    assert is_new_step("http://x/apply/1", a, "http://x/apply/2", a)
    assert is_new_step("http://x/apply", a, "http://x/apply", b)  # Workday: same URL, new fields
    assert not is_new_step("http://x/apply#a", a, "http://x/apply#b", a)


def test_tracker_saves_settled_edits_and_whole_steps():
    t = StepTracker()
    step1 = _snap(_f("First Name", "Alex"), _f("Field of Study", "Applied Electronics"))
    assert t.observe("u", step1) == ([], [])
    typing = _snap(_f("First Name", "Alex"), _f("Field of Study", "Comp"))
    assert t.observe("u", typing) == ([], [])  # still changing: not saved yet
    done = _snap(_f("First Name", "Alex"), _f("Field of Study", "Computer Engineering"))
    assert t.observe("u", done) == ([], [])
    edits, finished = t.observe("u", done)  # stayed put for one more look
    assert [e["answer"] for e in edits] == ["Computer Engineering"] and finished == []
    step2 = _snap(_f("School", "Example U"))
    edits, finished = t.observe("u2", step2)
    assert edits == [] and {f["answer"] for f in finished} == {"Alex", "Computer Engineering"}
    assert [f["answer"] for f in t.flush()] == ["Example U"]


class _Quiet(http.server.SimpleHTTPRequestHandler):
    def log_message(self, *_a):
        pass


def _port() -> int:
    with socket.socket() as s:
        s.bind(("127.0.0.1", 0))
        return s.getsockname()[1]


@pytest.mark.asyncio
async def test_watcher_logs_edits_on_each_step(tmp_path: Path, monkeypatch: pytest.MonkeyPatch):
    monkeypatch.setattr("app.services.auto_apply.edit_watcher.POLL_SECONDS", 0.2)
    site = tmp_path / "site"
    site.mkdir()
    (site / "step1.html").write_text(
        '<form><label for="s">Field of Study</label><input id="s" name="s" value="Applied Electronics">'
        '<label for="n">First Name</label><input id="n" name="n" value="Alex"></form>'
    )
    (site / "step2.html").write_text(
        '<form><label for="p">Pronouns</label><input id="p" name="p" value="">'
        '<label for="c">City</label><input id="c" name="c" value=""></form>'
    )
    server = http.server.ThreadingHTTPServer(
        ("127.0.0.1", 0), functools.partial(_Quiet, directory=str(site))
    )
    threading.Thread(target=server.serve_forever, daemon=True).start()
    base = f"http://127.0.0.1:{server.server_address[1]}"

    td.set_current_job(5, "generic", "127.0.0.1")
    td.log_field({"label": "Field of Study", "field_type": "text"}, "Applied Electronics", tier=2, source="llm")
    td.log_field({"label": "First Name", "field_type": "text"}, "Alex", tier=1, source="profile")

    manager = BrowserManager(cdp_port=_port(), user_data_dir=tmp_path / "profile", headless=True)
    try:
        async with manager.acquire_session() as cdp_url:
            async with async_playwright() as p:
                browser = await p.chromium.connect_over_cdp(cdp_url)
                page = await browser.contexts[0].new_page()
                await page.goto(f"{base}/step1.html")
                watcher = EditWatcher(5, cdp_url, f"{base}/step1.html", page.url, None)
                watcher.start()
                await asyncio.sleep(0.6)
                await page.fill("#s", "Computer Engineering")  # the human fixes a field
                await asyncio.sleep(0.8)
                await page.goto(f"{base}/step2.html")  # and moves on themselves
                await page.fill("#p", "they/them")
                await asyncio.sleep(0.8)
                await watcher.stop()
                await browser.close()
    finally:
        await manager.close()
        server.shutdown()

    finals = [r for r in td.read_jsonl("fields.jsonl") if r["kind"] == "final"]
    assert any(r["label"] == "Field of Study" and r["status"] == "corrected" and r["how"] == "edit" for r in finals)
    assert any(r["label"] == "First Name" and r["status"] == "confirmed" and r["how"] == "step" for r in finals)
    assert any(r["label"] == "Pronouns" and r["answer"] == "they/them" for r in finals)
    ex = {e["label"]: e for e in td.field_examples()}
    assert ex["Field of Study"]["answer"] == "Computer Engineering"
    assert ex["Field of Study"]["weight"] == td.USER_WEIGHT
