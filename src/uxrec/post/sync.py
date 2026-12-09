"""Aligning session time with video time.

The capture process needs a moment to start, so video time zero is later than
``t = 0``. The recorder flashes the viewport once before the first task and
records when; the frame in which the flash appears gives the offset:

    video time (ms) = t + offset_ms
"""

from __future__ import annotations

import logging
from pathlib import Path
from typing import Any

from uxrec.post.media import Frame, scan_frames

logger = logging.getLogger(__name__)

_SEARCH_S = 60.0
_MIN_FRACTION = 0.12
"""Share of the frame the flash must fill. Chrome's viewport fills most of one
display, but a recording of several displays shows it on only one of them."""


def is_marker_color(red: int, green: int, blue: int) -> bool:
    """Magenta, with room for what video compression does to it."""
    return red >= 170 and blue >= 170 and green <= 110


def find_marker(frames: list[Frame]) -> float | None:
    """Video time, in seconds, of the first frame that shows the flash."""
    for frame in frames:
        if frame.fraction(is_marker_color) >= _MIN_FRACTION:
            return frame.time_s
    return None


def synchronize(recording: Path, marker_t: int | None, *, ffmpeg: str = "ffmpeg") -> dict[str, Any]:
    """The ``sync`` block of ``session.json``."""
    if marker_t is None:
        logger.warning("the session has no sync marker; video times are unaligned")
        return {"method": "none", "offset_ms": 0}

    marker_s = find_marker(scan_frames(recording, ffmpeg=ffmpeg, duration_s=_SEARCH_S))
    if marker_s is None:
        logger.warning("the sync marker is not visible in the video; video times are unaligned")
        return {"method": "none", "offset_ms": 0, "marker_t": marker_t}

    marker_video_ms = round(marker_s * 1000)
    return {
        "method": "marker",
        "marker_t": marker_t,
        "marker_video_ms": marker_video_ms,
        "offset_ms": marker_video_ms - marker_t,
    }
