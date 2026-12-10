"""The console's local HTTP server: a static page and a small JSON API.

The API calls what the CLI calls. Long actions (start, stop, the sync check,
processing) run in background threads or processes; the page polls
``/api/state`` once a second and shows their progress.

The server binds to 127.0.0.1. Any web page the moderator opens could still
send requests there, so every API call must carry the token that only the
console page knows, and the ``Host`` header must name this server (against DNS
rebinding).
"""

from __future__ import annotations

import asyncio
import json
import logging
import mimetypes
import os
import re
import secrets
import shutil
import socket
import subprocess
import sys
import tempfile
import threading
import time
from http import HTTPStatus
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from importlib import resources
from pathlib import Path
from typing import Any
from urllib.parse import urlsplit

from uxrec import __version__, control
from uxrec.capture import CaptureError
from uxrec.chrome import ChromeError
from uxrec.config import Config, ConfigError, build_config
from uxrec.session import SessionError, SessionPaths, find_session, read_json
from uxrec.ui import library, state
from uxrec.ui.display import monitors, move_to_monitor
from uxrec.ui.i18n import Message, localized

logger = logging.getLogger(__name__)

_REPORTED = (ConfigError, SessionError, ChromeError, CaptureError)


class ApiError(Exception):
    def __init__(self, message: str, status: HTTPStatus = HTTPStatus.BAD_REQUEST) -> None:
        super().__init__(message)
        self.status = status


