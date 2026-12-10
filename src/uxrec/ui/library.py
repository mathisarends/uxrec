"""Read recorded sessions in place, including a mounted SeaweedFS archive."""

from __future__ import annotations

import re
from pathlib import Path
from typing import Any
from urllib.parse import quote

from uxrec.session import SessionPaths, read_jsonl
from uxrec.ui.state import describe_event, session_summary

_SHOT = re.compile(r"screenshots/\d+\.(png|jpe?g|webp)")


def inside(root: Path, relative: str) -> Path:
    path = (root / relative).resolve()
    if not path.is_relative_to(root.resolve()) or not path.is_file():
        raise FileNotFoundError(relative)
    return path


def session(roots: dict[str, Path], source: str, sid: str) -> SessionPaths:
    if source not in roots or not re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9_-]*", sid):
        raise FileNotFoundError(sid)
    root = roots[source]
    return SessionPaths(inside(root, f"{sid}/session.json").parent)


def media_path(paths: SessionPaths, name: str) -> Path:
    if name == "cover":
        images = (f"screenshots/{p.name}" for p in paths.screenshots.iterdir())
        name = min(
            (n for n in images if _SHOT.fullmatch(n)), key=lambda n: int(Path(n).stem), default=""
        )
    if name != "recording.mkv" and not _SHOT.fullmatch(name):
        raise FileNotFoundError(name)
    return inside(paths.root, name)


def detail(paths: SessionPaths, source: str) -> dict[str, Any]:
    summary = session_summary(paths)
    if summary is None:
        raise FileNotFoundError(paths.id)
    prefix = f"/media/{source}/{quote(paths.id)}/"
    summary.update(source=source, video=None, timeline=[])
    if summary["status"] in ("starting", "recording"):
        return summary
    if paths.recording.is_file():
        summary["video"] = prefix + "recording.mkv"
    processed = paths.steps.is_file() and paths.steps.stat().st_size > 0
    timeline = []
    for event in read_jsonl(paths.steps if processed else paths.events):
        kind = (event.get("action") or {}).get("type") if processed else event.get("type")
        if kind in ("pointer", "focus", "resize", "sync_marker"):
            continue
        image = event.get("screenshot")
        if not isinstance(image, str) or not _SHOT.fullmatch(image):
            image = None
        timeline.append(
            {
                "t": event.get("t", 0),
                "video_t": event.get("video_t"),
                "type": kind,
                "text": describe_event({**event, "type": kind}),
                "image": prefix + image if image and (paths.root / image).is_file() else None,
            }
        )
    return {**summary, "timeline": timeline}
