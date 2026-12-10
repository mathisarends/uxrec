"""The console window: an app window of its own, on the display that is not recorded.

The console runs in a separate Chrome instance with its own profile and without
a debugging port. The session's Chrome is attached through CDP and records every
tab, so the console must never be a tab in it.
"""

from __future__ import annotations

import subprocess
import sys
import tempfile
import time
from collections.abc import Iterator
from contextlib import contextmanager
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from uxrec.chrome import find_chrome


@dataclass(frozen=True, slots=True)
class Monitor:
    """A display, in physical pixels of the virtual desktop."""

    x: int
    y: int
    width: int
    height: int
    primary: bool
    device: str

    @property
    def label(self) -> str:
        return "Bildschirm " + self.device.removeprefix("DISPLAY")


@contextmanager
def _physical_pixels(user32: Any) -> Iterator[None]:
    # Window placement and ffmpeg's desktop offsets must use the same coordinates
    # even when the two monitors have different Windows scaling settings.
    previous = user32.SetThreadDpiAwarenessContext(-4)
    try:
        yield
    finally:
        if previous:
            user32.SetThreadDpiAwarenessContext(previous)


def monitors() -> list[Monitor]:
    """All displays. Only Windows is supported; elsewhere the list is empty."""
    if sys.platform != "win32":
        return []
    import ctypes
    from ctypes import wintypes

    user32 = _user32()

    class MonitorInfo(ctypes.Structure):
        _fields_ = [
            ("cbSize", wintypes.DWORD),
            ("rcMonitor", wintypes.RECT),
            ("rcWork", wintypes.RECT),
            ("dwFlags", wintypes.DWORD),
            ("szDevice", wintypes.WCHAR * 32),
        ]

    found: list[Monitor] = []
    callback_type = ctypes.WINFUNCTYPE(
        wintypes.BOOL,
        wintypes.HMONITOR,
        wintypes.HDC,
        ctypes.POINTER(wintypes.RECT),
        wintypes.LPARAM,
    )
    user32.EnumDisplayMonitors.argtypes = [
        wintypes.HDC,
        ctypes.POINTER(wintypes.RECT),
        callback_type,
        wintypes.LPARAM,
    ]
    user32.GetMonitorInfoW.argtypes = [wintypes.HMONITOR, ctypes.POINTER(MonitorInfo)]

    def collect(handle: int, _hdc: int, _rect: object, _data: int) -> bool:
        info = MonitorInfo()
        info.cbSize = ctypes.sizeof(MonitorInfo)
        if user32.GetMonitorInfoW(handle, ctypes.byref(info)):
            bounds = info.rcMonitor
            found.append(
                Monitor(
                    bounds.left,
                    bounds.top,
                    bounds.right - bounds.left,
                    bounds.bottom - bounds.top,
                    bool(info.dwFlags & 1),
                    info.szDevice.rsplit("\\", 1)[-1],
                )
            )
        return True

    with _physical_pixels(user32):
        user32.EnumDisplayMonitors(None, None, callback_type(collect), 0)
    return sorted(found, key=lambda screen: (not screen.primary, screen.device))


def console_monitor(displays: list[Monitor]) -> Monitor | None:
    """Where the console goes: the first display that is not the primary one."""
    return next((monitor for monitor in displays if not monitor.primary), None)


def _user32() -> Any:
    """A private handle on user32, so argument types set here stay local."""
    import ctypes
    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    # Physical pixels; otherwise a scaled display reports logical ones.
    user32.SetThreadDpiAwarenessContext.argtypes = [wintypes.HANDLE]
    user32.SetThreadDpiAwarenessContext.restype = wintypes.HANDLE
    user32.MonitorFromWindow.argtypes = [wintypes.HWND, wintypes.DWORD]
    user32.MonitorFromWindow.restype = wintypes.HMONITOR
    user32.MonitorFromPoint.argtypes = [wintypes.POINT, wintypes.DWORD]
    user32.MonitorFromPoint.restype = wintypes.HMONITOR
    user32.GetWindow.argtypes = [wintypes.HWND, wintypes.UINT]
    user32.GetWindow.restype = wintypes.HWND
    user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    user32.IsWindowVisible.argtypes = [wintypes.HWND]
    user32.GetWindowTextLengthW.argtypes = [wintypes.HWND]
    user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
    user32.MoveWindow.argtypes = [
        wintypes.HWND,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        ctypes.c_int,
        wintypes.BOOL,
    ]
    return user32


def _main_window(pid: int) -> int | None:
    import ctypes
    from ctypes import wintypes

    user32 = _user32()
    callback_type = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)
    user32.EnumWindows.argtypes = [callback_type, wintypes.LPARAM]
    windows: list[int] = []

    def collect(hwnd: int, _: int) -> bool:
        owner = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(owner))
        if (
            owner.value == pid
            and user32.IsWindowVisible(hwnd)
            and not user32.GetWindow(hwnd, 4)  # GW_OWNER excludes owned dialogs
            and user32.GetWindowTextLengthW(hwnd)
        ):
            windows.append(hwnd)
        return True

    user32.EnumWindows(callback_type(collect), 0)
    return windows[0] if windows else None


def move_to_monitor(
    pid: int, monitor: Monitor, *, fullscreen: bool = False, timeout_s: float = 10.0
) -> bool:
    """Put the process's window on a display and maximize it there."""
    from ctypes import wintypes

    user32 = _user32()
    deadline = time.monotonic() + timeout_s
    while time.monotonic() < deadline:
        if (hwnd := _main_window(pid)) is not None:
            restore, maximize = 9, 3
            with _physical_pixels(user32):
                pad = 0 if fullscreen else 32
                user32.ShowWindow(hwnd, restore)
                moved = user32.MoveWindow(
                    hwnd,
                    monitor.x + pad,
                    monitor.y + pad,
                    monitor.width - 2 * pad,
                    monitor.height - 2 * pad,
                    True,
                )
                if not fullscreen:
                    user32.ShowWindow(hwnd, maximize)
                center = wintypes.POINT(
                    monitor.x + monitor.width // 2, monitor.y + monitor.height // 2
                )
                target = user32.MonitorFromPoint(center, 0)
                return bool(moved and target and user32.MonitorFromWindow(hwnd, 0) == target)
        time.sleep(0.1)
    return False


def open_console_window(url: str, chrome: str | None = None) -> subprocess.Popen[bytes]:
    """Open ``url`` as an app window, on the second display when there is one."""
    profile = Path(tempfile.gettempdir()) / "uxrec-console-profile"
    command = [
        find_chrome(chrome),
        f"--app={url}",
        f"--user-data-dir={profile}",
        "--no-first-run",
        "--no-default-browser-check",
        "--disable-search-engine-choice-screen",
        "--hide-crash-restore-bubble",
        "--window-size=1440,900",
    ]
    target = console_monitor(monitors())
    if target is not None:
        center_x, center_y = target.x + target.width // 2, target.y + target.height // 2
        command.append(f"--window-position={center_x - 720},{center_y - 450}")
    process = subprocess.Popen(
        command, stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL
    )
    if target is not None and sys.platform == "win32":
        move_to_monitor(process.pid, target)
    return process
