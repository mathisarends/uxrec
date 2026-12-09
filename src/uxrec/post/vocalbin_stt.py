"""Speech-to-text through vocalbin.

The only module that knows vocalbin and its providers. vocalbin gives every
provider the same handle; what differs is how a provider is asked for word
timestamps and where its raw response keeps them.
"""

from __future__ import annotations

from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

from pydantic import ValidationError
from vocalbin import SpeechToText, VocalbinError

from uxrec.post.transcript import TranscriptionError, Word

PROVIDERS = ("openai", "elevenlabs")

RawTranscript = dict[str, Any] | str


def parse_openai_words(raw: RawTranscript) -> list[Word]:
    """Words of an OpenAI ``verbose_json`` response with word granularity."""
    if not isinstance(raw, dict):
        raise TranscriptionError("OpenAI returned plain text instead of word timestamps")
    return [
        Word(text=item["word"].strip(), start=float(item["start"]), end=float(item["end"]))
        for item in raw.get("words") or []
        if item.get("word", "").strip()
    ]


def parse_elevenlabs_words(raw: RawTranscript) -> list[Word]:
    """Words of an ElevenLabs Scribe response; spacing and audio events are skipped."""
    if not isinstance(raw, dict):
        raise TranscriptionError("ElevenLabs returned no word timestamps")
    return [
        Word(
            text=item["text"].strip(),
            start=float(item["start"]),
            end=float(item["end"]),
            speaker=item.get("speaker_id"),
        )
        for item in raw.get("words") or []
        if item.get("type", "word") == "word" and item.get("text", "").strip()
    ]


class VocalbinTranscriber:
    """A vocalbin speech-to-text handle as a uxrec ``Transcriber``."""

    def __init__(
        self, stt: SpeechToText, parse: Callable[[RawTranscript], list[Word]], engine: str
    ) -> None:
        self._stt = stt
        self._parse = parse
        self._engine = engine

    @property
    def engine(self) -> str:
        return self._engine

    async def transcribe(self, audio: Path) -> list[Word]:
        try:
            transcript = await self._stt.transcribe(audio)
        except VocalbinError as error:
            raise TranscriptionError(f"{self._engine}: {error}") from error
        return self._parse(transcript.raw)


@asynccontextmanager
async def open_transcriber(
    provider: str, *, model: str | None = None, language: str | None = None
) -> AsyncIterator[VocalbinTranscriber]:
    """A transcriber for one provider. The API key comes from the environment."""
    try:
        if provider == "openai":
            from vocalbin.openai import Client, SpeechToTextFormat, TimestampGranularity

            # Of OpenAI's transcription models only whisper-1 returns word timestamps.
            model = model or "whisper-1"
            client = Client()
            stt: SpeechToText = client.stt(
                model=model,
                response_format=SpeechToTextFormat.VERBOSE_JSON,
                timestamp_granularities=[TimestampGranularity.WORD],
                language=language,
            )
            parse = parse_openai_words
        elif provider == "elevenlabs":
            from vocalbin.elevenlabs import Client as ElevenLabsClient

            model = model or "scribe_v2"
            client = ElevenLabsClient()
            stt = client.stt(model=model, language_code=language)
            parse = parse_elevenlabs_words
        else:
            raise TranscriptionError(
                f"unknown transcription provider {provider!r}; choose from {', '.join(PROVIDERS)}"
            )
    except ValidationError as error:
        missing_key = any(item["loc"] == ("api_key",) for item in error.errors())
        if missing_key:
            raise TranscriptionError(
                f"{provider.upper()}_API_KEY is not set; "
                "set it or skip transcription with --no-transcript"
            ) from error
        raise TranscriptionError(f"invalid {provider} transcription options: {error}") from error

    async with client:
        yield VocalbinTranscriber(stt, parse, engine=f"vocalbin/{provider}:{model}")
