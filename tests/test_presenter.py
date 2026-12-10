from unittest.mock import AsyncMock, Mock

import pytest

from uxrec import recorder
from uxrec.capture import CaptureError, Region
from uxrec.config import Config
from uxrec.session import SessionPaths
from uxrec.ui import server
from uxrec.ui.display import Monitor

PRIMARY = Monitor(0, 0, 5120, 2160, True, "DISPLAY2")
LEFT = Monitor(-2560, 551, 2560, 1600, False, "DISPLAY1")


@pytest.fixture
def studio(tmp_path, monkeypatch):
    console = server.Console(tmp_path, None, "")
    config = Config(pseudonym="P01", consent_ref="ref", retention_days=30, audio=False)
    monkeypatch.setattr(console, "config", lambda **_: config)
    monkeypatch.setattr(server, "monitors", lambda: [PRIMARY, LEFT])
    monkeypatch.setattr(console, "_in_background", Mock())
    return console, config


@pytest.mark.parametrize("managed", [True, False])
def test_studio_passes_swapped_displays_to_recorder(studio, monkeypatch, managed):
    console, config = studio
    console.window_pid = 42 if managed else None
    actions = Mock()
    paths = SessionPaths(console.sessions_dir / "P01")
    actions.prepare.return_value = paths
    monkeypatch.setattr(server, "move_to_monitor", actions.move)
    monkeypatch.setattr(server.control, "prepare_session", actions.prepare)
    monkeypatch.setattr(server.control, "spawn_recorder", actions.spawn)

    view = console.view()
    assert view["screens"][1]["id"] == LEFT.device
    assert view["managed_window"] is managed
    body = dict(
        consent=config.consent_data_types(),
        record_display=LEFT.device,
        studio_display=PRIMARY.device,
    )
    console.start(body)

    assert (config.display, config.studio_display) == (LEFT.device, PRIMARY.device)
    assert [call[0] for call in actions.mock_calls] == (
        ["move", "prepare", "spawn"] if managed else ["prepare", "spawn"]
    )
    if managed:
        actions.move.assert_called_once_with(42, PRIMARY)


@pytest.mark.parametrize(
    ("source", "target", "message"),
    [
        ("DISPLAY2", "DISPLAY2", "anderen Bildschirm"),
        ("DISPLAY9", "DISPLAY1", "Aufnahmebildschirm"),
        ("DISPLAY2", "DISPLAY9", "Interviewer-Bildschirm"),
        ("DISPLAY1", "DISPLAY2", "Interviewer-Fenster"),
    ],
)
def test_invalid_layout_prevents_session_creation(studio, monkeypatch, source, target, message):
    console, config = studio
    console.window_pid = 42
    monkeypatch.setattr(server, "move_to_monitor", lambda *_: False)
    with pytest.raises(server.ApiError, match=message):
        console.start(
            dict(consent=config.consent_data_types(), record_display=source, studio_display=target)
        )
    assert not list(console.sessions_dir.iterdir())


async def test_selected_monitor_controls_window_and_capture_geometry(tmp_path, monkeypatch):
    config = Config(display=LEFT.device, studio_display=PRIMARY.device, window="kiosk", audio=False)
    session = recorder.Recorder(SessionPaths(tmp_path), config)
    monkeypatch.setattr(recorder, "monitors", lambda: [PRIMARY, LEFT])
    chrome = Mock(pid=73)
    monkeypatch.setattr(recorder, "launch_chrome", AsyncMock(return_value=chrome))
    moved = Mock(return_value=True)
    monkeypatch.setattr(recorder, "move_to_monitor", moved)
    monkeypatch.setattr(recorder, "CdpClient", Mock(return_value=AsyncMock()))

    def command(_path, **kwargs):
        moved.assert_called_once_with(73, LEFT, fullscreen=True)
        assert kwargs["grabber"] == "gdigrab"
        assert kwargs["region"] == Region(-2560, 551, 2560, 1600)
        assert kwargs["monitor"] is True
        return []

    monkeypatch.setattr(recorder, "capture_command", command)
    monkeypatch.setattr(recorder, "Capture", Mock(return_value=AsyncMock()))
    metadata = Mock(side_effect=RuntimeError("end of test"))
    monkeypatch.setattr(recorder, "update_meta", metadata)
    with pytest.raises(RuntimeError, match="end of test"):
        await session._start()
    assert metadata.call_args.kwargs["capture"]["display_label"] == LEFT.label
    monkeypatch.setattr(recorder, "monitors", lambda: [LEFT])
    await session._wait_for_display_change()


async def test_unplugged_selection_never_falls_back_to_primary(tmp_path, monkeypatch):
    config = Config(display=LEFT.device)
    session = recorder.Recorder(SessionPaths(tmp_path), config)
    monkeypatch.setattr(recorder, "monitors", lambda: [PRIMARY])
    launch = AsyncMock()
    monkeypatch.setattr(recorder, "launch_chrome", launch)
    with pytest.raises(CaptureError, match=LEFT.device):
        await session._start()
    launch.assert_not_called()
