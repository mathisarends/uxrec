"""The ``uxrec`` command line."""

from __future__ import annotations

import argparse
import asyncio
import logging
import os
import shutil
import sys
import tempfile
from collections.abc import Callable, Sequence
from pathlib import Path
from typing import Any

from uxrec import __version__, control
from uxrec.capture import CaptureError, list_devices
from uxrec.chrome import ChromeError
from uxrec.config import ConfigError, build_config
from uxrec.post.media import MediaError
from uxrec.post.transcript import TranscriptionError
from uxrec.session import (
    SessionError,
    SessionPaths,
    delete_session,
    find_session,
    is_expired,
    list_sessions,
    read_json,
)

# Named here so that --help does not need to import the speech-to-text stack.
PROVIDERS = ("openai", "elevenlabs")


class CliError(Exception):
    """A problem to report to the moderator, without a traceback."""


def _say(message: str = "") -> None:
    print(message, flush=True)


def _duration(milliseconds: int | None) -> str:
    if milliseconds is None:
        return "-"
    minutes, seconds = divmod(round(milliseconds / 1000), 60)
    hours, minutes = divmod(minutes, 60)
    return f"{hours}:{minutes:02}:{seconds:02}"


def _summary(paths: SessionPaths, meta: dict[str, Any]) -> str:
    counts = meta.get("counts") or {}
    return (
        f"{paths.id}: {meta.get('status')} ({meta.get('end_reason', '-')}), "
        f"{_duration(meta.get('duration_ms'))}, "
        f"{counts.get('events', 0)} events, {counts.get('screenshots', 0)} screenshots, "
        f"{counts.get('network', 0)} requests\n  {paths.root}"
    )


# --- start ----------------------------------------------------------------------------


def _config_overrides(arguments: argparse.Namespace) -> dict[str, Any]:
    names = [
        "pseudonym",
        "consent_ref",
        "study",
        "scenario",
        "tasks",
        "retention_days",
        "start_url",
        "chrome",
        "window",
        "ffmpeg",
        "fps",
        "display",
        "audio",
        "mic",
        "webcam",
        "pointer_hz",
        "screenshot_format",
        "network",
    ]
    return {name: getattr(arguments, name) for name in names}


def _recover_if_dead(sessions_dir: Path) -> dict[str, Any] | None:
    """The live recording, if any. Cleans up after one whose recorder died."""
    active = control.read_active(sessions_dir)
    if active is None or control.is_recording(active):
        return active
    paths = control.recover(sessions_dir, active)
    _say(f"The recorder of {paths.id} had died; its capture was ended and the session closed.")
    return None


def _start(arguments: argparse.Namespace) -> int:
    sessions_dir: Path = arguments.sessions_dir
    config = build_config(_config_overrides(arguments), arguments.config)
    config.validate()

    if (active := _recover_if_dead(sessions_dir)) is not None:
        raise CliError(f"{active['session']} is still recording; end it with: uxrec stop")

    paths = control.prepare_session(sessions_dir, config)
    if arguments.foreground:
        _say(f"Recording {paths.id}. Stop with Ctrl+C or: uxrec stop")
        _configure_logging(paths, echo=True)
        asyncio.run(control.record(paths, sessions_dir))
        meta = read_json(paths.meta)
        _say(_summary(paths, meta))
        return 0 if meta["status"] == "finished" else 1

    process = control.spawn_recorder(paths, sessions_dir)
    meta = control.wait_for_recording(paths, process)
    if meta["status"] != "recording":
        raise CliError(
            f"the recording did not start: {meta.get('error', meta['status'])}\n"
            f"  log: {paths.recorder_log}"
        )
    _say(f"Recording {paths.id}\n  {paths.root}\nStop with: uxrec stop")
    if meta["config"]["sync_marker"] and (meta.get("sync") or {}).get("marker_t") is None:
        _say("Warning: the sync marker could not be shown; video times will not be aligned.")
    return 0


def _record(arguments: argparse.Namespace) -> int:
    """The detached recorder process. Not meant to be run by hand."""
    paths = SessionPaths(arguments.session_dir.resolve())
    _configure_logging(paths, echo=False)
    try:
        asyncio.run(control.record(paths, arguments.sessions_dir))
    except Exception:
        logging.getLogger("uxrec").exception("the recording failed")
        return 1
    return 0