class Console:
    """The console's actions and its view of the lab machine."""

    def __init__(self, sessions_dir: Path, config_path: Path | None, address: str) -> None:
        self.sessions_dir = sessions_dir
        self.config_path = config_path
        self.address = address
        self.library_roots = {"local": sessions_dir}
        self.archive_error: str | None = None
        if archive := os.environ.get("UXREC_ARCHIVE_DIR"):
            if Path(archive).resolve() != sessions_dir.resolve():
                self.library_roots["archive"] = Path(archive)
        self._lock = threading.Lock()
        self._live: state.LiveSession | None = None
        self._job: dict[str, Any] | None = None
        self._processing: dict[str, subprocess.Popen[bytes]] = {}
        self._system: tuple[float, list[dict[str, Any]]] | None = None
        studio_pid = os.environ.get("UXREC_STUDIO_PID", "")
        self.window_pid = int(studio_pid) if studio_pid.isdecimal() else None

    # --- Reading --------------------------------------------------------------------

    def config(self, **overrides: Any) -> Config:
        return build_config(overrides, self.config_path)

    def _active(self) -> dict[str, Any] | None:
        """The recording in progress; cleans up after a recorder that died."""
        active = control.read_active(self.sessions_dir)
        if active is None or control.is_recording(active):
            return active
        paths = control.recover(self.sessions_dir, active)
        self._set_job("recover", "done", Message("job.recover", id=paths.id))
        return None

    def view(self) -> dict[str, Any]:
        with self._lock:
            active = self._active()
            recording = None
            if active is not None:
                paths = SessionPaths(Path(active["dir"]))
                if self._live is None or self._live.paths != paths:
                    self._live = state.LiveSession(paths)
                try:
                    meta = read_json(paths.meta)
                except (OSError, ValueError):
                    meta = {}
                recording = self._live.snapshot(self.sessions_dir, meta, active)
            else:
                self._live = None

            try:
                prepare: dict[str, Any] | None = state.prepare_view(
                    self.config(), self.sessions_dir
                )
                config_error = None
            except ConfigError as error:
                prepare, config_error = None, str(error)

            displays = monitors()
            return {
                "version": __version__,
                "machine": {"host": socket.gethostname(), "address": self.address},
                "displays": len(displays) or None,
                "screens": [
                    {
                        "id": m.device,
                        "label": m.label,
                        "width": m.width,
                        "height": m.height,
                        "primary": m.primary,
                    }
                    for m in displays
                ]
                if displays or sys.platform == "win32"
                else None,
                "managed_window": self.window_pid is not None,
                "sessions_dir": str(self.sessions_dir),
                "archive_error": self.archive_error,
                "prepare": prepare,
                "config_error": config_error,
                "recording": recording,
                "job": self._job,
                "processing": sorted(
                    sid for sid, process in self._processing.items() if process.poll() is None
                ),
                "latest": (state.sessions_view(self.sessions_dir) or [None])[0],
            }

    def system(self, refresh: bool = False) -> list[dict[str, Any]]:
        cached = self._system
        if cached is not None and not refresh and time.monotonic() - cached[0] < 30:
            return cached[1]
        try:
            checks = state.system_checks(self.config(), self.sessions_dir)
        except ConfigError as error:
            checks = [
                state._check("config", "uxrec.toml", "error", Message("system.invalid"), str(error))
            ]
        self._system = (time.monotonic(), checks)
        return checks

    def sessions(self) -> list[dict[str, Any]]:
        running = {sid for sid, process in self._processing.items() if process.poll() is None}
        sessions = []
        for source, root in self.library_roots.items():
            try:
                if source == "archive" and not root.is_dir():
                    raise FileNotFoundError(root)
                summaries = state.sessions_view(root)
            except OSError:
                if source != "archive":
                    raise
                self.archive_error = Message("error.archive", default_lang="de")
                continue
            if source == "archive":
                self.archive_error = None
            for session in summaries:
                session["source"] = source
                if source == "local" and session["id"] in running:
                    session["status"] = "processing"
                sessions.append(session)
        return sorted(sessions, key=lambda s: s.get("started_at") or s["id"], reverse=True)

    # --- Jobs -----------------------------------------------------------------------

    def _set_job(self, kind: str, phase: str, message: str = "", **extra: Any) -> None:
        self._job = {"kind": kind, "phase": phase, "message": message, "at": time.time(), **extra}

    def _busy(self) -> bool:
        return self._job is not None and self._job["phase"] == "running"

    def _in_background(self, name: str, work: Any) -> None:
        threading.Thread(target=work, name=f"uxrec-ui-{name}", daemon=True).start()

    def start(self, body: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            if self._busy():
                raise ApiError(Message("error.busy"), HTTPStatus.CONFLICT)
            if self._active() is not None:
                raise ApiError(Message("error.recording"), HTTPStatus.CONFLICT)

            config = self.config(
                pseudonym=(body.get("pseudonym") or "").strip() or None,
                consent_ref=(body.get("consent_ref") or "").strip() or None,
                start_url=(body.get("start_url") or "").strip() or None,
            )
            missing = [t for t in config.consent_data_types() if t not in body.get("consent", [])]
            if missing:
                raise ApiError(Message("error.consent", types=", ".join(missing)))
            source_id, studio_id = body.get("record_display"), body.get("studio_display")
            if source_id is not None or studio_id is not None:
                config.validate()
                available = monitors()
                source = next((m for m in available if m.device == source_id), None)
                studio = next((m for m in available if m.device == studio_id), None)
                if not source or not config.capture:
                    raise ApiError(Message("error.source", default_lang="de"))
                if studio_id is not None and not studio:
                    raise ApiError(Message("error.target", default_lang="de"))
                if len(available) > 1 and (not studio or studio == source):
                    raise ApiError(Message("error.sameDisplay", default_lang="de"))
                if (
                    studio
                    and studio != source
                    and self.window_pid
                    and not move_to_monitor(self.window_pid, studio)
                ):
                    raise ApiError(Message("error.moveStudio", default_lang="de"))
                config.display = source.device
                config.studio_display = studio.device if studio else None
            if config.display == "all":
                raise ApiError(Message("error.all"))
            paths = control.prepare_session(self.sessions_dir, config)
            process = control.spawn_recorder(paths, self.sessions_dir)
            self._set_job("start", "running", Message("job.start"), session=paths.id)

        def wait() -> None:
            meta = control.wait_for_recording(paths, process)
            with self._lock:
                if meta["status"] == "recording":
                    self._set_job("start", "done", Message("state.recording"), session=paths.id)
                else:
                    reason = meta.get("error", meta["status"])
                    self._set_job(
                        "start",
                        "failed",
                        Message("job.startFailed", reason=reason),
                        session=paths.id,
                    )

        self._in_background("start", wait)
        return {"session": paths.id}

    def stop(self, expected: str | None = None) -> dict[str, Any]:
        with self._lock:
            active = self._active()
            if active is None:
                raise ApiError(Message("error.noRecording"), HTTPStatus.CONFLICT)
            if expected and expected != active["session"]:
                raise ApiError(Message("error.changed"), HTTPStatus.CONFLICT)
            if self._busy():
                raise ApiError(Message("error.busy"), HTTPStatus.CONFLICT)
            self._set_job("stop", "running", Message("job.stop"), session=active["session"])

        def work() -> None:
            stopped = control.request_stop(self.sessions_dir, active)
            with self._lock:
                if not stopped and not control.is_recording(active):
                    control.recover(self.sessions_dir, active)
                    stopped = True
                if stopped:
                    self._set_job("stop", "done", Message("job.saved"), session=active["session"])
                else:
                    self._set_job(
                        "stop",
                        "failed",
                        Message("job.stopFailed"),
                        session=active["session"],
                    )

        self._in_background("stop", work)
        return {"session": active["session"]}

    def check(self) -> dict[str, Any]:
        from uxrec.check import CheckError, run_sync_check, save_result

        with self._lock:
            if self._busy():
                raise ApiError(Message("error.busy"), HTTPStatus.CONFLICT)
            if self._active() is not None:
                raise ApiError(Message("error.checkDuringRecording"), HTTPStatus.CONFLICT)
            config = self.config()
            self._set_job("check", "running", Message("job.check"))

        def work() -> None:
            workdir = Path(tempfile.mkdtemp(prefix="uxrec-check-"))
            try:
                result, _ = asyncio.run(
                    run_sync_check(
                        workdir, fps=config.fps, ffmpeg=config.ffmpeg, chrome=config.chrome
                    )
                )
            except (CheckError, *_REPORTED) as error:
                save_result(self.sessions_dir, None, str(error))
                self._set_job("check", "failed", str(error))
            except Exception as error:
                logger.exception("the sync check failed")
                self._set_job("check", "failed", f"{type(error).__name__}: {error}")
            else:
                save_result(self.sessions_dir, result)
                verdict = "job.syncGood" if result.ok else "job.syncBad"
                self._set_job(
                    "check",
                    "done" if result.ok else "failed",
                    Message(verdict, ms=f"{result.error_ms:+d}"),
                )
            finally:
                shutil.rmtree(workdir, ignore_errors=True)
                self._system = None

        self._in_background("check", work)
        return {}

    def process(self, reference: str, body: dict[str, Any]) -> dict[str, Any]:
        with self._lock:
            paths = find_session(self.sessions_dir, reference)
            if self._active() is not None:
                # Frame extraction and transcription would take CPU from the capture.
                raise ApiError(Message("error.processDuringRecording"), HTTPStatus.CONFLICT)
            if read_json(paths.meta).get("status") in ("starting", "recording"):
                raise ApiError(Message("error.stillRecording", id=paths.id), HTTPStatus.CONFLICT)
            running = self._processing.get(paths.id)
            if running is not None and running.poll() is None:
                raise ApiError(Message("error.processing", id=paths.id), HTTPStatus.CONFLICT)

            command = [sys.executable, "-m", "uxrec", "--sessions-dir", str(self.sessions_dir)]
            command += ["process", str(paths.root)]
            if language := (body.get("language") or "").strip():
                command += ["--language", language]
            if not any(os.environ.get(f"{p}_API_KEY") for p in ("OPENAI", "ELEVENLABS")):
                command.append("--no-transcript")
            options: dict[str, Any] = {}
            if sys.platform == "win32":
                options["creationflags"] = subprocess.CREATE_NO_WINDOW
            with (paths.root / "process.log").open("ab") as log:
                self._processing[paths.id] = subprocess.Popen(
                    command,
                    stdin=subprocess.DEVNULL,
                    stdout=log,
                    stderr=subprocess.STDOUT,
                    **options,
                )
        return {"session": paths.id}

    def reveal(self, reference: str) -> dict[str, Any]:
        paths = find_session(self.sessions_dir, reference)
        if sys.platform == "win32":
            os.startfile(paths.root)  # type: ignore[attr-defined]
        else:
            subprocess.Popen(["open" if sys.platform == "darwin" else "xdg-open", str(paths.root)])
        return {}


# --- HTTP -----------------------------------------------------------------------------


def _static(name: str) -> bytes:
    return resources.files("uxrec.ui").joinpath("static", name).read_bytes()


class _Handler(BaseHTTPRequestHandler):
    console: Console
    token: str
    media_cookie: str
    hosts: set[str]
    server_version = f"uxrec/{__version__}"

    def log_message(self, format: str, *args: Any) -> None:  # noqa: A002
        logger.debug("%s - %s", self.address_string(), format % args)

    def _send(
        self,
        status: HTTPStatus,
        body: bytes,
        content_type: str,
        *,
        cookie: bool = False,
        cache: str = "no-store",
    ) -> None:
        self.send_response(status)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", cache)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.send_header("Referrer-Policy", "no-referrer")
        if cookie:
            self.send_header(
                "Set-Cookie", f"{self.media_cookie}; Path=/media/; HttpOnly; SameSite=Strict"
            )
        self.end_headers()
        self.wfile.write(body)

    def _json(self, data: Any, status: HTTPStatus = HTTPStatus.OK) -> None:
        language = self.headers.get("Accept-Language", "").split(",")[0].split("-")[0].lower()
        if language in {"de", "en"}:
            data = localized(data, language)
        self._send(status, json.dumps(data).encode(), "application/json; charset=utf-8")

    def _allowed(self) -> bool:
        if self.headers.get("Host", "") not in self.hosts:
            self._json({"error": "unknown host"}, HTTPStatus.FORBIDDEN)
            return False
        return True

    def _authorized(self) -> bool:
        if not secrets.compare_digest(self.headers.get("X-Uxrec-Token", ""), self.token):
            self._json({"error": "missing or wrong token"}, HTTPStatus.FORBIDDEN)
            return False
        return True

    def do_GET(self) -> None:  # noqa: N802
        if not self._allowed():
            return
        url = urlsplit(self.path)
        if url.path in ("/", "/index.html", "/demo"):
            demo = url.path == "/demo"
            page = _static("index.html").replace(b"{{TOKEN}}", b"" if demo else self.token.encode())
            self._send(HTTPStatus.OK, page, "text/html; charset=utf-8", cookie=not demo)
            return
        if url.path in (
            "/app.js",
            "/i18n.js",
            "/locales/de.json",
            "/locales/en.json",
            "/app.css",
            "/tokens.css",
            "/inter.woff2",
            "/jetbrains-mono.woff2",
            "/demo.js",
            "/participant.html",
            "/alpen.webp",
            "/demo-cover-0.webp",
            "/demo-cover-1.webp",
            "/demo-cover-2.webp",
            "/icons.svg",
            "/favicon.svg",
        ):
            kind = mimetypes.guess_type(url.path)[0] or "application/octet-stream"
            cache = "max-age=300" if url.path.endswith((".svg", ".webp")) else "no-cache"
            self._send(HTTPStatus.OK, _static(url.path[1:]), kind, cache=cache)
            return
        if url.path == "/demo-reise.mp4":
            asset = resources.files("uxrec.ui").joinpath("static", "demo-reise.mp4")
            with resources.as_file(asset) as media:
                self._stream_media(media)
            return
        if url.path.startswith("/media/"):
            self._media(url.path)
            return
        if not url.path.startswith("/api/") or not self._authorized():
            if not url.path.startswith("/api/"):
                self._json({"error": "not found"}, HTTPStatus.NOT_FOUND)
            return
        self._api(lambda: self._read_api(url.path, url.query))

    def do_POST(self) -> None:  # noqa: N802
        if not self._allowed() or not self._authorized():
            return
        length = int(self.headers.get("Content-Length") or 0)
        try:
            body = json.loads(self.rfile.read(length) or b"{}") if length else {}
        except ValueError:
            self._json({"error": "invalid JSON"}, HTTPStatus.BAD_REQUEST)
            return
        self._api(lambda: self._write_api(urlsplit(self.path).path, body))

    def _api(self, call: Any) -> None:
        try:
            self._json(call())
        except ApiError as error:
            self._json({"error": error.args[0]}, error.status)
        except FileNotFoundError:
            self._json({"error": Message("error.notFound")}, HTTPStatus.NOT_FOUND)
        except _REPORTED as error:
            self._json(
                {"error": Message("error.generic", detail=str(error))}, HTTPStatus.BAD_REQUEST
            )
        except Exception as error:
            logger.exception("API call failed")
            self._json(
                {"error": f"{type(error).__name__}: {error}"}, HTTPStatus.INTERNAL_SERVER_ERROR
            )

    def _read_api(self, path: str, query: str) -> Any:
        if path == "/api/state":
            return self.console.view()
        if path == "/api/system":
            return self.console.system(refresh="refresh=1" in query)
        if path == "/api/sessions":
            return self.console.sessions()
        parts = path.strip("/").split("/")
        if len(parts) == 4 and parts[:2] == ["api", "library"]:
            paths = library.session(self.console.library_roots, *parts[2:])
            return library.detail(paths, parts[2])
        raise ApiError("not found", HTTPStatus.NOT_FOUND)

    def _media(self, path: str) -> None:
        cookies = self.headers.get("Cookie", "").split(";")
        if not any(secrets.compare_digest(c.strip(), self.media_cookie) for c in cookies):
            self._json({"error": "missing media cookie"}, HTTPStatus.FORBIDDEN)
            return
        try:
            _, _, source, sid, name = path.split("/", 4)
            paths = library.session(self.console.library_roots, source, sid)
            media = library.media_path(paths, name)
        except (ValueError, OSError):
            self._json({"error": "Medium nicht gefunden"}, HTTPStatus.NOT_FOUND)
            return
        self._stream_media(media)

    def _stream_media(self, media: Path) -> None:
        try:
            file = media.open("rb")
        except OSError:
            self._json({"error": "Medium nicht gefunden"}, HTTPStatus.NOT_FOUND)
            return
        with file:
            size = os.fstat(file.fileno()).st_size
            start, end = 0, size - 1
            requested = self.headers.get("Range")
            if requested:
                match = re.fullmatch(r"bytes=(\d*)-(\d*)", requested)
                if match and (match[1] or match[2]):
                    start = int(match[1]) if match[1] else max(0, size - int(match[2]))
                    if match[1] and match[2]:
                        end = min(end, int(match[2]))
                else:
                    start = size
                if start > end:
                    self.send_response(HTTPStatus.REQUESTED_RANGE_NOT_SATISFIABLE)
                    self.send_header("Content-Range", f"bytes */{size}")
                    self.end_headers()
                    return
            self.send_response(HTTPStatus.PARTIAL_CONTENT if requested else HTTPStatus.OK)
            self.send_header(
                "Content-Type", mimetypes.guess_type(media.name)[0] or "application/octet-stream"
            )
            self.send_header("Accept-Ranges", "bytes")
            self.send_header("Cache-Control", "no-store")
            self.send_header("Cross-Origin-Resource-Policy", "same-origin")
            self.send_header("X-Content-Type-Options", "nosniff")
            remaining = end - start + 1
            self.send_header("Content-Length", str(remaining))
            if requested:
                self.send_header("Content-Range", f"bytes {start}-{end}/{size}")
            self.end_headers()
            file.seek(start)
            try:
                while remaining and (chunk := file.read(min(remaining, 65536))):
                    self.wfile.write(chunk)
                    remaining -= len(chunk)
            except (BrokenPipeError, ConnectionResetError, ConnectionAbortedError):
                pass  # The player sought or the moderator closed the review.

    def _write_api(self, path: str, body: dict[str, Any]) -> Any:
        if path == "/api/start":
            return self.console.start(body)
        if path == "/api/stop":
            return self.console.stop(body.get("session"))
        if path == "/api/check":
            return self.console.check()
        parts = path.strip("/").split("/")
        if len(parts) == 4 and parts[:2] == ["api", "sessions"]:
            if parts[3] == "process":
                return self.console.process(parts[2], body)
            if parts[3] == "reveal":
                return self.console.reveal(parts[2])
        raise ApiError("not found", HTTPStatus.NOT_FOUND)


def make_server(
    sessions_dir: Path, config_path: Path | None, port: int = 8765
) -> tuple[ThreadingHTTPServer, str]:
    """A server on 127.0.0.1 and the console URL, token included."""
    token = secrets.token_urlsafe(24)
    try:
        server = ThreadingHTTPServer(("127.0.0.1", port), _Handler)
    except OSError:
        # The port is taken, e.g. by a second console; any free one will do.
        server = ThreadingHTTPServer(("127.0.0.1", 0), _Handler)
    bound = server.server_address[1]
    address = f"127.0.0.1:{bound}"

    handler = type(
        "Handler",
        (_Handler,),
        {
            "console": Console(sessions_dir, config_path, address),
            "token": token,
            "media_cookie": f"uxrec_media_{bound}={secrets.token_urlsafe(24)}",
            "hosts": {address, f"localhost:{bound}"},
        },
    )
    server.RequestHandlerClass = handler
    server.daemon_threads = True
    return server, f"http://{address}/"
