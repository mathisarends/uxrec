"""The OS-level capture process: screen and microphone into one file.

One ffmpeg process records the full display, so native dialogs that a page-only
capture misses are in the video, and the microphone, so audio and video share
one clock. The file is Matroska with short clusters: a recording that ends in a
crash stays readable up to its last second.
"""

from __future__ import annotations

import asyncio
import base64
import math
import os
import re
import subprocess
import sys
import time
from collections import deque
from collections.abc import Mapping
from dataclasses import dataclass
from pathlib import Path
from typing import Literal

# ffmpeg is a console program; the participant must not see a window for it.
_NO_WINDOW = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0


class CaptureError(Exception):
    """The capture process cannot be started or stopped recording."""


@dataclass(frozen=True, slots=True)
class Device:
    name: str
    kind: Literal["audio", "video"]


_DSHOW_DEVICE = re.compile(r'^\[[^\]]+\]\s+"(?P<name>.+)"\s+\((?P<kind>audio|video)\)\s*$')
_AVFOUNDATION_HEADER = re.compile(r"AVFoundation (?P<kind>audio|video) devices")
_AVFOUNDATION_DEVICE = re.compile(r"^\[[^\]]+\]\s+\[\d+\]\s+(?P<name>.+?)\s*$")


def parse_dshow_devices(output: str) -> list[Device]:
    devices = []
    for line in output.splitlines():
        if match := _DSHOW_DEVICE.match(line):
            devices.append(Device(match["name"], match["kind"]))  # type: ignore[arg-type]
    return devices


def parse_avfoundation_devices(output: str) -> list[Device]:
    devices: list[Device] = []
    kind: str | None = None
    for line in output.splitlines():
        if header := _AVFOUNDATION_HEADER.search(line):
            kind = header["kind"]
        elif kind and (match := _AVFOUNDATION_DEVICE.match(line)):
            devices.append(Device(match["name"], kind))  # type: ignore[arg-type]
    return devices


def list_devices(ffmpeg: str = "ffmpeg", platform: str = sys.platform) -> list[Device]:
    """The capture devices ffmpeg can open by name on this machine."""
    if platform == "win32":
        arguments, parse = (
            ["-list_devices", "true", "-f", "dshow", "-i", "dummy"],
            parse_dshow_devices,
        )
    elif platform == "darwin":
        arguments = ["-f", "avfoundation", "-list_devices", "true", "-i", ""]
        parse = parse_avfoundation_devices
    else:
        return []
    try:
        result = subprocess.run(
            [ffmpeg, "-hide_banner", *arguments],
            capture_output=True,
            text=True,
            encoding="utf-8",
            errors="replace",
            timeout=20,
            creationflags=_NO_WINDOW,
        )
    except FileNotFoundError as error:
        raise CaptureError(f"ffmpeg not found: {ffmpeg}") from error
    return parse(result.stderr)


def default_microphone(ffmpeg: str = "ffmpeg", platform: str = sys.platform) -> str:
    """The microphone to record when none is configured."""
    if platform != "win32":
        # avfoundation and PulseAudio both resolve "default" themselves.
        return "default"
    microphones = [
        device.name for device in list_devices(ffmpeg, platform) if device.kind == "audio"
    ]
    if not microphones:
        raise CaptureError(
            "no microphone found; plug one in, name it with --mic or record with --no-audio"
        )
    return microphones[0]


Grabber = Literal["ddagrab", "gdigrab"]


@dataclass(frozen=True, slots=True)
class Region:
    """A rectangle of the desktop, in physical pixels."""

    x: int
    y: int
    width: int
    height: int


def primary_display(platform: str = sys.platform) -> Region | None:
    """The primary display, where Chrome opens. ``None`` means "capture everything"."""
    if platform != "win32":
        # avfoundation captures one screen anyway; an X11 screen is taken whole.
        return None
    import ctypes

    user32 = ctypes.windll.user32
    # Without this, a scaled display reports its size in logical pixels.
    user32.SetProcessDPIAware()
    width, height = user32.GetSystemMetrics(0), user32.GetSystemMetrics(1)
    if width <= 0 or height <= 0:
        return None
    # The primary display is the origin of the virtual desktop.
    return Region(0, 0, width, height)


def _screen_filter(video_height: int) -> str:
    # yuv420p needs even dimensions; displays do not always have them.
    if video_height <= 0:
        return "crop=trunc(iw/2)*2:trunc(ih/2)*2"
    return f"scale=-2:'trunc(min({video_height},ih)/2)*2':flags=fast_bilinear"


