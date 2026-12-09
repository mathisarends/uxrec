from pathlib import Path

import pytest
from vocalbin import SpeechToText, SpeechToTextError, Transcript

from uxrec.post.transcript import TranscriptionError, Word, session_words, transcript_document
from uxrec.post.vocalbin_stt import (
    VocalbinTranscriber,
    open_transcriber,
    parse_elevenlabs_words,
    parse_openai_words,
)


def test_words_move_from_video_time_to_session_time():
    # video time = t + offset, and the capture started 412 ms after t = 0.
    words = [Word("Weiter", 1.0, 1.4)]

    assert session_words(words, offset_ms=-412) == [
        {"text": "Weiter", "start": 1.0, "end": 1.4, "t": 1412, "t_end": 1812}
    ]


def test_transcript_groups_words_into_segments_at_pauses():
    words = [
        Word("Wo", 1.0, 1.2),
        Word("ist", 1.25, 1.4),
        Word("der", 1.45, 1.6),
        Word("Warenkorb?", 1.65, 2.2),
        Word("Ah,", 5.0, 5.3),
        Word("hier.", 5.4, 5.8),
    ]

    document = transcript_document(words, engine="test", language="de", offset_ms=0)

    assert document["text"] == "Wo ist der Warenkorb? Ah, hier."
    assert [
        (segment["text"], segment["t"], segment["t_end"]) for segment in document["segments"]
    ] == [
        ("Wo ist der Warenkorb?", 1000, 2200),
        ("Ah, hier.", 5000, 5800),
    ]
    assert len(document["words"]) == 6
    assert (document["engine"], document["language"], document["sync_offset_ms"]) == (
        "test",
        "de",
        0,
    )


def test_a_change_of_speaker_starts_a_new_segment():
    words = [Word("Und", 1.0, 1.2, "moderator"), Word("Ja.", 1.3, 1.5, "participant")]

    segments = transcript_document(words, engine="test", language=None, offset_ms=0)["segments"]

    assert [(segment["speaker"], segment["text"]) for segment in segments] == [
        ("moderator", "Und"),
        ("participant", "Ja."),
    ]


def test_openai_word_timestamps_are_read_from_verbose_json():
    raw = {
        "text": "Wo ist der Warenkorb",
        "words": [
            {"word": "Wo", "start": 0.0, "end": 0.32},
            {"word": " ist", "start": 0.32, "end": 0.5},
        ],
    }

    assert parse_openai_words(raw) == [Word("Wo", 0.0, 0.32), Word("ist", 0.32, 0.5)]
    assert parse_openai_words({"text": ""}) == []


def test_elevenlabs_words_skip_spacing_and_audio_events():
    raw = {
        "text": "Wo ist",
        "words": [
            {"text": "Wo", "start": 0.1, "end": 0.3, "type": "word", "speaker_id": "speaker_0"},
            {"text": " ", "start": 0.3, "end": 0.35, "type": "spacing"},
            {"text": "(lacht)", "start": 0.35, "end": 0.9, "type": "audio_event"},
            {"text": "ist", "start": 0.9, "end": 1.1, "type": "word", "speaker_id": "speaker_0"},
        ],
    }

    assert parse_elevenlabs_words(raw) == [
        Word("Wo", 0.1, 0.3, "speaker_0"),
        Word("ist", 0.9, 1.1, "speaker_0"),
    ]


def test_plain_text_response_cannot_give_word_timestamps():
    with pytest.raises(TranscriptionError):
        parse_openai_words("Wo ist der Warenkorb")


class StubSpeechToText(SpeechToText):
    def __init__(self, result: Transcript | Exception) -> None:
        self.result = result
        self.received: list[Path] = []

    async def transcribe(self, audio: bytes | str | Path) -> Transcript:
        self.received.append(Path(audio))
        if isinstance(self.result, Exception):
            raise self.result
        return self.result


async def test_adapter_turns_a_vocalbin_transcript_into_words():
    raw = {"text": "Wo", "words": [{"word": "Wo", "start": 0.0, "end": 0.32}]}
    stt = StubSpeechToText(Transcript(text="Wo", raw=raw))
    transcriber = VocalbinTranscriber(stt, parse_openai_words, engine="vocalbin/openai:whisper-1")

    words = await transcriber.transcribe(Path("chunk-0000.wav"))

    assert words == [Word("Wo", 0.0, 0.32)]
    assert stt.received == [Path("chunk-0000.wav")]
    assert transcriber.engine == "vocalbin/openai:whisper-1"


async def test_adapter_reports_provider_failures_as_transcription_errors():
    failure = SpeechToTextError("quota exceeded", provider="openai")
    transcriber = VocalbinTranscriber(StubSpeechToText(failure), parse_openai_words, engine="x")

    with pytest.raises(TranscriptionError, match="quota exceeded"):
        await transcriber.transcribe(Path("chunk-0000.wav"))


@pytest.mark.parametrize("provider", ["openai", "elevenlabs"])
async def test_missing_api_key_is_explained(provider, monkeypatch):
    monkeypatch.delenv(f"{provider.upper()}_API_KEY", raising=False)

    with pytest.raises(TranscriptionError, match=f"{provider.upper()}_API_KEY is not set"):
        async with open_transcriber(provider):
            pass


async def test_openai_handle_asks_for_word_timestamps(monkeypatch):
    monkeypatch.setenv("OPENAI_API_KEY", "test-key")

    async with open_transcriber("openai", language="de") as transcriber:
        config = transcriber._stt.options

    assert transcriber.engine == "vocalbin/openai:whisper-1"
    assert config.response_format == "verbose_json"
    assert config.timestamp_granularities == ["word"]
    assert config.language == "de"


async def test_unknown_provider_is_rejected():
    with pytest.raises(TranscriptionError, match="unknown transcription provider"):
        async with open_transcriber("acme"):
            pass