def _configure_logging(paths: SessionPaths, *, echo: bool) -> None:
    handlers: list[logging.Handler] = [logging.FileHandler(paths.recorder_log, encoding="utf-8")]
    if echo:
        console = logging.StreamHandler()
        console.setLevel(logging.WARNING)
        handlers.append(console)
    logging.basicConfig(
        level=logging.INFO,
        format="%(asctime)s %(levelname)s %(name)s: %(message)s",
        handlers=handlers,
    )


# --- stop, status ---------------------------------------------------------------------


def _stop(arguments: argparse.Namespace) -> int:
    sessions_dir: Path = arguments.sessions_dir
    active = _recover_if_dead(sessions_dir)
    if active is None:
        raise CliError("no session is recording")

    paths = SessionPaths(Path(active["dir"]))
    if not control.request_stop(sessions_dir, active):
        if control.is_recording(active):
            raise CliError(f"{paths.id} did not stop in time; see {paths.recorder_log}")
        control.recover(sessions_dir, active)
    _say(_summary(paths, read_json(paths.meta)))
    return 0


def _status(arguments: argparse.Namespace) -> int:
    active = _recover_if_dead(arguments.sessions_dir)
    if active is None:
        _say("No session is recording.")
    else:
        _say(f"Recording {active['session']} since {active['started_at']}\n  {active['dir']}")
    return 0


# --- list, delete, devices ------------------------------------------------------------


def _list(arguments: argparse.Namespace) -> int:
    sessions = list_sessions(arguments.sessions_dir)
    if not sessions:
        _say(f"No sessions in {arguments.sessions_dir}")
        return 0
    for paths in sessions:
        meta = read_json(paths.meta)
        keep = (meta.get("retention") or {}).get("delete_after", "-")
        flag = "  EXPIRED" if is_expired(meta) else ""
        _say(
            f"{paths.id:<32} {meta.get('status', '?'):<10} "
            f"{_duration(meta.get('duration_ms')):>8}  keep until {keep}{flag}"
        )
    return 0


def _delete(arguments: argparse.Namespace) -> int:
    sessions_dir: Path = arguments.sessions_dir
    if arguments.expired:
        targets = [
            paths for paths in list_sessions(sessions_dir) if is_expired(read_json(paths.meta))
        ]
    elif arguments.session:
        targets = [find_session(sessions_dir, arguments.session)]
    else:
        raise CliError("name a session or pass --expired")

    active = _recover_if_dead(sessions_dir)
    for paths in targets:
        if active is not None and active["session"] == paths.id:
            raise CliError(f"{paths.id} is recording; stop it first")
    if not targets:
        _say("Nothing to delete.")
        return 0

    for paths in targets:
        _say(f"  {paths.root}")
    if not arguments.yes:
        answer = input(f"Delete {len(targets)} session(s) completely? [y/N] ")
        if answer.strip().lower() not in ("y", "yes"):
            _say("Nothing deleted.")
            return 1
    for paths in targets:
        delete_session(paths)
    _say(f"Deleted {len(targets)} session(s).")
    return 0


def _devices(arguments: argparse.Namespace) -> int:
    devices = list_devices(arguments.ffmpeg)
    if not devices:
        _say("No devices to list on this platform; the system default microphone is used.")
        return 0
    for kind, title in (("audio", "Microphones (--mic)"), ("video", "Cameras (--webcam)")):
        _say(title)
        for device in devices:
            if device.kind == kind:
                _say(f"  {device.name}")
    return 0


# --- process --------------------------------------------------------------------------


def _process(arguments: argparse.Namespace) -> int:
    from uxrec.post.process import process_session
    from uxrec.post.vocalbin_stt import open_transcriber

    paths = find_session(arguments.sessions_dir, arguments.session)
    if read_json(paths.meta).get("status") in ("starting", "recording"):
        raise CliError(f"{paths.id} is still recording; stop it first")

    async def run() -> Any:
        if arguments.no_transcript:
            return await process_session(paths, ffmpeg=arguments.ffmpeg)
        if paths.transcript.is_file() and not arguments.retranscribe:
            _say("Reusing transcript.json (pass --retranscribe to replace it).")
            return await process_session(paths, ffmpeg=arguments.ffmpeg)
        async with open_transcriber(
            arguments.provider, model=arguments.model, language=arguments.language
        ) as transcriber:
            return await process_session(
                paths, transcriber=transcriber, language=arguments.language, ffmpeg=arguments.ffmpeg
            )

    result = asyncio.run(run())
    if result.sync["method"] == "marker":
        _say(f"Sync: video time = t {result.sync['offset_ms']:+d} ms")
    else:
        _say("Sync: no marker found in the video; video times are not aligned.")
    _say(f"Transcript: {result.words} words" if result.words else "Transcript: none")
    _say(f"Steps: {result.steps}\n  {paths.steps}")
    return 0


