from pathlib import Path

import pytest

from uxrec.capture import (
    CaptureError,
    Device,
    Region,
    capture_command,
    parse_avfoundation_devices,
    parse_dshow_devices,
)

OUTPUT = Path("recording.mkv")


def inputs(command: list[str]) -> list[str]:
    return [command[index + 1] for index, argument in enumerate(command) if argument == "-i"]


def maps(command: list[str]) -> list[str]:
    return [command[index + 1] for index, argument in enumerate(command) if argument == "-map"]


def option(command: list[str], name: str) -> str:
    return command[command.index(name) + 1]


def test_windows_records_the_display_and_the_microphone_in_one_process():
    command = capture_command(OUTPUT, mic="Microphone (USB Audio)", platform="win32")

    screen, microphone = inputs(command)
    assert screen.startswith("ddagrab=output_idx=0:framerate=30")
    assert microphone == "audio=Microphone (USB Audio)"
    assert maps(command) == ["0:v:0", "1:a:0"]
    assert command[-1] == "recording.mkv"


def test_gdi_grabber_records_the_whole_desktop():
    command = capture_command(OUTPUT, grabber="gdigrab", platform="win32")

    assert inputs(command) == ["desktop"]
    assert option(command, "-f") == "gdigrab"
    assert "-video_size" not in command


def test_recording_without_audio_has_no_audio_input():
    command = capture_command(OUTPUT, mic=None, platform="win32")

    assert len(inputs(command)) == 1
    assert maps(command) == ["0:v:0"]
    assert "-c:a" not in command


def test_webcam_is_an_extra_video_track():
    with_mic = capture_command(OUTPUT, mic="Mic", webcam="Integrated Camera", platform="win32")
    without_mic = capture_command(OUTPUT, mic=None, webcam="Integrated Camera", platform="win32")

    assert maps(with_mic) == ["0:v:0", "1:a:0", "2:v:0"]
    assert maps(without_mic) == ["0:v:0", "1:v:0"]


def test_region_limits_the_capture_to_one_display():
    command = capture_command(
        OUTPUT, grabber="gdigrab", region=Region(0, 0, 3840, 2160), platform="win32"
    )

    assert (option(command, "-offset_x"), option(command, "-offset_y")) == ("0", "0")
    assert option(command, "-video_size") == "3840x2160"
    assert command.index("-video_size") < command.index("desktop")


def test_tall_video_is_scaled_down_and_native_size_is_optional():
    scaled = capture_command(OUTPUT, platform="win32")
    native = capture_command(OUTPUT, video_height=0, platform="win32")

    assert "min(1080,ih)" in scaled[scaled.index("-filter:v:0") + 1]
    assert native[native.index("-filter:v:0") + 1].startswith("crop=")


def test_file_stays_readable_after_a_crash():
    command = capture_command(OUTPUT, platform="win32")

    # Matroska with one-second clusters, flushed as they are written.
    assert command[command.index("-cluster_time_limit") - 1] == "matroska"
    assert command[command.index("-cluster_time_limit") + 1] == "1000"
    assert command[command.index("-flush_packets") + 1] == "1"


def test_capture_is_bounded_in_case_nobody_stops_it():
    command = capture_command(OUTPUT, max_duration_s=7200, platform="win32")

    assert command[command.index("-t") + 1] == "7200"


def test_macos_takes_screen_and_microphone_from_one_input():
    command = capture_command(OUTPUT, mic="default", platform="darwin")

    assert inputs(command) == ["Capture screen 0:default"]
    assert maps(command) == ["0:v:0", "0:a:0"]


def test_linux_records_the_x11_display():
    command = capture_command(
        OUTPUT,
        mic="default",
        platform="linux",
        environ={"DISPLAY": ":0", "XDG_SESSION_TYPE": "x11"},
    )

    assert inputs(command) == [":0", "default"]


def test_linux_wayland_is_rejected_with_a_reason():
    with pytest.raises(CaptureError, match="Wayland"):
        capture_command(
            OUTPUT, platform="linux", environ={"DISPLAY": ":0", "XDG_SESSION_TYPE": "wayland"}
        )


def test_parse_directshow_devices():
    output = """
[in#0 @ 000002164a628ac0] "Integrated Camera" (video)
[in#0 @ 000002164a628ac0]   Alternative name "@device_pnp_xyz"
[in#0 @ 000002164a628ac0] "Mikrofonarray (Intel® Smart Sound Technologie)" (audio)
[in#0 @ 000002164a628ac0]   Alternative name "@device_cm_xyz"
Error opening input file dummy.
"""

    assert parse_dshow_devices(output) == [
        Device("Integrated Camera", "video"),
        Device("Mikrofonarray (Intel® Smart Sound Technologie)", "audio"),
    ]


def test_parse_avfoundation_devices():
    output = """
[AVFoundation indev @ 0x7f8] AVFoundation video devices:
[AVFoundation indev @ 0x7f8] [0] FaceTime HD Camera
[AVFoundation indev @ 0x7f8] [1] Capture screen 0
[AVFoundation indev @ 0x7f8] AVFoundation audio devices:
[AVFoundation indev @ 0x7f8] [0] MacBook Pro Microphone
"""

    assert parse_avfoundation_devices(output) == [
        Device("FaceTime HD Camera", "video"),
        Device("Capture screen 0", "video"),
        Device("MacBook Pro Microphone", "audio"),
    ]
