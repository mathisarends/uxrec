"""Starting and stopping the recorder process.

``uxrec start`` hands the recording to a detached process and returns, so the
moderator's terminal can be closed and nothing of the recorder stays on screen.
``uxrec stop`` asks that process to finish. Both find each other through a small
state directory next to the session folders.
"""

from __future__ import annotations

import asyncio
import logging
import os
import shutil
import signal
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

from uxrec.capture import CaptureError
from uxrec.chrome import find_chrome
from uxrec.config import Config
from uxrec.recorder import Recorder, new_session_meta, update_meta
from uxrec.session import SessionPaths, create_session, read_json, utc_now_iso, write_json

logger = logging.getLogger(__name__)

_STATE_DIR = ".uxrec"


def state_dir(sessions_dir: Path) -> Path:
    """Where recorder, CLI and console leave state for each other."""
    return sessions_dir / _STATE_DIR


def _active_file(sessions_dir: Path) -> Path:
    return state_dir(sessions_dir) / "active.json"


def _stop_file(sessions_dir: Path) -> Path:
    return state_dir(sessions_dir) / "stop"


def _live_file(sessions_dir: Path) -> Path:
    return state_dir(sessions_dir) / "live.json"


# --- The recording that is running ----------------------------------------------------


def read_active(sessions_dir: Path) -> dict[str, Any] | None:
    """The recording in progress, as its recorder process registered it."""
    try:
        return read_json(_active_file(sessions_dir))
    except (OSError, ValueError):
        return None


def _write_active(sessions_dir: Path, active: dict[str, Any]) -> None:
    state_dir(sessions_dir).mkdir(parents=True, exist_ok=True)
    write_json(_active_file(sessions_dir), active)


def _clear_active(sessions_dir: Path) -> None:
    _active_file(sessions_dir).unlink(missing_ok=True)
    _stop_file(sessions_dir).unlink(missing_ok=True)
    _live_file(sessions_dir).unlink(missing_ok=True)


def read_live(sessions_dir: Path) -> dict[str, Any] | None:
    """The recorder's last heartbeat: session time, captured frames, record counts."""
    try:
        return read_json(_live_file(sessions_dir))
    except (OSError, ValueError):
        return None


def _windows_process_name(pid: int) -> str | None:
    import ctypes
    from ctypes import wintypes

    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    kernel32.OpenProcess.argtypes = [wintypes.DWORD, wintypes.BOOL, wintypes.DWORD]
    kernel32.OpenProcess.restype = wintypes.HANDLE
    kernel32.GetExitCodeProcess.argtypes = [wintypes.HANDLE, ctypes.POINTER(wintypes.DWORD)]
    kernel32.QueryFullProcessImageNameW.argtypes = [
        wintypes.HANDLE,
        wintypes.DWORD,
        wintypes.LPWSTR,
        ctypes.POINTER(wintypes.DWORD),
    ]
    kernel32.CloseHandle.argtypes = [wintypes.HANDLE]

    query_limited_information, still_active = 0x1000, 259
    handle = kernel32.OpenProcess(query_limited_information, False, pid)
    if not handle:
        return None
    try:
        exit_code = wintypes.DWORD()
        if not kernel32.GetExitCodeProcess(handle, ctypes.byref(exit_code)):
            return None
        if exit_code.value != still_active:
            return None
        path = ctypes.create_unicode_buffer(32768)
        size = wintypes.DWORD(len(path))
        if not kernel32.QueryFullProcessImageNameW(handle, 0, path, ctypes.byref(size)):
            return None
        return os.path.basename(path.value)
    finally:
        kernel32.CloseHandle(handle)