# --- check ----------------------------------------------------------------------------


def _check(arguments: argparse.Namespace) -> int:
    from uxrec.check import CheckError, run_sync_check, save_result

    if _recover_if_dead(arguments.sessions_dir) is not None:
        raise CliError("a session is recording; the check would show up in it")

    workdir = Path(tempfile.mkdtemp(prefix="uxrec-check-"))
    _say("Chrome opens for a few seconds and the display is recorded without audio.")
    try:
        result, paths = asyncio.run(
            run_sync_check(
                workdir, fps=arguments.fps, ffmpeg=arguments.ffmpeg, chrome=arguments.chrome
            )
        )
    except CheckError as error:
        save_result(arguments.sessions_dir, None, str(error))
        raise CliError(str(error)) from error
    finally:
        if not arguments.keep:
            shutil.rmtree(workdir, ignore_errors=True)
    save_result(arguments.sessions_dir, result)

    _say(f"Capture: {result.measured_fps} fps measured, {result.fps} requested")
    _say(f"Offset:  video time = t {result.offset_ms:+d} ms")
    _say(
        f"Click:   t = {result.click_t} ms, expected at {result.expected_video_ms} ms of video, "
        f"visible at {result.observed_video_ms} ms"
    )
    verdict = "within" if result.ok else "MORE THAN"
    _say(f"Error:   {result.error_ms:+d} ms, {verdict} one frame ({result.frame_ms:.1f} ms)")
    if arguments.keep:
        _say(f"Kept: {paths.root}")
    return 0 if result.ok else 1


# --- ui -------------------------------------------------------------------------------


def _ui(arguments: argparse.Namespace) -> int:
    import threading
    import time

    from uxrec.ui.display import open_console_window
    from uxrec.ui.server import make_server

    logging.basicConfig(level=logging.WARNING, format="%(levelname)s %(name)s: %(message)s")
    server, url = make_server(arguments.sessions_dir, arguments.config, arguments.port)
    threading.Thread(target=server.serve_forever, name="uxrec-ui", daemon=True).start()
    _say(f"uxrec console on {url}")
    try:
        if not arguments.no_window:
            opened = time.monotonic()
            window = open_console_window(url, arguments.chrome)
            if window.poll() is None:
                server.RequestHandlerClass.console.window_pid = window.pid
                while window.poll() is None:
                    time.sleep(0.5)
                server.RequestHandlerClass.console.window_pid = None
                if time.monotonic() - opened > 5:
                    return 0
            # Chrome handed the window to a console instance that was already open.
        _say("Serving until Ctrl+C.")
        if arguments.parent_stdin:
            # Electron owns this pipe. EOF also arrives if its main process crashes.
            sys.stdin.buffer.read()
            return 0
        while True:
            time.sleep(0.5)
    finally:
        server.shutdown()


# --- Parser ---------------------------------------------------------------------------


