"""Think-aloud as text with word-level timestamps.

This module defines what uxrec needs from speech-to-text (:class:`Transcriber`)
and turns its result into ``transcript.json``. It knows no provider; the
implementation lives in :mod:`uxrec.post.vocalbin_stt`.
"""

from __future__ import annotations

import asyncio
import tempfile
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Protocol

from uxrec.post.media import extract_audio, split_wav

_SEGMENT_PAUSE_S = 1.0


class TranscriptionError(Exception):
    """Speech-to-text is not configured or failed."""


@dataclass(frozen=True, slots=True)
class Word:
    text: str
    start: float
    """Seconds from the start of the audio that was transcribed."""
    end: float
    speaker: str | None = None

    def shifted(self, seconds: float) -> Word:
        return Word(self.text, self.start + seconds, self.end + seconds, self.speaker)


class Transcriber(Protocol):
    @property
    def engine(self) -> str:
        """Which provider and model produced the words, for ``transcript.json``."""
        ...

    async def transcribe(self, audio: Path) -> list[Word]:
        """The words spoken in an audio file, with their times in that file."""
        ...


async def transcribe_recording(
    recording: Path,
    transcriber: Transcriber,
    *,
    ffmpeg: str = "ffmpeg",
    chunk_s: float = 300.0,
    concurrency: int = 3,
) -> list[Word]:
    """Transcribe the microphone track; word times are video times in seconds.

    The audio is sent in chunks of a few minutes: providers limit the size of
    one request, and a session can last an hour.
    """
    with tempfile.TemporaryDirectory(prefix="uxrec-audio-") as temporary:
        directory = Path(temporary)
        wav = directory / "audio.wav"
        await asyncio.to_thread(extract_audio, recording, wav, ffmpeg=ffmpeg)
        chunks = await asyncio.to_thread(lambda: list(split_wav(wav, chunk_s, directory)))

        limit = asyncio.Semaphore(concurrency)

        async def transcribe_chunk(start_s: float, chunk: Path) -> list[Word]:
            async with limit:
                words = await transcriber.transcribe(chunk)
            return [word.shifted(start_s) for word in words]

        results = await asyncio.gather(*(transcribe_chunk(*chunk) for chunk in chunks))
    return sorted((word for words in results for word in words), key=lambda word: word.start)


def session_words(words: list[Word], offset_ms: int) -> list[dict[str, Any]]:
    """Words on the session time axis: ``t = video time - offset``."""
    records = []
    for word in words:
        record: dict[str, Any] = {
            "text": word.text,
            "start": round(word.start, 3),
            "end": round(word.end, 3),
            "t": round(word.start * 1000) - offset_ms,
            "t_end": round(word.end * 1000) - offset_ms,
        }
        if word.speaker is not None:
            record["speaker"] = word.speaker
        records.append(record)
    return records


def _segments(words: list[dict[str, Any]]) -> list[dict[str, Any]]:
    """Runs of words without a longer pause or a change of speaker."""
    segments: list[dict[str, Any]] = []
    for word in words:
        last = segments[-1] if segments else None
        continues = (
            last is not None
            and word["start"] - last["end"] < _SEGMENT_PAUSE_S
            and word.get("speaker") == last.get("speaker")
        )
        if last is not None and continues:
            last["text"] += " " + word["text"]
            last["end"], last["t_end"] = word["end"], word["t_end"]
        else:
            segment = {key: word[key] for key in ("start", "end", "t", "t_end", "text")}
            if "speaker" in word:
                segment["speaker"] = word["speaker"]
            segments.append(segment)
    return segments


def transcript_document(
    words: list[Word], *, engine: str, language: str | None, offset_ms: int
) -> dict[str, Any]:
    """``transcript.json``: ``start``/``end`` are video seconds, ``t`` is session time."""
    records = session_words(words, offset_ms)
    return {
        "engine": engine,
        "language": language,
        "sync_offset_ms": offset_ms,
        "text": " ".join(record["text"] for record in records),
        "segments": _segments(records),
        "words": records,
    }
