"""The session folder: one self-contained directory per recorded session.

```
sessions/<session-id>/
  session.json     metadata
  recording.mkv    screen + microphone (+ webcam track if enabled)
  events.jsonl     one browser event per line
  network.jsonl    one request per line, metadata only
  screenshots/     one image per significant action, named by event id
  transcript.json  added by post-processing
  steps.jsonl      added by post-processing
```
"""

from __future__ import annotations

import json
import os
import re
import shutil
from collections.abc import Iterator
from dataclasses import dataclass
from datetime import UTC, date, datetime, timedelta
from pathlib import Path
from typing import IO, Any

SCHEMA_VERSION = 1

_PSEUDONYM = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,31}")


class SessionError(Exception):
    """A session folder is missing, ambiguous or not usable."""


@dataclass(frozen=True, slots=True)
class SessionPaths:
    """File locations inside one session folder."""

    root: Path

    @property
    def id(self) -> str:
        return self.root.name

    @property
    def meta(self) -> Path:
        return self.root / "session.json"

    @property
    def recording(self) -> Path:
        return self.root / "recording.mkv"

    @property
    def events(self) -> Path:
        return self.root / "events.jsonl"

    @property
    def network(self) -> Path:
        return self.root / "network.jsonl"

    @property
    def screenshots(self) -> Path:
        return self.root / "screenshots"

    @property
    def transcript(self) -> Path:
        return self.root / "transcript.json"

    @property
    def steps(self) -> Path:
        return self.root / "steps.jsonl"

    @property
    def recorder_log(self) -> Path:
        return self.root / "recorder.log"

    @property
    def capture_log(self) -> Path:
        return self.root / "capture.log"

    def screenshot(self, event_id: int, extension: str) -> Path:
        return self.screenshots / f"{event_id}.{extension}"

    def relative(self, path: Path) -> str:
        """A path inside the folder, as written into records (always ``/``)."""
        return path.relative_to(self.root).as_posix()


def validate_pseudonym(pseudonym: str) -> str:
    """Participants appear under a pseudonym; it also names the folder."""
    if not _PSEUDONYM.fullmatch(pseudonym):
        raise SessionError(
            f"invalid pseudonym {pseudonym!r}: use up to 32 letters, digits, '-' or '_'"
        )
    return pseudonym


def new_session_id(pseudonym: str, now: datetime | None = None) -> str:
    now = now or datetime.now()
    return f"{now:%Y%m%d-%H%M%S}-{validate_pseudonym(pseudonym)}"


def create_session(sessions_dir: Path, pseudonym: str, now: datetime | None = None) -> SessionPaths:
    paths = SessionPaths(sessions_dir / new_session_id(pseudonym, now))
    try:
        paths.root.mkdir(parents=True, exist_ok=False)
    except FileExistsError as error:
        raise SessionError(f"session folder already exists: {paths.root}") from error
    paths.screenshots.mkdir()
    return paths


def utc_now_iso() -> str:
    return datetime.now(UTC).isoformat(timespec="milliseconds").replace("+00:00", "Z")


def retention(days: int, started: date | None = None) -> dict[str, Any]:
    """The retention block of ``session.json``; the last day the session may be kept."""
    started = started or date.today()
    return {"days": days, "delete_after": (started + timedelta(days=days)).isoformat()}


# --- JSON and JSONL -------------------------------------------------------------------


def write_json(path: Path, data: Any) -> None:
    """Replace a JSON file atomically, so a crash never leaves it half-written."""
    temporary = path.with_name(path.name + ".tmp")
    temporary.write_text(json.dumps(data, ensure_ascii=False, indent=2) + "\n", encoding="utf-8")
    os.replace(temporary, path)


def read_json(path: Path) -> Any:
    return json.loads(path.read_text(encoding="utf-8"))


class JsonlWriter:
    """Appends one JSON object per line and flushes each line.

    A crashed recorder therefore loses at most the line it was writing.
    """

    def __init__(self, path: Path) -> None:
        self.path = path
        self.count = 0
        self._file: IO[str] | None = path.open("a", encoding="utf-8", newline="\n")

    def write(self, record: dict[str, Any]) -> None:
        if self._file is None:
            raise ValueError(f"{self.path.name} is closed")
        self._file.write(json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n")
        self._file.flush()
        self.count += 1

    def close(self) -> None:
        if self._file is not None:
            self._file.close()
            self._file = None


def read_jsonl(path: Path) -> Iterator[dict[str, Any]]:
    """Yield the records of a JSONL file.

    A truncated last line, as left behind by a crash, is skipped.
    """
    if not path.exists():
        return
    with path.open(encoding="utf-8") as file:
        for line in file:
            line = line.strip()
            if not line:
                continue
            try:
                yield json.loads(line)
            except json.JSONDecodeError:
                continue


def write_jsonl(path: Path, records: list[dict[str, Any]]) -> None:
    temporary = path.with_name(path.name + ".tmp")
    with temporary.open("w", encoding="utf-8", newline="\n") as file:
        for record in records:
            file.write(json.dumps(record, ensure_ascii=False, separators=(",", ":")) + "\n")
    os.replace(temporary, path)


# --- Finding and removing sessions ----------------------------------------------------


def list_sessions(sessions_dir: Path) -> list[SessionPaths]:
    """All session folders, oldest first."""
    if not sessions_dir.is_dir():
        return []
    folders = (entry for entry in sessions_dir.iterdir() if (entry / "session.json").is_file())
    return [SessionPaths(folder) for folder in sorted(folders)]


def find_session(sessions_dir: Path, reference: str) -> SessionPaths:
    """Resolve a session by path, by id, by unique id fragment or as ``latest``."""
    as_path = Path(reference)
    if (as_path / "session.json").is_file():
        return SessionPaths(as_path.resolve())

    sessions = list_sessions(sessions_dir)
    if reference == "latest":
        if not sessions:
            raise SessionError(f"no sessions in {sessions_dir}")
        return sessions[-1]

    matches = [session for session in sessions if session.id == reference]
    if not matches:
        matches = [session for session in sessions if reference in session.id]
    if not matches:
        raise SessionError(f"no session matches {reference!r} in {sessions_dir}")
    if len(matches) > 1:
        names = ", ".join(session.id for session in matches)
        raise SessionError(f"{reference!r} matches several sessions: {names}")
    return matches[0]


def is_expired(meta: dict[str, Any], today: date | None = None) -> bool:
    delete_after = (meta.get("retention") or {}).get("delete_after")
    if not delete_after:
        return False
    return (today or date.today()) > date.fromisoformat(delete_after)


def delete_session(paths: SessionPaths) -> None:
    """Remove a session completely."""
    if not paths.meta.is_file():
        raise SessionError(f"not a session folder: {paths.root}")
    shutil.rmtree(paths.root)