def process_name(pid: int | None) -> str | None:
    """The executable name of a running process, or ``None`` if it is gone."""
    if not pid:
        return None
    if sys.platform == "win32":
        return _windows_process_name(pid)
    try:
        result = subprocess.run(
            ["ps", "-p", str(pid), "-o", "comm="], capture_output=True, text=True, timeout=10
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    return os.path.basename(result.stdout.strip()) or None


def is_recording(active: dict[str, Any] | None) -> bool:
    """Whether the registered recorder process is still alive."""
    if active is None:
        return False
    name = (process_name(active.get("pid")) or "").lower()
    # A recycled pid would belong to some other program.
    return name.startswith("python") or (name != "" and name == active.get("process", "").lower())


# --- Starting -------------------------------------------------------------------------


def prepare_session(sessions_dir: Path, config: Config) -> SessionPaths:
    """Create the folder and ``session.json`` of a recording about to start.

    Checks first what a detached recorder could only report in its log, so the
    moderator sees a missing Chrome or ffmpeg right away.
    """
    config.validate()
    find_chrome(config.chrome)
    if config.capture and shutil.which(config.ffmpeg) is None:
        raise CaptureError(
            f"ffmpeg not found ({config.ffmpeg}); install it or set [capture] ffmpeg"
        )
    paths = create_session(sessions_dir, config.pseudonym)
    write_json(paths.meta, new_session_meta(paths, config))
    return paths


def spawn_recorder(paths: SessionPaths, sessions_dir: Path) -> subprocess.Popen[bytes]:
    """Start the recorder as a process of its own, without a window."""
    command = [sys.executable, "-m", "uxrec", "--sessions-dir", str(sessions_dir)]
    command += ["_record", str(paths.root)]
    options: dict[str, Any] = {}
    if sys.platform == "win32":
        # Its own hidden console: closing the moderator's terminal does not reach it.
        options["creationflags"] = subprocess.CREATE_NEW_PROCESS_GROUP | subprocess.CREATE_NO_WINDOW
    else:
        options["start_new_session"] = True
    with paths.recorder_log.open("ab") as log:
        return subprocess.Popen(
            command,
            stdin=subprocess.DEVNULL,
            stdout=log,
            stderr=subprocess.STDOUT,
            close_fds=True,
            **options,
        )


def wait_for_recording(
    paths: SessionPaths, process: subprocess.Popen[bytes], timeout_s: float = 90.0
) -> dict[str, Any]:
    """Block until the recorder reports that it records; return ``session.json``."""
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        meta = read_json(paths.meta)
        if meta["status"] != "starting":
            return meta
        if process.poll() is not None:
            # The process is gone without having said why.
            return update_meta(
                paths,
                status="failed",
                end_reason="recorder_exited",
                error=f"the recorder exited with code {process.returncode}",
            )
        time.sleep(0.1)
    return read_json(paths.meta)


# --- The recorder process -------------------------------------------------------------


async def _watch_stop_file(sessions_dir: Path, session_id: str, stop: asyncio.Event) -> None:
    stop_file = _stop_file(sessions_dir)
    while True:
        try:
            if stop_file.read_text(encoding="utf-8").strip() == session_id:
                stop.set()
                return
        except OSError:
            pass
        await asyncio.sleep(0.2)


async def _heartbeat(sessions_dir: Path, recorder: Recorder, session_id: str) -> None:
    """Live values for the console, which runs in another process."""
    live_file = _live_file(sessions_dir)
    while True:
        live = {
            "session": session_id,
            "t": recorder.clock.now() if recorder.clock else None,
            "frames": recorder.capture.frames if recorder.capture else None,
            "at": time.time(),
            "preview": recorder.capture.preview if recorder.capture else None,
            "audio_levels": list(recorder.capture.audio_levels) if recorder.capture else [],
            "audio_at": recorder.capture.audio_at if recorder.capture else None,
            "counts": recorder.browser.counts if recorder.browser else {},
        }
        try:
            write_json(live_file, live)
        except OSError:
            # A reader holding the file open on Windows; the next beat follows.
            pass
        await asyncio.sleep(1.0)


async def record(paths: SessionPaths, sessions_dir: Path) -> str:
    """Run one recording in this process until it is stopped. Returns the end reason."""
    config = Config.from_dict(read_json(paths.meta)["config"])
    recorder = Recorder(paths, config)
    stop = asyncio.Event()
    active = {
        "session": paths.id,
        "dir": str(paths.root),
        "pid": os.getpid(),
        "process": os.path.basename(sys.executable),
        "started_at": utc_now_iso(),
    }
    _stop_file(sessions_dir).unlink(missing_ok=True)
    _write_active(sessions_dir, active)

    reason = "stopped"
    watcher: asyncio.Task[None] | None = None
    heartbeat: asyncio.Task[None] | None = None
    try:
        await recorder.start()
        # Enough to clean up after this process if it dies without doing so itself.
        active["chrome_pid"] = recorder.chrome.pid if recorder.chrome else None
        active["chrome_profile"] = str(recorder.chrome.profile_dir) if recorder.chrome else None
        active["capture_pid"] = recorder.capture.pid if recorder.capture else None
        _write_active(sessions_dir, active)

        watcher = asyncio.create_task(_watch_stop_file(sessions_dir, paths.id, stop))
        heartbeat = asyncio.create_task(_heartbeat(sessions_dir, recorder, paths.id))
        reason = await recorder.run(stop)
    except asyncio.CancelledError:
        reason = "interrupted"
    finally:
        for task in (watcher, heartbeat):
            if task is not None:
                task.cancel()
        await asyncio.shield(recorder.stop(reason))
        _clear_active(sessions_dir)
    return reason


# --- Stopping -------------------------------------------------------------------------


def request_stop(sessions_dir: Path, active: dict[str, Any], timeout_s: float = 90.0) -> bool:
    """Ask the recorder to finish and wait until it has. ``False`` on timeout."""
    _stop_file(sessions_dir).write_text(active["session"], encoding="utf-8")
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if read_active(sessions_dir) is None:
            return True
        if not is_recording(active):
            return False
        time.sleep(0.2)
    return False


def _end_process(pid: int | None, expected: str) -> None:
    name = process_name(pid)
    # The pid may belong to an unrelated process by now; only end what we started.
    if pid and name and expected in name.lower():
        try:
            os.kill(pid, signal.SIGTERM)
        except OSError as error:
            logger.warning("could not end %s (%s): %s", name, pid, error)


def recover(sessions_dir: Path, active: dict[str, Any]) -> SessionPaths:
    """Clean up after a recorder process that died.

    Its capture would otherwise keep recording the screen. The Matroska file is
    readable up to the last second, and every event line already written stays.
    """
    _end_process(active.get("capture_pid"), "ffmpeg")
    _end_process(active.get("chrome_pid"), "chrome")
    if profile := active.get("chrome_profile"):
        time.sleep(0.5)
        shutil.rmtree(profile, ignore_errors=True)

    paths = SessionPaths(Path(active["dir"]))
    if paths.meta.is_file() and read_json(paths.meta).get("status") in ("starting", "recording"):
        update_meta(paths, status="crashed", end_reason="recorder_crashed", ended_at=utc_now_iso())
    _clear_active(sessions_dir)
    return paths
