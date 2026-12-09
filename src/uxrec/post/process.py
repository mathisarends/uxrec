"""Post-processing of one session folder.

Runs after the session, possibly on another machine: it needs the folder and
ffmpeg, not Chrome. It can be repeated; each run rewrites its outputs.
"""

from __future__ import annotations

import logging
from dataclasses import dataclass
from typing import Any

from uxrec.post.media import MediaError
from uxrec.post.steps import build_steps
from uxrec.post.sync import synchronize
from uxrec.post.transcript import (
    Transcriber,
    Word,
    session_words,
    transcribe_recording,
    transcript_document,
)
from uxrec.recorder import update_meta
from uxrec.session import SessionPaths, read_json, read_jsonl, utc_now_iso, write_json, write_jsonl

logger = logging.getLogger(__name__)


@dataclass(frozen=True, slots=True)
class ProcessResult:
    sync: dict[str, Any]
    words: int
    steps: int
    transcribed: bool


def _stored_words(paths: SessionPaths) -> list[Word] | None:
    if not paths.transcript.is_file():
        return None
    return [
        Word(word["text"], word["start"], word["end"], word.get("speaker"))
        for word in read_json(paths.transcript).get("words", [])
    ]


async def process_session(
    paths: SessionPaths,
    *,
    transcriber: Transcriber | None = None,
    language: str | None = None,
    ffmpeg: str = "ffmpeg",
) -> ProcessResult:
    """Add sync offset, transcript and steps to a session folder.

    Without a ``transcriber`` an existing ``transcript.json`` is reused, so the
    steps can be rebuilt without transcribing again.
    """
    meta = read_json(paths.meta)
    events = list(read_jsonl(paths.events))
    has_recording = paths.recording.is_file()

    if has_recording:
        marker_t = (meta.get("sync") or {}).get("marker_t")
        sync = synchronize(paths.recording, marker_t, ffmpeg=ffmpeg)
    else:
        sync = {"method": "none", "offset_ms": 0}
    offset_ms: int = sync["offset_ms"]

    words = _stored_words(paths)
    transcribed = False
    if transcriber is not None and has_recording and (meta.get("capture") or {}).get("audio", True):
        try:
            words = await transcribe_recording(paths.recording, transcriber, ffmpeg=ffmpeg)
            transcribed = True
        except MediaError as error:
            logger.warning("no transcript: %s", error)
    if words is not None:
        stored = (
            read_json(paths.transcript) if paths.transcript.is_file() and not transcribed else {}
        )
        engine = transcriber.engine if transcribed and transcriber else stored.get("engine", "")
        language = language if transcribed else stored.get("language", language)
        # Written again even when reused: the sync offset may have changed.
        document = transcript_document(words, engine=engine, language=language, offset_ms=offset_ms)
        write_json(paths.transcript, document)

    end_t = meta.get("duration_ms") or max((event["t"] for event in events), default=0)
    steps = build_steps(
        events,
        session_words(words or [], offset_ms),
        end_t=end_t,
        offset_ms=offset_ms if sync["method"] != "none" else None,
        has_screenshot=lambda relative: (paths.root / relative).is_file(),
    )
    write_jsonl(paths.steps, steps)

    update_meta(paths, sync=sync, processed_at=utc_now_iso())
    return ProcessResult(
        sync=sync, words=len(words or []), steps=len(steps), transcribed=transcribed
    )
