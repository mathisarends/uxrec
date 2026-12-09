"""The sync acceptance check.

A scripted click on a visible target, then a comparison of the click event's
``t`` with the video frame in which the click shows: they must agree within one
frame. Run it on a lab machine to see that capture, Chrome and clock line up.
"""

from __future__ import annotations

import asyncio
from dataclasses import asdict, dataclass
from pathlib import Path
from typing import Any

from uxrec.config import Config
from uxrec.control import state_dir
from uxrec.post.media import scan_frames
from uxrec.post.sync import synchronize
from uxrec.recorder import Recorder, new_session_meta
from uxrec.session import (
    SessionPaths,
    create_session,
    read_json,
    read_jsonl,
    utc_now_iso,
    write_json,
)

_CHECK_PAGE = """<!doctype html>
<html lang="en">
  <head>
    <meta charset="utf-8" />
    <title>uxrec sync check</title>
    <style>
      html, body { height: 100%; margin: 0; background: #000; }
    </style>
  </head>
  <body>
    <script>
      // The whole viewport is the target: a click turns it green.
      addEventListener('click', () => { document.body.style.background = '#00ff00'; });
    </script>
  </body>
</html>
"""


class CheckError(Exception):
    """The check could not be carried out."""


@dataclass(frozen=True, slots=True)
class SyncCheck:
    fps: int
    measured_fps: float
    offset_ms: int
    click_t: int
    expected_video_ms: int
    """Where the offset says the click is in the video."""
    observed_video_ms: int
    """The first frame that shows the click."""

    @property
    def frame_ms(self) -> float:
        return 1000 / self.fps

    @property
    def error_ms(self) -> int:
        return self.observed_video_ms - self.expected_video_ms

    @property
    def ok(self) -> bool:
        return abs(self.error_ms) <= self.frame_ms


def is_click_color(red: int, green: int, blue: int) -> bool:
    return green >= 170 and red <= 110 and blue <= 110


async def _wait_until_loaded(recorder: Recorder, tab: str, title: str) -> None:
    assert recorder.browser is not None
    async with asyncio.timeout(15):
        while True:
            session = recorder.browser.page_session(tab)
            state = await session.runtime.evaluate(
                expression="[document.title, document.readyState]", return_by_value=True
            )
            if state.result.value == [title, "complete"]:
                return
            await asyncio.sleep(0.1)


async def _click_viewport_center(recorder: Recorder, tab: str) -> None:
    assert recorder.browser is not None
    session = recorder.browser.page_session(tab)
    size = await session.runtime.evaluate(
        expression="[innerWidth, innerHeight]", return_by_value=True
    )
    x, y = size.result.value[0] / 2, size.result.value[1] / 2
    await session.input.dispatch_mouse_event(type="mouseMoved", x=x, y=y)
    await asyncio.sleep(0.5)
    for kind in ("mousePressed", "mouseReleased"):
        await session.input.dispatch_mouse_event(type=kind, x=x, y=y, button="left", click_count=1)


async def run_sync_check(
    workdir: Path,
    *,
    fps: int = 30,
    ffmpeg: str = "ffmpeg",
    chrome: str | None = None,
) -> tuple[SyncCheck, SessionPaths]:
    """Record a short session with one scripted click and measure it.

    Chrome opens on the real display for a few seconds. No audio is recorded.
    """
    workdir.mkdir(parents=True, exist_ok=True)
    page = workdir / "sync-check.html"
    page.write_text(_CHECK_PAGE, encoding="utf-8")

    config = Config(
        pseudonym="sync-check",
        consent_ref="none: scripted self-test, no participant",
        retention_days=1,
        start_url=page.resolve().as_uri(),
        chrome=chrome,
        ffmpeg=ffmpeg,
        fps=fps,
        audio=False,
        network=False,
    )
    paths = create_session(workdir, config.pseudonym)
    write_json(paths.meta, new_session_meta(paths, config))

    recorder = Recorder(paths, config)
    await recorder.start()
    try:
        assert recorder.browser is not None
        tab = await recorder.browser.wait_for_page()
        await _wait_until_loaded(recorder, tab, "uxrec sync check")
        await asyncio.sleep(1.0)
        await _click_viewport_center(recorder, tab)
        await asyncio.sleep(1.5)
    finally:
        await recorder.stop("stopped")

    return measure(paths, fps=fps, ffmpeg=ffmpeg), paths


def measure(paths: SessionPaths, *, fps: int, ffmpeg: str = "ffmpeg") -> SyncCheck:
    marker_t = (read_json(paths.meta).get("sync") or {}).get("marker_t")
    sync = synchronize(paths.recording, marker_t, ffmpeg=ffmpeg)
    if sync["method"] != "marker":
        raise CheckError(
            "the sync marker is not visible in the video: "
            "is Chrome on the display that is being recorded?"
        )
    click = next((e for e in read_jsonl(paths.events) if e["type"] == "click"), None)
    if click is None:
        raise CheckError("the scripted click was not recorded")

    frames = scan_frames(paths.recording, ffmpeg=ffmpeg)
    shown = next((f for f in frames if f.fraction(is_click_color) >= 0.12), None)
    if shown is None:
        raise CheckError("the click is not visible in the video")
    return SyncCheck(
        fps=fps,
        measured_fps=round((len(frames) - 1) / (frames[-1].time_s - frames[0].time_s), 1),
        offset_ms=sync["offset_ms"],
        click_t=click["t"],
        expected_video_ms=click["t"] + sync["offset_ms"],
        observed_video_ms=round(shown.time_s * 1000),
    )


# --- The last result on this machine --------------------------------------------------


def _result_file(sessions_dir: Path) -> Path:
    return state_dir(sessions_dir) / "check.json"


def save_result(sessions_dir: Path, result: SyncCheck | None, error: str | None = None) -> None:
    """Remember the outcome, so the console can show when the machine was last checked."""
    record: dict[str, Any] = {"at": utc_now_iso()}
    if result is not None:
        record |= asdict(result) | {"error_ms": result.error_ms, "ok": result.ok}
    else:
        record |= {"ok": False, "failure": error}
    state_dir(sessions_dir).mkdir(parents=True, exist_ok=True)
    write_json(_result_file(sessions_dir), record)


def last_result(sessions_dir: Path) -> dict[str, Any] | None:
    try:
        return read_json(_result_file(sessions_dir))
    except (OSError, ValueError):
        return None