def _add_start(commands: Any) -> None:
    start = commands.add_parser(
        "start",
        help="start recording a session",
        description="Launch Chrome and the capture, then return. Options default to uxrec.toml.",
    )
    start.add_argument("--pseudonym", "-p", help="participant pseudonym, e.g. P07")
    start.add_argument("--consent", dest="consent_ref", help="reference of the signed consent form")
    start.add_argument("--study", help="study name")
    start.add_argument("--scenario", help="scenario id")
    start.add_argument("--task", dest="tasks", action="append", help="task id (repeatable)")
    start.add_argument("--retention-days", type=int, help="days the session may be kept")
    start.add_argument("--url", dest="start_url", help="page to open in Chrome")
    start.add_argument("--config", type=Path, help="config file (default: ./uxrec.toml)")

    chrome = start.add_argument_group("Chrome")
    chrome.add_argument("--chrome", help="path of the Chrome executable")
    chrome.add_argument("--window", choices=["maximized", "fullscreen", "kiosk"])

    capture = start.add_argument_group("capture")
    capture.add_argument("--mic", help="microphone name (see: uxrec devices)")
    capture.add_argument(
        "--no-audio", dest="audio", action="store_const", const=False, help="record no audio"
    )
    capture.add_argument("--webcam", help="camera name; off unless given")
    capture.add_argument("--fps", type=int, help="video frame rate (default 30)")
    capture.add_argument("--display", help="primary, all or a Windows display name (e.g. DISPLAY2)")
    capture.add_argument("--ffmpeg", help="path of the ffmpeg executable")

    browser = start.add_argument_group("browser recording")
    browser.add_argument(
        "--pointer-hz", type=float, help="sample pointer movement at this rate (default: off)"
    )
    browser.add_argument("--screenshot-format", choices=["png", "jpeg", "webp"])
    browser.add_argument(
        "--no-network", dest="network", action="store_const", const=False, help="record no network"
    )
    start.add_argument(
        "--foreground", action="store_true", help="record in this terminal until Ctrl+C"
    )
    start.set_defaults(run=_start)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        prog="uxrec", description="Record on-site usability test sessions."
    )
    parser.add_argument("--version", action="version", version=f"uxrec {__version__}")
    parser.add_argument(
        "--sessions-dir",
        type=Path,
        default=Path(os.environ.get("UXREC_SESSIONS_DIR", "sessions")),
        help="folder holding the session folders (default: ./sessions)",
    )
    commands = parser.add_subparsers(dest="command", metavar="<command>", required=True)

    _add_start(commands)
    commands.add_parser("stop", help="stop the recording").set_defaults(run=_stop)
    commands.add_parser("status", help="show whether a session is recording").set_defaults(
        run=_status
    )
    commands.add_parser("list", help="list sessions and their retention").set_defaults(run=_list)

    delete = commands.add_parser("delete", help="remove a session completely")
    delete.add_argument("session", nargs="?", help="session id, unique part of it, or 'latest'")
    delete.add_argument("--expired", action="store_true", help="all sessions past retention")
    delete.add_argument("--yes", "-y", action="store_true", help="do not ask")
    delete.set_defaults(run=_delete)

    process = commands.add_parser(
        "process",
        help="add sync offset, transcript and steps to a session",
        description="Post-process a session folder. Needs ffmpeg, and for the transcript "
        "the provider's API key in the environment.",
    )
    process.add_argument("session", help="session id, unique part of it, 'latest' or a path")
    process.add_argument(
        "--provider", choices=PROVIDERS, default="openai", help="speech-to-text provider"
    )
    process.add_argument("--model", help="speech-to-text model (default: the provider's)")
    process.add_argument("--language", help="spoken language as ISO 639-1 code, e.g. de")
    process.add_argument("--no-transcript", action="store_true", help="skip speech-to-text")
    process.add_argument(
        "--retranscribe", action="store_true", help="replace an existing transcript.json"
    )
    process.add_argument("--ffmpeg", default="ffmpeg")
    process.set_defaults(run=_process)

    check = commands.add_parser(
        "check",
        help="verify on this machine that events and video line up",
        description="Record a scripted click and compare its event time with the video frame "
        "that shows it. They must agree within one frame.",
    )
    check.add_argument("--fps", type=int, default=30)
    check.add_argument("--ffmpeg", default="ffmpeg")
    check.add_argument("--chrome", help="path of the Chrome executable")
    check.add_argument("--keep", action="store_true", help="keep the recorded check session")
    check.set_defaults(run=_check)

    ui = commands.add_parser(
        "ui",
        help="open the moderator console",
        description="Serve the console on 127.0.0.1 and open it as an app window on the "
        "second display. Recording, stopping and the sync check work as in the CLI.",
    )
    ui.add_argument("--port", type=int, default=8765, help="port on 127.0.0.1 (default 8765)")
    ui.add_argument("--config", type=Path, help="config file (default: ./uxrec.toml)")
    ui.add_argument("--chrome", help="path of the Chrome executable for the console window")
    ui.add_argument("--no-window", action="store_true", help="only serve; open the URL yourself")
    ui.add_argument("--parent-stdin", action="store_true", help=argparse.SUPPRESS)
    ui.set_defaults(run=_ui)

    devices = commands.add_parser("devices", help="list microphones and cameras")
    devices.add_argument("--ffmpeg", default="ffmpeg")
    devices.set_defaults(run=_devices)

    record = commands.add_parser("_record")
    record.add_argument("session_dir", type=Path)
    record.set_defaults(run=_record)
    return parser


_REPORTED_ERRORS = (
    CliError,
    ConfigError,
    SessionError,
    ChromeError,
    CaptureError,
    MediaError,
    TranscriptionError,
)


def main(argv: Sequence[str] | None = None) -> int:
    arguments = build_parser().parse_args(argv)
    arguments.sessions_dir = arguments.sessions_dir.resolve()
    run: Callable[[argparse.Namespace], int] = arguments.run
    try:
        return run(arguments)
    except _REPORTED_ERRORS as error:
        print(f"uxrec: {error}", file=sys.stderr)
        return 1
    except KeyboardInterrupt:
        return 130
