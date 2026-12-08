from __future__ import annotations

import asyncio
import subprocess
import sys
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from pathlib import Path

import os
import shutil

import httpx
from playwright.async_api import async_playwright

from app.config import REPO_ROOT


def find_chrome(explicit: str = "") -> str | None:
    """Path to an installed Google Chrome, or None."""
    candidates = [explicit] if explicit else []
    if sys.platform == "win32":
        for env in ("PROGRAMFILES", "PROGRAMFILES(X86)", "LOCALAPPDATA"):
            base = os.environ.get(env)
            if base:
                candidates.append(str(Path(base) / "Google" / "Chrome" / "Application" / "chrome.exe"))
    elif sys.platform == "darwin":
        candidates.append("/Applications/Google Chrome.app/Contents/MacOS/Google Chrome")
    else:
        candidates += [shutil.which("google-chrome") or "", shutil.which("google-chrome-stable") or ""]
    for path in candidates:
        if path and Path(path).is_file():
            return path
    return None


class BrowserManager:
    """Manages a single persistent Chromium instance on a local CDP port."""

    def __init__(
        self,
        cdp_port: int = 9222,
        user_data_dir: Path | None = None,
        headless: bool = False,
        prefer_chrome: bool = False,
        chrome_path: str = "",
    ) -> None:
        self.cdp_port = cdp_port
        # Real Google Chrome (own WayPoint profile) when asked for and installed.
        self.chrome_exe = find_chrome(chrome_path) if prefer_chrome else None
        default_dir = REPO_ROOT / ("chrome_profile" if self.chrome_exe else "browser_profile")
        self.user_data_dir = Path(user_data_dir) if user_data_dir is not None else default_dir
        self.headless = headless
        self.cdp_url = f"http://127.0.0.1:{self.cdp_port}"
        self._lock = asyncio.Lock()
        self._process: subprocess.Popen[bytes] | None = None
        self._executable_path: str | None = None

    async def _is_cdp_alive(self) -> bool:
        """Return True if the managed Chromium CDP HTTP endpoint responds."""
        try:
            async with httpx.AsyncClient(timeout=1.5, trust_env=False) as client:
                resp = await client.get(f"{self.cdp_url}/json/version")
                if resp.status_code != 200:
                    return False
                data = resp.json()
                return isinstance(data, dict) and bool(data.get("webSocketDebuggerUrl"))
        except (httpx.HTTPError, ValueError, OSError):
            return False

    async def _resolve_executable_path(self) -> str:
        """Your Google Chrome when found, else Playwright's installed Chromium."""
        if self._executable_path and Path(self._executable_path).is_file():
            return self._executable_path
        if self.chrome_exe:
            self._executable_path = self.chrome_exe
            return self.chrome_exe
        async with async_playwright() as p:
            exe = p.chromium.executable_path
        if not exe or not Path(exe).is_file():
            raise RuntimeError(f"Playwright Chromium executable not found at: {exe}")
        self._executable_path = exe
        return exe

    async def _terminate_process(self) -> None:
        """Terminate any tracked Chromium subprocess cleanly without leaving orphans."""
        proc = self._process
        self._process = None
        if proc is None:
            return
        if proc.poll() is not None:
            return

        pid = proc.pid
        if sys.platform == "win32":
            await asyncio.to_thread(
                subprocess.run,
                ["taskkill", "/PID", str(pid), "/T", "/F"],
                stdout=subprocess.DEVNULL,
                stderr=subprocess.DEVNULL,
                check=False,
            )
            try:
                await asyncio.to_thread(proc.wait, 3)
            except (subprocess.TimeoutExpired, OSError):
                pass
            return

        try:
            proc.terminate()
            await asyncio.to_thread(proc.wait, 3)
            return
        except subprocess.TimeoutExpired:
            pass
        except OSError:
            return

        try:
            proc.kill()
        except OSError:
            pass
        try:
            await asyncio.to_thread(proc.wait, 3)
        except (subprocess.TimeoutExpired, OSError):
            pass

    async def _ensure_browser(self) -> None:
        """Ensure Chromium is running and reachable on self.cdp_url."""
        if await self._is_cdp_alive():
            return

        # Clean up any stale or crashed process handle before relaunching
        await self._terminate_process()

        exe = await self._resolve_executable_path()
        self.user_data_dir.mkdir(parents=True, exist_ok=True)

        cmd = [
            exe,
            f"--remote-debugging-port={self.cdp_port}",
            f"--user-data-dir={str(self.user_data_dir.resolve())}",
            "--no-first-run",
            "--no-default-browser-check",
        ]
        if self.headless:
            cmd.append("--headless=new")

        self._process = subprocess.Popen(
            cmd,
            stdout=subprocess.DEVNULL,
            stderr=subprocess.DEVNULL,
        )

        deadline = time.monotonic() + 15.0
        while time.monotonic() < deadline:
            if self._process.poll() is not None:
                code = self._process.returncode
                self._process = None
                raise RuntimeError(
                    f"Managed Chromium exited prematurely with code {code}."
                )
            if await self._is_cdp_alive():
                return
            await asyncio.sleep(0.1)

        await self._terminate_process()
        raise RuntimeError(
            f"Timed out waiting for Chromium CDP on {self.cdp_url}/json/version."
        )

    @asynccontextmanager
    async def acquire_session(self) -> AsyncIterator[str]:
        """Acquire exclusive tab lock, ensure CDP Chromium is alive, and yield cdp_url."""
        await self._lock.acquire()
        try:
            await self._ensure_browser()
            yield self.cdp_url
        finally:
            self._lock.release()

    async def close(self) -> None:
        """Terminate the managed Chromium subprocess on shutdown or test teardown."""
        await self._terminate_process()
