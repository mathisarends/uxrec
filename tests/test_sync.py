from uxrec.post import sync
from uxrec.post.media import GRID, Frame

PIXELS = GRID[0] * GRID[1]
BLACK = (0, 0, 0)
# Magenta after a trip through a video codec.
MARKER = (243, 12, 238)


def frame(time_s, color, covered=1.0):
    marked = round(PIXELS * covered)
    return Frame(time_s, bytes(color) * marked + bytes(BLACK) * (PIXELS - marked))


def test_marker_is_the_first_frame_that_shows_the_flash():
    frames = [frame(0.000, BLACK), frame(0.033, BLACK), frame(0.067, MARKER), frame(0.100, MARKER)]

    assert sync.find_marker(frames) == 0.067


def test_flash_on_one_of_several_displays_is_still_found():
    frames = [frame(0.0, BLACK), frame(0.5, MARKER, covered=0.3)]

    assert sync.find_marker(frames) == 0.5


def test_a_bit_of_magenta_on_screen_is_not_the_marker():
    frames = [frame(0.0, MARKER, covered=0.05), frame(0.5, (200, 60, 60))]

    assert sync.find_marker(frames) is None


def test_offset_maps_session_time_to_video_time(monkeypatch, tmp_path):
    # The capture took 412 ms to start: the flash at t = 1830 is at 1.418 s of video.
    frames = [frame(1.385, BLACK), frame(1.418, MARKER)]
    monkeypatch.setattr(sync, "scan_frames", lambda *args, **kwargs: frames)

    result = sync.synchronize(tmp_path / "recording.mkv", 1830)

    assert result == {
        "method": "marker",
        "marker_t": 1830,
        "marker_video_ms": 1418,
        "offset_ms": -412,
    }


def test_missing_marker_leaves_the_video_unaligned(monkeypatch, tmp_path):
    monkeypatch.setattr(sync, "scan_frames", lambda *args, **kwargs: [frame(0.0, BLACK)])

    assert sync.synchronize(tmp_path / "recording.mkv", 1830)["method"] == "none"
    assert sync.synchronize(tmp_path / "recording.mkv", None) == {"method": "none", "offset_ms": 0}
