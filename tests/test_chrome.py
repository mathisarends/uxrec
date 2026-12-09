from pathlib import Path

import pytest

from uxrec.chrome import ChromeError, chrome_arguments, find_chrome


def test_chrome_runs_with_debugging_port_and_fresh_profile():
    arguments = chrome_arguments(Path("profile"))

    assert "--remote-debugging-port=0" in arguments
    assert "--user-data-dir=profile" in arguments
    assert "--start-maximized" in arguments
    assert arguments[-1] == "about:blank"


def test_chrome_shows_no_automation_infobar():
    arguments = chrome_arguments(Path("profile"))

    assert "--enable-automation" not in arguments
    assert not any(argument.startswith("--headless") for argument in arguments)


@pytest.mark.parametrize(
    ("window", "flag"), [("kiosk", "--kiosk"), ("fullscreen", "--start-fullscreen")]
)
def test_window_mode_selects_the_chrome_flag(window, flag):
    arguments = chrome_arguments(Path("profile"), window=window)

    assert flag in arguments
    assert "--start-maximized" not in arguments


def test_missing_configured_chrome_is_an_error(tmp_path):
    with pytest.raises(ChromeError, match="not found"):
        find_chrome(str(tmp_path / "no-chrome.exe"))
