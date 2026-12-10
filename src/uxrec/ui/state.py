"""What the console shows, read from the session folders and the recorder's state.

The console keeps no state of its own that matters: everything here is derived
from ``sessions/`` and ``sessions/.uxrec/``, so CLI and console stay
interchangeable and a restarted console loses nothing.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import time
from collections import deque
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from uxrec import control
from uxrec.capture import CaptureError, list_devices, primary_display
from uxrec.check import last_result
from uxrec.chrome import ChromeError, find_chrome
from uxrec.config import Config
from uxrec.session import SessionPaths, is_expired, list_sessions, read_json
from uxrec.ui.i18n import Message

_NO_WINDOW = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0

GB = 1024**3

# --- Prepare --------------------------------------------------------------------------

_NUMBERED = re.compile(r"(?P<prefix>[A-Za-z]*?)(?P<number>\d+)")


def next_pseudonym(sessions_dir: Path, study: str | None) -> str:
    """The next free number in the study: P08 after P07."""
    prefix, width, highest = "P", 2, 0
    for paths in list_sessions(sessions_dir):
        try:
            meta = read_json(paths.meta)
        except (OSError, ValueError):
            continue
        if study is not None and meta.get("study") != study:
            continue
        match = _NUMBERED.fullmatch(str(meta.get("pseudonym", "")))
        if match and int(match["number"]) >= highest:
            highest = int(match["number"])
            prefix, width = match["prefix"], len(match["number"])
    return f"{prefix}{highest + 1:0{width}d}"


def prepare_view(config: Config, sessions_dir: Path) -> dict[str, Any]:
    return {
        "study": config.study,
        "scenario": config.scenario,
        "tasks": config.tasks,
        "start_url": config.start_url or "",
        "retention_days": config.retention_days,
        "pseudonym": next_pseudonym(sessions_dir, config.study),
        "consent_types": config.consent_data_types(),
        "display": config.display,
    }


# --- System checks --------------------------------------------------------------------


def _check(key: str, title: str, status: str, value: str, detail: str = "") -> dict[str, Any]:
    return {"key": key, "title": title, "status": status, "value": value, "detail": detail}


def _ffmpeg_version(ffmpeg: str) -> str | None:
    try:
        result = subprocess.run(
            [ffmpeg, "-hide_banner", "-version"],
            capture_output=True,
            text=True,
            timeout=10,
            creationflags=_NO_WINDOW,
        )
    except (OSError, subprocess.TimeoutExpired):
        return None
    match = re.search(r"ffmpeg version (?:n)?([\w.]+)", result.stdout)
    return match[1] if match else Message("system.found")


def _chrome_version() -> str | None:
    if sys.platform != "win32":
        return None
    import winreg

    try:
        with winreg.OpenKey(winreg.HKEY_CURRENT_USER, r"Software\Google\Chrome\BLBeacon") as key:
            return str(winreg.QueryValueEx(key, "version")[0])
    except OSError:
        return None


def _microphone_check(config: Config) -> dict[str, Any]:
    if not config.capture or not config.audio:
        return _check(
            "mic",
            Message("system.mic"),
            "off",
            Message("system.audioOff"),
            Message("system.notRecorded"),
        )
    try:
        names = [d.name for d in list_devices(config.ffmpeg) if d.kind == "audio"]
    except CaptureError as error:
        return _check("mic", Message("system.mic"), "error", Message("system.unknown"), str(error))
    if sys.platform != "win32":
        return _check("mic", Message("system.mic"), "ok", config.mic or Message("system.default"))
    if config.mic:
        if config.mic in names:
            return _check(
                "mic", Message("system.mic"), "ok", config.mic, Message("system.configured")
            )
        return _check(
            "mic", Message("system.mic"), "error", config.mic, Message("system.disconnected")
        )
    if names:
        return _check("mic", Message("system.mic"), "ok", names[0], Message("system.firstMic"))
    return _check(
        "mic", Message("system.mic"), "error", Message("system.noMic"), Message("system.connectMic")
    )


def _capture_check(config: Config) -> dict[str, Any]:
    if not config.capture:
        return _check("capture", Message("system.capture"), "off", Message("system.captureOff"))
    version = _ffmpeg_version(config.ffmpeg)
    if version is None:
        return _check(
            "capture", Message("system.capture"), "error", Message("system.noFfmpeg"), config.ffmpeg
        )
    region = primary_display()
    detail = (
        f"{region.width}×{region.height} · {config.fps} fps"
        if region
        else Message("system.primaryRate", fps=config.fps)
    )
    return _check("capture", Message("system.capture"), "ok", f"ffmpeg {version}", detail)


def _chrome_check(config: Config) -> dict[str, Any]:
    try:
        path = find_chrome(config.chrome)
    except ChromeError as error:
        return _check("chrome", "Chrome", "error", Message("system.notFound"), str(error))
    return _check(
        "chrome", "Chrome", "ok", _chrome_version() or Message("system.found"), Path(path).name
    )


def _transcription_check() -> dict[str, Any]:
    for provider in ("openai", "elevenlabs"):
        if os.environ.get(f"{provider.upper()}_API_KEY"):
            return _check(
                "transcription",
                Message("system.transcription"),
                "ok",
                provider,
                Message("system.apiReady"),
            )
    return _check(
        "transcription",
        Message("system.transcription"),
        "warn",
        Message("system.noKey"),
        Message("system.setKey"),
    )


def recording_rate(sessions_dir: Path, limit: int = 5) -> float | None:
    """Bytes per second of the latest recordings on this machine."""
    rates = []
    for paths in reversed(list_sessions(sessions_dir)):
        try:
            duration_ms = read_json(paths.meta).get("duration_ms")
            size = paths.recording.stat().st_size
        except (OSError, ValueError):
            continue
        if duration_ms and duration_ms > 60_000 and size > 0:
            rates.append(size / (duration_ms / 1000))
        if len(rates) == limit:
            break
    return sum(rates) / len(rates) if rates else None


def disk_free(sessions_dir: Path) -> int:
    folder = sessions_dir
    while not folder.exists() and folder != folder.parent:
        folder = folder.parent
    return shutil.disk_usage(folder).free


def _disk_check(sessions_dir: Path) -> dict[str, Any]:
    free = disk_free(sessions_dir)
    status = "error" if free < 2 * GB else "warn" if free < 20 * GB else "ok"
    rate = recording_rate(sessions_dir)
    detail = (
        Message("system.remaining", hours=round(free / rate / 3600)) if rate else str(sessions_dir)
    )
    return _check(
        "disk", Message("system.disk"), status, Message("system.free", gb=round(free / GB)), detail
    )


def _sync_check(sessions_dir: Path) -> dict[str, Any]:
    result = last_result(sessions_dir)
    if result is None:
        return _check(
            "sync",
            Message("system.sync"),
            "warn",
            Message("system.neverRun"),
            Message("system.runCheck"),
        )
    if not result.get("ok"):
        detail = result.get("failure") or Message("system.syncOff", ms=f"{result['error_ms']:+d}")
        value = Message("state.failed") if result.get("failure") else f"{result['error_ms']:+d} ms"
        return {
            **_check("sync", Message("system.sync"), "error", value, detail),
            "at": result["at"],
        }
    detail = Message(
        "system.syncMeasured", ms=f"{result['offset_ms']:+d}", fps=result["measured_fps"]
    )
    return {
        **_check("sync", Message("system.sync"), "ok", f"{result['error_ms']:+d} ms", detail),
        "at": result["at"],
    }


def system_checks(config: Config, sessions_dir: Path) -> list[dict[str, Any]]:
    return [
        _microphone_check(config),
        _capture_check(config),
        _transcription_check(),
        _chrome_check(config),
        _disk_check(sessions_dir),
        _sync_check(sessions_dir),
    ]


# --- Sessions -------------------------------------------------------------------------


def session_status(paths: SessionPaths, meta: dict[str, Any]) -> str:
    status = meta.get("status", "unknown")
    if status == "finished" and paths.steps.is_file():
        return "processed"
    if status == "finished" and meta.get("end_reason") not in ("stopped", "chrome_exited"):
        return "partial"
    return status


def session_summary(paths: SessionPaths) -> dict[str, Any] | None:
    try:
        meta = read_json(paths.meta)
    except (OSError, ValueError):
        return None
    retention = meta.get("retention") or {}
    return {
        "id": paths.id,
        "pseudonym": meta.get("pseudonym"),
        "study": meta.get("study"),
        "scenario": meta.get("scenario"),
        "started_at": meta.get("started_at"),
        "duration_ms": meta.get("duration_ms"),
        "status": session_status(paths, meta),
        "end_reason": meta.get("end_reason"),
        "error": meta.get("error"),
        "counts": meta.get("counts") or {},
        "sync_offset_ms": (meta.get("sync") or {}).get("offset_ms"),
        "delete_after": retention.get("delete_after"),
        "expired": is_expired(meta),
        "transcript": paths.transcript.is_file(),
        "dir": str(paths.root),
    }


def sessions_view(sessions_dir: Path) -> list[dict[str, Any]]:
    summaries = (session_summary(paths) for paths in reversed(list_sessions(sessions_dir)))
    return [summary for summary in summaries if summary is not None]


# --- A recording in progress ----------------------------------------------------------


class _Tail:
    """Reads a JSONL file that is still being written, from where it left off."""

    def __init__(self, path: Path, keep: int = 5000) -> None:
        self.path = path
        self.records: deque[dict[str, Any]] = deque(maxlen=keep)
        self._offset = 0
        self._rest = b""

    def read(self) -> None:
        try:
            with self.path.open("rb") as file:
                file.seek(self._offset)
                data = file.read()
        except OSError:
            return
        self._offset += len(data)
        lines = (self._rest + data).split(b"\n")
        self._rest = lines.pop()
        for line in lines:
            try:
                self.records.append(json.loads(line))
            except ValueError:
                continue


def _log_tail(path: Path, lines: int = 8, window: int = 4096) -> list[str]:
    try:
        with path.open("rb") as file:
            start = max(0, file.seek(0, os.SEEK_END) - window)
            file.seek(start)
            text = file.read().decode("utf-8", "replace")
    except OSError:
        return []
    found = text.splitlines()
    if start > 0:
        found = found[1:]  # it starts in the middle of a line
    return [line for line in found if line.strip()][-lines:]


def describe_event(event: dict[str, Any]) -> str:
    """One line for the activity list. Typed values are never shown."""
    kind = event.get("type", "")
    target = event.get("target") or {}
    if kind == "navigation":
        url = urlsplit(event.get("url", ""))
        return f"{url.netloc}{url.path}"
    if kind in ("key",):
        return event.get("key", "")
    label = target.get("text") or target.get("label") or target.get("name") or target.get("tag")
    return (label or "").strip()[:80]


class LiveSession:
    """Values of the recording in progress that need memory between two polls."""

    _QUIET_TYPES = {"pointer", "sync_marker"}

    def __init__(self, paths: SessionPaths) -> None:
        self.paths = paths
        self._events = _Tail(paths.events)
        self._size_samples: deque[tuple[float, int]] = deque(maxlen=6)
        self._frame_samples: deque[tuple[float, int]] = deque(maxlen=6)
        self._last_growth = time.monotonic()
        self._last_frame = self._last_growth

    @staticmethod
    def _rate(samples: deque[tuple[float, int]]) -> float | None:
        if len(samples) < 2 or samples[-1][0] - samples[0][0] < 0.5:
            return None
        (t0, v0), (t1, v1) = samples[0], samples[-1]
        return (v1 - v0) / (t1 - t0)

    def snapshot(
        self, sessions_dir: Path, meta: dict[str, Any], active: dict[str, Any] | None
    ) -> dict[str, Any]:
        now = time.monotonic()
        wall_ms = (meta.get("clock") or {}).get("wall_ms")
        elapsed_ms = round(time.time() * 1000 - wall_ms) if wall_ms else 0
        config = meta.get("config") or {}

        live = control.read_live(sessions_dir)
        if live is not None and live.get("session") != self.paths.id:
            live = None
        counts = (live or {}).get("counts") or {}

        try:
            size = self.paths.recording.stat().st_size
        except OSError:
            size = 0
        if not self._size_samples or size != self._size_samples[-1][1]:
            self._last_growth = now
        self._size_samples.append((now, size))
        frames = (live or {}).get("frames")
        if frames is not None:
            if not self._frame_samples or frames != self._frame_samples[-1][1]:
                self._last_frame = now
            self._frame_samples.append((now, frames))

        self._events.read()
        session_t = (live or {}).get("t") or elapsed_ms
        recent = [
            e
            for e in self._events.records
            if e.get("type") not in self._QUIET_TYPES and session_t - e.get("t", 0) <= 30_000
        ]
        activity = [
            {"t": e.get("t", 0), "type": e.get("type"), "text": describe_event(e)}
            for e in self._events.records
            if e.get("type") not in self._QUIET_TYPES
        ][-8:]

        recorder_alive = control.is_recording(active)
        capture_pid = (active or {}).get("capture_pid")
        # None until the recorder has registered its capture process.
        capture_alive = (
            "ffmpeg" in (control.process_name(capture_pid) or "").lower() if capture_pid else None
        )
        free = disk_free(sessions_dir)
        stalled_s = now - self._last_growth
        sync = meta.get("sync") or {}

        issues = []
        if not recorder_alive and meta.get("status") == "recording":
            issues.append(("error", Message("issue.recorderGone")))
        if config.get("capture") and capture_alive is False:
            issues.append(("error", Message("issue.captureGone")))
        if config.get("capture") and capture_alive and stalled_s > 5:
            issues.append(("error", Message("issue.stalled", seconds=round(stalled_s))))
        elif capture_alive and frames is not None and now - self._last_frame > 5:
            issues.append(("error", Message("issue.noFrames")))
        if meta.get("status") == "recording" and elapsed_ms - ((live or {}).get("t") or 0) > 5000:
            issues.append(("error", Message("issue.noSignal")))
        if free < 2 * GB:
            issues.append(("error", Message("issue.disk", gb=round(free / GB, 1))))
        if (
            config.get("sync_marker")
            and meta.get("status") == "recording"
            and not sync.get("marker_t")
        ):
            issues.append(("warn", Message("issue.noSync")))
        if session_t > 30_000 and not recent:
            issues.append(("hint", Message("issue.idle")))

        start_url = config.get("start_url") or ""
        return {
            "id": self.paths.id,
            "status": meta.get("status"),
            "pseudonym": meta.get("pseudonym"),
            "study": meta.get("study"),
            "tasks": meta.get("tasks") or [],
            "started_at": meta.get("started_at"),
            "scenario": meta.get("scenario"),
            "preview": (live or {}).get("preview"),
            "start_host": urlsplit(start_url).netloc or start_url,
            "elapsed_ms": elapsed_ms,
            "recorder_alive": recorder_alive,
            "capture": {
                "enabled": bool(config.get("capture")),
                "display": config.get("display"),
                "display_label": (meta.get("capture") or {}).get("display_label"),
                "alive": capture_alive,
                "bytes": size,
                "bytes_per_s": self._rate(self._size_samples),
                "fps": config.get("fps"),
                "fps_measured": self._rate(self._frame_samples),
                "grabber": (meta.get("capture") or {}).get("grabber"),
                "mic": (meta.get("capture") or {}).get("mic"),
                "audio": (meta.get("capture") or {}).get("audio"),
                "audio_at": (live or {}).get("audio_at"),
                "audio_levels": (live or {}).get("audio_levels") or [],
            },
            "browser": {
                "events": counts.get("events", len(self._events.records)),
                "events_30s": len(recent),
                "screenshots": counts.get("screenshots"),
                "network": counts.get("network"),
                "activity": activity,
            },
            "disk_free": free,
            "sync": {"shown": sync.get("marker_t") is not None, "error": sync.get("error")},
            "issues": [{"level": level, "text": text} for level, text in issues],
            "log": _log_tail(self.paths.recorder_log),
        }