def capture_command(
    output: Path,
    *,
    ffmpeg: str = "ffmpeg",
    fps: int = 30,
    mic: str | None = None,
    webcam: str | None = None,
    grabber: Grabber = "ddagrab",
    region: Region | None = None,
    video_height: int = 1080,
    max_duration_s: int = 4 * 60 * 60,
    monitor: bool = False,
    platform: str = sys.platform,
    environ: Mapping[str, str] = os.environ,
) -> list[str]:
    """The ffmpeg command line.

    ``mic=None`` records no audio. On Windows, ``grabber`` picks between the
    Desktop Duplication API (one display, fast) and GDI (any ``region`` or the
    whole desktop, slow at high resolutions). ``video_height`` scales taller
    video down, which keeps the encoder at the frame rate; 0 keeps the native size.
    """
    queue = ["-thread_queue_size", "1024"]
    # Raw screen grabs need no probing; skipping it starts the capture sooner.
    grab = ["-probesize", "32", "-analyzeduration", "0", "-framerate", str(fps), "-draw_mouse", "1"]
    inputs: list[str] = []

    if platform == "win32":
        if grabber == "ddagrab":
            # Frames arrive on the GPU; download them for the software encoder.
            source = f"ddagrab=output_idx=0:framerate={fps}:draw_mouse=1,hwdownload,format=bgra"
            inputs += ["-f", "lavfi", *queue, "-i", source]
        else:
            inputs += ["-f", "gdigrab", *grab, *queue]
            if region is not None:
                inputs += ["-offset_x", str(region.x), "-offset_y", str(region.y)]
                inputs += ["-video_size", f"{region.width}x{region.height}"]
            inputs += ["-i", "desktop"]
        if mic:
            inputs += ["-f", "dshow", "-audio_buffer_size", "50", *queue, "-i", f"audio={mic}"]
        if webcam:
            inputs += ["-f", "dshow", "-rtbufsize", "256M", *queue, "-i", f"video={webcam}"]
    elif platform == "darwin":
        inputs += ["-f", "avfoundation", "-framerate", str(fps), "-capture_cursor", "1", *queue]
        inputs += ["-i", f"Capture screen 0:{mic or 'none'}"]
        if webcam:
            inputs += ["-f", "avfoundation", "-framerate", "30", *queue, "-i", f"{webcam}:none"]
    else:
        if environ.get("XDG_SESSION_TYPE") == "wayland" or not environ.get("DISPLAY"):
            raise CaptureError(
                "screen capture on Linux needs an X11 session; Wayland is not supported yet"
            )
        inputs += ["-f", "x11grab", *grab, *queue]
        display = environ["DISPLAY"]
        if region is not None:
            inputs += ["-video_size", f"{region.width}x{region.height}"]
            display = f"{display}+{region.x},{region.y}"
        inputs += ["-i", display]
        if mic:
            inputs += ["-f", "pulse", *queue, "-i", mic]
        if webcam:
            inputs += ["-f", "v4l2", *queue, "-i", webcam]

    # On macOS the microphone is part of the screen input; elsewhere it is input 1.
    audio_input = 0 if platform == "darwin" else 1
    webcam_input = 1 if platform == "darwin" or not mic else 2

    maps = ["-map", "0:v:0"]
    if mic:
        maps += ["-map", f"{audio_input}:a:0"]
    if webcam:
        maps += ["-map", f"{webcam_input}:v:0"]

    encoding = [
        "-c:v", "libx264", "-preset", "ultrafast", "-crf", "23", "-pix_fmt", "yuv420p",
        # A keyframe every half second keeps scrubbing smooth.
        "-g", str(max(1, fps // 2)),
        "-filter:v:0", _screen_filter(video_height),
    ]  # fmt: skip
    if mic:
        encoding += ["-c:a", "aac", "-b:a", "128k"]
        if monitor:
            # Meter the samples being encoded, including digital silence.
            encoding += [
                "-af",
                (
                    "asetnsamples=n=8192:p=0,astats=metadata=1:reset=1:"
                    "measure_perchannel=none:measure_overall=Peak_level,"
                    r"ametadata=print:key=lavfi.astats.Overall.Peak_level:file='pipe\:2':direct=1"
                ),
            ]

    command = [
        ffmpeg, "-hide_banner", "-loglevel", "warning", "-nostats",
        "-progress", "pipe:2" if monitor else "pipe:1", "-y",
        *inputs,
        *maps,
        *encoding,
        # A recorder that died cannot stop its capture; this bounds the damage.
        "-t", str(max_duration_s),
        "-f", "matroska", "-cluster_time_limit", "1000", "-flush_packets", "1",
        str(output),
    ]  # fmt: skip
    if monitor:
        command += [
            "-map", "0:v:0", "-an", "-vf", "fps=1,scale='min(iw,960)':-2:flags=fast_bilinear",
            "-c:v", "mjpeg", "-threads", "1", "-q:v", "5", "-t", str(max_duration_s),
            "-f", "mpjpeg", "pipe:1",
        ]  # fmt: skip
    return command


class Capture:
    """A running ffmpeg capture."""

    def __init__(self, command: list[str], log_path: Path, *, monitor: bool = False) -> None:
        self._command = command
        self._log_path = log_path
        self._process: asyncio.subprocess.Process | None = None
        self._progress: asyncio.Task[None] | None = None
        self._recording = asyncio.Event()
        self._monitor = monitor
        self._preview_task: asyncio.Task[None] | None = None
        self.preview: dict[str, object] | None = None
        self.audio_levels: deque[float] = deque(maxlen=40)
        self.audio_at: float | None = None
        self.frames = 0

    @property
    def pid(self) -> int | None:
        return self._process.pid if self._process else None

    async def start(self) -> None:
        """Start ffmpeg. The session clock is fixed right before this call."""
        log = self._log_path.open("wb")
        try:
            self._process = await asyncio.create_subprocess_exec(
                *self._command,
                stdin=asyncio.subprocess.PIPE,
                stdout=asyncio.subprocess.PIPE,
                stderr=asyncio.subprocess.PIPE if self._monitor else log,
                creationflags=_NO_WINDOW,
            )
        except FileNotFoundError as error:
            raise CaptureError(f"ffmpeg not found: {self._command[0]}") from error
        finally:
            log.close()
        self._progress = asyncio.create_task(self._read_progress(), name="uxrec-capture")
        if self._monitor:
            self._preview_task = asyncio.create_task(self._read_preview())

    async def _read_preview(self) -> None:
        assert self._process is not None and self._process.stdout is not None
        stream = self._process.stdout
        while line := await stream.readline():
            if line.lower().startswith(b"content-length:"):
                length = int(line.partition(b":")[2])
                await stream.readline()  # blank line before the JPEG
                try:
                    frame = await stream.readexactly(length)
                except asyncio.IncompleteReadError:
                    return
                self.preview = {"at": time.time(), "jpeg": base64.b64encode(frame).decode("ascii")}

    async def _read_progress(self) -> None:
        assert self._process is not None
        stream = self._process.stderr if self._monitor else self._process.stdout
        assert stream is not None
        with self._log_path.open("ab") as log:
            async for line in stream:
                key, _, value = line.decode("ascii", "replace").strip().partition("=")
                if key == "frame" and value.isdigit():
                    self.frames = int(value)
                    if self.frames > 0:
                        self._recording.set()
                elif key == "lavfi.astats.Overall.Peak_level":
                    peak = float(value)
                    self.audio_levels.append(
                        round(max(-90.0, peak), 1) if math.isfinite(peak) else -90.0
                    )
                    self.audio_at = time.time()
                elif self._monitor and not re.match(rb"(?:\w+=|frame:\d+)", line):
                    log.write(line)
                    log.flush()

    async def wait_until_recording(self, timeout_s: float = 20.0) -> None:
        """Return once the first frames are written; fail if ffmpeg gives up first."""
        assert self._process is not None
        recording = asyncio.create_task(self._recording.wait())
        exited = asyncio.create_task(self._process.wait())
        try:
            done, _ = await asyncio.wait(
                {recording, exited}, timeout=timeout_s, return_when=asyncio.FIRST_COMPLETED
            )
        finally:
            recording.cancel()
            exited.cancel()
        if recording in done:
            return
        reason = "exited" if exited in done else "wrote no frames in time"
        raise CaptureError(f"capture {reason}: {self._log_tail()}")

    async def wait(self) -> int:
        assert self._process is not None
        return await self._process.wait()

    async def stop(self, timeout_s: float = 15.0) -> None:
        """Stop gracefully with ``q`` on stdin, so ffmpeg finishes the file."""
        process = self._process
        if process is None:
            return
        if process.returncode is None and process.stdin is not None:
            try:
                process.stdin.write(b"q")
                await process.stdin.drain()
                process.stdin.close()
            except (BrokenPipeError, ConnectionResetError, OSError):
                pass
        try:
            await asyncio.wait_for(process.wait(), timeout_s)
        except TimeoutError:
            process.kill()
            await process.wait()
        if self._progress is not None:
            await asyncio.gather(self._progress, return_exceptions=True)
        if self._preview_task is not None:
            await asyncio.gather(self._preview_task, return_exceptions=True)

    def _log_tail(self, lines: int = 5) -> str:
        try:
            text = self._log_path.read_text(encoding="utf-8", errors="replace")
        except OSError:
            return "no log"
        return " | ".join(text.strip().splitlines()[-lines:]) or "no output"
