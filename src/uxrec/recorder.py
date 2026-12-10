"""One recording, from launching Chrome to the finished session folder.

The recorder owns the session lifecycle and the session clock. It launches
Chrome and the capture process and stops both, in an order that leaves a usable
folder whichever of them ends first.
"""

from __future__ import annotations

import asyncio
import logging
import platform
import socket
import sys
from importlib import metadata
from typing import Any

from cdpify import CdpClient, CDPError

from uxrec import __version__
from uxrec.browser import BrowserError, BrowserRecorder
from uxrec.capture import (
    Capture,
    CaptureError,
    Grabber,
    Region,
    capture_command,
    default_microphone,
    primary_display,
)
from uxrec.chrome import Chrome, launch_chrome
from uxrec.clock import SessionClock
from uxrec.config import Config
from uxrec.session import (
    SCHEMA_VERSION,
    SessionPaths,
    read_json,
    retention,
    utc_now_iso,
    write_json,
)
from uxrec.ui.display import Monitor, monitors, move_to_monitor
from uxrec.window import bring_to_front

logger = logging.getLogger(__name__)

# Chrome's start page for a participant who is not sent to a URL.
_NEW_TAB = "chrome://newtab/"


def new_session_meta(paths: SessionPaths, config: Config) -> dict[str, Any]:
    """``session.json`` as written before the recorder starts."""
    assert config.retention_days is not None
    return {
        "schema_version": SCHEMA_VERSION,
        "id": paths.id,
        "status": "starting",
        "pseudonym": config.pseudonym,
        "study": config.study,
        "scenario": config.scenario,
        "tasks": list(config.tasks),
        "consent": {"ref": config.consent_ref, "data_types": config.consent_data_types()},
        "retention": retention(config.retention_days),
        "machine": {
            "hostname": socket.gethostname(),
            "os": f"{platform.system()} {platform.release()}",
        },
        "versions": {
            "uxrec": __version__,
            "python": platform.python_version(),
            "cdpify": metadata.version("cdpify"),
        },
        "config": config.to_dict(),
    }


def update_meta(paths: SessionPaths, **changes: Any) -> dict[str, Any]:
    meta = read_json(paths.meta)
    for key, value in changes.items():
        if isinstance(value, dict) and isinstance(meta.get(key), dict):
            meta[key].update(value)
        else:
            meta[key] = value
    write_json(paths.meta, meta)
    return meta


