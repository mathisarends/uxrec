"""Post-processing against a synthetic recording made with ffmpeg."""

import subprocess
from datetime import datetime
from pathlib import Path

import pytest

from uxrec.config import Config
from uxrec.post.media import extract_audio, scan_frames, split_wav
from uxrec.post.process import process_session
from uxrec.post.sync import find_marker
from uxrec.post.transcript import Word, transcribe_recording
from uxrec.recorder import new_session_meta, update_meta
from uxrec.session import JsonlWriter, create_session, read_json, read_jsonl, write_json

pytestmark = pytest.mark.integration

FRAME_S = 1 / 30


def make_recording(path: Path) -> None:
    """Four seconds of black with a magenta flash from 1.0 s to 1.3 s, and a tone."""
    flash = "drawbox=enable='between(t,1,1.3)':x=0:y=0:w=iw:h=ih:color=magenta:t=fill"
    subprocess.run(
        [
            "ffmpeg", "-hide_banner", "-loglevel", "error", "-y",
            "-f", "lavfi", "-i", f"color=c=black:s=320x180:r=30:d=4,{flash}",
            "-f", "lavfi", "-i", "sine=frequency=440:duration=4",
            "-c:v", "libx264", "-pix_fmt", "yuv420p", "-c:a", "aac",
            "-f", "matroska", str(path),
        ],
        check=True,
    )  # fmt: skip


class OneWordPerChunk:
    """Says "word" half a second into every chunk it is given."""

    engine = "fake"

    def __init__(self) -> None:
        self.chunks: list[str] = []

    async def transcribe(self, audio: Path) -> list[Word]:
        self.chunks.append(audio.name)
        return [Word("word", 0.5, 0.8)]


@pytest.fixture
def session(tmp_path):
    config = Config(pseudonym="P07", consent_ref="CF-12", retention_days=90)
    paths = create_session(tmp_path, "P07", datetime(2026, 12, 9, 14, 30, 12))
    write_json(paths.meta, new_session_meta(paths, config))
    # The flash at 1.0 s of video happened at t = 1400: the capture started 400 ms late.
    update_meta(
        paths,
        status="finished",
        duration_ms=4400,
        capture={"audio": True},
        sync={"marker_t": 1400},
    )
    make_recording(paths.recording)
    events = JsonlWriter(paths.events)
    events.write({"id": 1, "t": 1400, "type": "sync_marker", "tab": "T1"})
    events.write(
        {"id": 2, "t": 3000, "type": "click", "x": 10, "y": 20, "button": "left", "tab": "T1"}
    )
    events.close()
    return paths


def test_frames_come_with_their_video_time(session):
    frames = scan_frames(session.recording)

    assert len(frames) == 120
    assert frames[0].time_s == 0.0
    assert frames[30].time_s == pytest.approx(1.0, abs=0.002)


def test_marker_is_found_within_one_frame(session):
    marker = find_marker(scan_frames(session.recording))

    assert marker == pytest.approx(1.0, abs=FRAME_S)


def test_audio_is_cut_into_chunks_at_exact_times(session, tmp_path):
    wav = tmp_path / "audio.wav"
    extract_audio(session.recording, wav)

    chunks = list(split_wav(wav, 1.5, tmp_path))

    assert [start for start, _ in chunks] == [0.0, 1.5, 3.0]
    assert all(chunk.is_file() for _, chunk in chunks)


async def test_chunk_times_are_shifted_back_to_video_time(session):
    transcriber = OneWordPerChunk()

    words = await transcribe_recording(session.recording, transcriber, chunk_s=1.5)

    assert [word.start for word in words] == [0.5, 2.0, 3.5]
    assert sorted(transcriber.chunks) == ["chunk-0000.wav", "chunk-0001.wav", "chunk-0002.wav"]


async def test_process_adds_sync_transcript_and_steps(session):
    result = await process_session(session, transcriber=OneWordPerChunk(), language="de")

    sync = read_json(session.meta)["sync"]
    assert sync["method"] == "marker"
    assert sync["offset_ms"] == pytest.approx(-400, abs=34)
    offset = sync["offset_ms"]

    transcript = read_json(session.transcript)
    assert (transcript["engine"], transcript["language"]) == ("fake", "de")
    # One chunk covers the four seconds; its word at 0.5 s of video is at t = 500 - offset.
    assert [word["t"] for word in transcript["words"]] == [500 - offset]

    click, done = read_jsonl(session.steps)
    assert click["action"] == {"type": "click", "x": 10, "y": 20}
    assert click["video_t"] == pytest.approx(2.6, abs=0.034)
    assert click["speech"] == "word"
    assert done["action"] == {"type": "done"} and done["t"] == 4400
    assert (result.words, result.steps, result.transcribed) == (1, 2, True)


async def test_process_without_transcriber_reuses_the_transcript(session):
    await process_session(session, transcriber=OneWordPerChunk(), language="de")

    result = await process_session(session)

    assert (result.words, result.transcribed) == (1, False)
    assert read_json(session.transcript)["engine"] == "fake"
    assert read_jsonl(session.steps).__next__()["speech"] == "word"


async def test_process_without_recording_still_builds_steps(session):
    session.recording.unlink()

    result = await process_session(session, transcriber=OneWordPerChunk())

    assert result.sync == {"method": "none", "offset_ms": 0}
    click, _ = read_jsonl(session.steps)
    assert click["video_t"] is None
    assert not session.transcript.exists()
