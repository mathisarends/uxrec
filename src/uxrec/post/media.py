"""Reading the recording with ffmpeg: frames for analysis and audio for transcription."""

from __future__ import annotations

import re
import subprocess
import sys
import wave
from collections.abc import Callable, Iterator
from dataclasses import dataclass
from pathlib import Path

_NO_WINDOW = subprocess.CREATE_NO_WINDOW if sys.platform == "win32" else 0
_PTS_TIME = re.compile(rb"Parsed_showinfo.*\bpts_time:\s*(-?[0-9.]+)")

GRID = (32, 18)
"""Frames are analysed as a coarse grid; colour areas survive, details do not matter."""

SAMPLE_RATE = 16_000


class MediaError(Exception):
    """ffmpeg could not read the recording."""


def _run(command: list[str]) -> subprocess.CompletedProcess[bytes]:
    try:
        return subprocess.run(command, capture_output=True, creationflags=_NO_WINDOW)
    except FileNotFoundError as error:
        raise MediaError(f"ffmpeg not found: {command[0]}") from error


@dataclass(frozen=True, slots=True)
class Frame:
    time_s: float
    """Presentation time in the recording."""
    rgb: bytes
    """``GRID`` pixels, three bytes each."""

    def fraction(self, matches: Callable[[int, int, int], bool]) -> float:
        """The share of the frame whose colour satisfies ``matches``."""
        pixels = len(self.rgb) // 3
        hits = sum(
            1
            for index in range(0, pixels * 3, 3)
            if matches(self.rgb[index], self.rgb[index + 1], self.rgb[index + 2])
        )
        return hits / pixels


def scan_frames(
    recording: Path, *, ffmpeg: str = "ffmpeg", duration_s: float = 60.0
) -> list[Frame]:
    """The frames of the first ``duration_s`` seconds, each with its video time."""
    width, height = GRID
    command = [
        ffmpeg, "-hide_banner", "-loglevel", "info", "-nostats",
        "-t", str(duration_s), "-i", str(recording),
        "-map", "0:v:0",
        "-vf", f"scale={width}:{height}:flags=area,showinfo",
        # Every frame exactly once, with the timestamp it has in the file.
        "-fps_mode", "passthrough",
        "-f", "rawvideo", "-pix_fmt", "rgb24", "pipe:1",
    ]  # fmt: skip
    result = _run(command)
    times = [float(match) for match in _PTS_TIME.findall(result.stderr)]
    size = width * height * 3
    count = len(result.stdout) // size
    if result.returncode != 0 or count == 0 or count != len(times):
        tail = result.stderr.decode("utf-8", "replace").strip().splitlines()[-3:]
        raise MediaError(f"could not read frames from {recording.name}: {' | '.join(tail)}")
    return [
        Frame(time_s=times[index], rgb=result.stdout[index * size : (index + 1) * size])
        for index in range(count)
    ]


def extract_audio(recording: Path, wav: Path, *, ffmpeg: str = "ffmpeg") -> None:
    """Write the microphone track as 16 kHz mono PCM.

    The audio is padded so that its first sample is time zero of the recording;
    word timestamps are then video times.
    """
    command = [
        ffmpeg, "-hide_banner", "-loglevel", "error", "-nostats", "-y",
        "-i", str(recording),
        "-map", "0:a:0",
        "-af", "aresample=async=1:first_pts=0",
        "-ac", "1", "-ar", str(SAMPLE_RATE), "-c:a", "pcm_s16le",
        str(wav),
    ]  # fmt: skip
    result = _run(command)
    if result.returncode != 0:
        tail = result.stderr.decode("utf-8", "replace").strip().splitlines()[-3:]
        raise MediaError(f"could not extract audio from {recording.name}: {' | '.join(tail)}")


def split_wav(wav: Path, chunk_s: float, directory: Path) -> Iterator[tuple[float, Path]]:
    """Cut a WAV file into chunks; yields each chunk with its start time.

    Chunks are cut at exact sample positions, so times stay exact across them.
    """
    with wave.open(str(wav), "rb") as source:
        parameters = source.getparams()
        frames_per_chunk = int(chunk_s * parameters.framerate)
        index = 0
        while True:
            frames = source.readframes(frames_per_chunk)
            if not frames:
                return
            chunk = directory / f"chunk-{index:04}.wav"
            with wave.open(str(chunk), "wb") as target:
                target.setparams(parameters)
                target.writeframes(frames)
            yield index * frames_per_chunk / parameters.framerate, chunk
            index += 1
