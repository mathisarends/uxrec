"""Use ffmpeg's synthetic inputs to exercise the exact recording and monitor outputs."""

import base64

import pytest

from uxrec.capture import Capture, capture_command


@pytest.mark.integration
@pytest.mark.parametrize(("audio", "peak"), [("sine=frequency=440", -18.1), ("anullsrc", -90)])
async def test_monitor_samples_recorded_audio_and_display(tmp_path, audio, peak):
    output = tmp_path / "recording.mkv"
    command = capture_command(output, platform="win32", mic="test", monitor=True, max_duration_s=3)
    inputs = ["-f", "lavfi", "-i", "testsrc2=size=480x270:rate=30", "-f", "lavfi", "-i", audio]
    command = command[: command.index("-f")] + inputs + command[command.index("-map") :]
    capture = Capture(command, tmp_path / "capture.log", monitor=True)
    await capture.start()
    try:
        await capture.wait_until_recording()
        assert await capture.wait() == 0
    finally:
        await capture.stop()

    assert output.stat().st_size > 0 and capture.frames == 90
    assert capture.preview and base64.b64decode(capture.preview["jpeg"]).startswith(b"\xff\xd8")
    assert capture.audio_at and capture.audio_levels[-1] == pytest.approx(peak, abs=0.1)
