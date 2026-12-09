"""Launching the Chrome the participant works in.

Chrome gets a remote-debugging port and a fresh profile per session. It is not
started with ``--enable-automation``, so no infobar or other recorder UI shows.
"""

from __future__ import annotations

import asyncio
import os
import shutil
import sys
import tempfile
from dataclasses import dataclass
from pathlib import Path

from uxrec.config import WindowMode


class ChromeError(Exception):
    """Chrome could not be found or did not start."""


def _candidates() -> list[str]:
    if sys.platform == "win32":
        roots = [
            os.environ.get("PROGRAMFILES", r"C:\Program Files"),
            os.environ.get("PROGRAMFILES(X86)", r"C:\Program Files (x86)"),
            os.environ.get("LOCALAPPDATA", ""),
        ]
        return [str(Path(root) / "Google/Chrome/Application/chrome.exe") for root in roots if root]
    if sys.platform == "darwin":
        return ["/Applications/Google Chrome.app/Contents/MacOS/Google Chrome"]
    names = ["google-chrome", "google-chrome-stable", "chromium", "chromium-browser"]
    return [found for name in names if (found := shutil.which(name))]


def find_chrome(explicit: str | None = None) -> str:
    """The Chrome executable: the configured one, else the standard install."""
    if explicit:
        resolved = shutil.which(explicit) or explicit
        if not Path(resolved).is_file():
            raise ChromeError(f"Chrome executable not found: {explicit}")
        return resolved
    for candidate in _candidates():
        if Path(candidate).is_file():
            return candidate
    raise ChromeError("Chrome not found; set its path with --chrome or [chrome] path")


def chrome_arguments(
    profile_dir: Path,
    *,
    window: WindowMode = "maximized",
    headless: bool = False,
    url: str = "about:blank",
) -> list[str]:
    arguments = [
        # Port 0 lets Chrome pick a free port; it reports it in DevToolsActivePort.
        "--remote-debugging-port=0",
        f"--user-data-dir={profile_dir}",
        # A fresh profile would otherwise greet the participant with setup dialogs.
        "--no-first-run",
        "--no-default-browser-check",
        "--disable-search-engine-choice-screen",
        "--hide-crash-restore-bubble",
    ]
    if sys.platform == "darwin":
        arguments.append("--use-mock-keychain")
    elif sys.platform.startswith("linux"):
        arguments.append("--password-store=basic")

    if headless:
        arguments += ["--headless=new", "--window-size=1280,800"]
    elif window == "kiosk":
        arguments.append("--kiosk")
    elif window == "fullscreen":
        arguments.append("--start-fullscreen")
    else:
        arguments.append("--start-maximized")

    arguments.append(url)
    return arguments


async def _read_debugger_url(profile_dir: Path, process: asyncio.subprocess.Process) -> str:
    port_file = profile_dir / "DevToolsActivePort"
    while True:
        if process.returncode is not None:
            raise ChromeError(f"Chrome exited during start-up (exit code {process.returncode})")
        try:
            lines = port_file.read_text(encoding="utf-8").splitlines()
        except OSError:
            lines = []
        if len(lines) >= 2 and lines[0].isdigit():
            return f"ws://127.0.0.1:{lines[0]}{lines[1]}"
        await asyncio.sleep(0.05)


@dataclass(slots=True)
class Chrome:
    """A running Chrome with its throw-away profile."""

    process: asyncio.subprocess.Process
    ws_url: str
    profile_dir: Path

    @property
    def pid(self) -> int:
        return self.process.pid

    async def wait(self) -> int:
        return await self.process.wait()

    async def close(self, grace_s: float = 5.0) -> None:
        """Wait for Chrome to exit, end it if it does not, and remove the profile.

        Ask Chrome to quit (``Browser.close``) before calling this. The profile
        holds whatever the participant signed in to, so it never outlives the session.
        """
        if self.process.returncode is None:
            try:
                await asyncio.wait_for(self.process.wait(), grace_s)
            except TimeoutError:
                self.process.kill()
                await self.process.wait()
        await remove_profile(self.profile_dir)


async def remove_profile(profile_dir: Path) -> None:
    # Chrome's child processes release their file locks a moment after it exits.
    for _ in range(20):
        shutil.rmtree(profile_dir, ignore_errors=True)
        if not profile_dir.exists():
            return
        await asyncio.sleep(0.25)


async def launch_chrome(
    *,
    executable: str | None = None,
    window: WindowMode = "maximized",
    headless: bool = False,
    timeout_s: float = 30.0,
) -> Chrome:
    path = find_chrome(executable)
    profile_dir = Path(tempfile.mkdtemp(prefix="uxrec-chrome-"))
    process = await asyncio.create_subprocess_exec(
        path,
        *chrome_arguments(profile_dir, window=window, headless=headless),
        stdin=asyncio.subprocess.DEVNULL,
        stdout=asyncio.subprocess.DEVNULL,
        stderr=asyncio.subprocess.DEVNULL,
    )
    try:
        ws_url = await asyncio.wait_for(_read_debugger_url(profile_dir, process), timeout_s)
    except BaseException as error:
        if process.returncode is None:
            process.kill()
            await process.wait()
        await remove_profile(profile_dir)
        if isinstance(error, TimeoutError):
            raise ChromeError("Chrome did not open its debugging port in time") from error
        raise
    return Chrome(process=process, ws_url=ws_url, profile_dir=profile_dir)