class Recorder:
    def __init__(self, paths: SessionPaths, config: Config) -> None:
        self.paths = paths
        self.config = config
        self.clock: SessionClock | None = None
        self.browser: BrowserRecorder | None = None
        self.chrome: Chrome | None = None
        self.capture: Capture | None = None
        self._client: CdpClient | None = None
        self._stopped = False
        self._display: Monitor | None = None

    # --- Start ----------------------------------------------------------------------

    async def start(self) -> None:
        """Bring everything up; on failure, take it down again and re-raise."""
        try:
            await self._start()
        except BaseException as error:
            await self.stop("failed", error=error)
            raise

    async def _start(self) -> None:
        config = self.config
        if config.capture and config.display not in ("primary", "all"):
            available = monitors()
            self._display = next((m for m in available if m.device == config.display), None)
            if self._display is None:
                raise CaptureError(f"Aufnahmebildschirm {config.display} ist nicht angeschlossen")
            if not self._displays_available(available):
                raise CaptureError("Der Interviewer-Bildschirm ist nicht mehr angeschlossen")
        self.chrome = await launch_chrome(
            executable=config.chrome, window=config.window, headless=config.headless
        )
        if self._display and not config.headless:
            moved = await asyncio.to_thread(
                move_to_monitor,
                self.chrome.pid,
                self._display,
                fullscreen=config.window in ("fullscreen", "kiosk"),
            )
            if not moved:
                raise CaptureError(
                    "Teilnehmerfenster konnte nicht auf den Aufnahmebildschirm wechseln"
                )
        self._client = CdpClient(self.chrome.ws_url, default_timeout_seconds=15.0)
        await self._client.connect()
        chrome_version = (await self._client.browser.get_version()).product

        capture_info: dict[str, Any] = {"enabled": config.capture}
        if config.capture:
            capture_info.update(await self._start_capture())
        else:
            self.clock = SessionClock.start()
        assert self.clock is not None

        update_meta(
            self.paths,
            started_at=utc_now_iso(),
            clock={"wall_ms": self.clock.wall_ms},
            versions={"chrome": chrome_version},
            capture=capture_info,
        )

        self.browser = BrowserRecorder(
            self._client,
            self.clock,
            self.paths,
            pointer_hz=config.pointer_hz,
            screenshots=config.screenshots,
            screenshot_format=config.screenshot_format,
            network=config.network,
        )
        await self.browser.start()
        tab = await self.browser.wait_for_page()

        if not config.headless and not await asyncio.to_thread(bring_to_front, self.chrome.pid):
            logger.warning("Chrome could not be brought to the front; it may be hidden")
        if config.sync_marker:
            await self._flash_sync_marker(tab)
        await self.browser.navigate(tab, config.start_url or _NEW_TAB)
        # Only now: `uxrec start` returns on this and reports how the start went.
        update_meta(self.paths, status="recording")
        logger.info("recording %s", self.paths.id)

    async def _flash_sync_marker(self, tab: str) -> None:
        assert self.browser is not None
        try:
            marker_t = await self.browser.flash_sync_marker(tab)
        except BrowserError as error:
            # A session without the marker is still a session; its video times
            # just cannot be aligned.
            logger.warning("%s", error)
            update_meta(self.paths, sync={"marker_t": None, "error": str(error)})
        else:
            update_meta(self.paths, sync={"marker_t": marker_t})

    async def _start_capture(self) -> dict[str, Any]:
        """Start ffmpeg and fix ``t = 0`` at the moment it is started."""
        config = self.config
        mic = (config.mic or default_microphone(config.ffmpeg)) if config.audio else None

        attempts: list[tuple[Grabber, Region | None]]
        if self._display:
            screen = self._display
            if not self._displays_available(monitors()):
                raise CaptureError("Die Bildschirmaufteilung hat sich seit der Auswahl geändert")
            # Win32 device names and DXGI output indices use different enumerations.
            # Explicit selections use the monitor's full physical desktop rectangle.
            attempts = [("gdigrab", Region(screen.x, screen.y, screen.width, screen.height))]
        elif sys.platform != "win32":
            attempts = [("gdigrab", None)]
        elif config.display == "all":
            attempts = [("gdigrab", None)]
        elif config.grabber == "gdigrab":
            attempts = [("gdigrab", primary_display())]
        elif config.grabber == "ddagrab":
            attempts = [("ddagrab", None)]
        else:
            # Desktop Duplication is fast but unavailable in some remote sessions.
            attempts = [("ddagrab", None), ("gdigrab", primary_display())]

        failure: CaptureError | None = None
        for grabber, region in attempts:
            command = capture_command(
                self.paths.recording,
                ffmpeg=config.ffmpeg,
                fps=config.fps,
                mic=mic,
                webcam=config.webcam,
                grabber=grabber,
                region=region,
                video_height=config.video_height,
                max_duration_s=config.max_duration_s,
                monitor=True,
            )
            capture = Capture(command, self.paths.capture_log, monitor=True)
            clock = SessionClock.start()
            await capture.start()
            try:
                await capture.wait_until_recording()
            except CaptureError as error:
                logger.warning("capture with %s failed: %s", grabber, error)
                failure = error
                await capture.stop(timeout_s=2.0)
                continue
            self.capture, self.clock = capture, clock
            info: dict[str, Any] = {
                "file": self.paths.recording.name,
                "fps": config.fps,
                "audio": mic is not None,
                "mic": mic,
                "webcam": config.webcam,
            }
            if sys.platform == "win32":
                info["grabber"] = grabber
            if self._display:
                info["display_label"] = self._display.label
            return info
        assert failure is not None
        raise failure

    # --- Run ------------------------------------------------------------------------

    async def run(self, stop: asyncio.Event) -> str:
        """Record until asked to stop or until Chrome or the capture ends."""
        assert self.browser is not None and self.chrome is not None
        waits = {
            asyncio.create_task(stop.wait()): "stopped",
            asyncio.create_task(self.chrome.wait()): "chrome_exited",
            asyncio.create_task(self.browser.closed.wait()): "chrome_exited",
        }
        if self.capture is not None:
            waits[asyncio.create_task(self.capture.wait())] = "capture_exited"
        if self._display:
            waits[asyncio.create_task(self._wait_for_display_change())] = "display_changed"
        try:
            done, _ = await asyncio.wait(waits, return_when=asyncio.FIRST_COMPLETED)
        finally:
            for task in waits:
                task.cancel()
        # A stop request wins over whatever else ended at the same moment.
        reasons = {waits[task] for task in done}
        return "stopped" if "stopped" in reasons else sorted(reasons)[0]

    def _displays_available(self, available: list[Monitor]) -> bool:
        studio = self.config.studio_display
        return self._display in available and (
            studio is None or any(m.device == studio for m in available)
        )

    async def _wait_for_display_change(self) -> None:
        # Windows can move the studio onto the captured display after a disconnect.
        while self._displays_available(await asyncio.to_thread(monitors)):
            await asyncio.sleep(1)

    # --- Stop -----------------------------------------------------------------------

    async def stop(self, reason: str, *, error: BaseException | None = None) -> None:
        """End the recording and finalize the folder. Safe to call in any state."""
        if self._stopped:
            return
        self._stopped = True
        duration_ms = self.clock.now() if self.clock else None

        counts: dict[str, int] = {}
        if self.browser is not None:
            await self._quietly(self.browser.stop(), "stopping the browser recorder")
            counts = self.browser.counts
        if self.capture is not None:
            await self._quietly(self.capture.stop(), "stopping the capture")
        if self._client is not None:
            if self._client.is_connected:
                await self._quietly(self._client.browser.close(), "closing Chrome")
            await self._quietly(self._client.disconnect(), "disconnecting")
        if self.chrome is not None:
            await self._quietly(self.chrome.close(), "removing the Chrome profile")

        changes: dict[str, Any] = {
            "status": "failed" if error is not None else "finished",
            "ended_at": utc_now_iso(),
            "end_reason": reason,
            "counts": counts,
        }
        if duration_ms is not None:
            changes["duration_ms"] = duration_ms
        if error is not None:
            changes["error"] = f"{type(error).__name__}: {error}"
        update_meta(self.paths, **changes)
        logger.info("session %s ended: %s", self.paths.id, reason)

    @staticmethod
    async def _quietly(step: Any, what: str) -> None:
        try:
            await asyncio.wait_for(step, 30.0)
        except (CDPError, CaptureError, OSError, TimeoutError) as error:
            logger.warning("%s failed: %s", what, error)
