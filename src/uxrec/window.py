"""Putting Chrome in front of the participant.

A window opened by a background process may come up behind the others: Windows
only lets the process that received the last input change the foreground
window. The recorder is such a background process, so it asks explicitly.
"""

from __future__ import annotations

import sys


def bring_to_front(pid: int) -> bool:
    """Make the main window of a process the foreground window.

    Returns whether it is in front afterwards. Only Windows needs this; on other
    systems the function does nothing and reports success.
    """
    if sys.platform != "win32":
        return True

    import ctypes
    from ctypes import wintypes

    user32 = ctypes.WinDLL("user32", use_last_error=True)
    kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)
    enum_callback = ctypes.WINFUNCTYPE(wintypes.BOOL, wintypes.HWND, wintypes.LPARAM)

    user32.EnumWindows.argtypes = [enum_callback, wintypes.LPARAM]
    user32.GetWindowThreadProcessId.argtypes = [wintypes.HWND, ctypes.POINTER(wintypes.DWORD)]
    user32.GetWindowThreadProcessId.restype = wintypes.DWORD
    user32.GetWindow.argtypes = [wintypes.HWND, wintypes.UINT]
    user32.GetWindow.restype = wintypes.HWND
    user32.GetForegroundWindow.restype = wintypes.HWND
    for function in (
        user32.IsWindowVisible,
        user32.IsIconic,
        user32.GetWindowTextLengthW,
        user32.BringWindowToTop,
        user32.SetForegroundWindow,
    ):
        function.argtypes = [wintypes.HWND]
    user32.ShowWindow.argtypes = [wintypes.HWND, ctypes.c_int]
    user32.AttachThreadInput.argtypes = [wintypes.DWORD, wintypes.DWORD, wintypes.BOOL]

    owner, restore = 4, 9
    windows: list[int] = []

    @enum_callback
    def collect(hwnd: int, _: int) -> bool:
        owner_pid = wintypes.DWORD()
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(owner_pid))
        is_main_window = (
            owner_pid.value == pid
            and user32.IsWindowVisible(hwnd)
            and not user32.GetWindow(hwnd, owner)
            and user32.GetWindowTextLengthW(hwnd) > 0
        )
        if is_main_window:
            windows.append(hwnd)
        return True

    user32.EnumWindows(collect, 0)
    if not windows:
        return False
    window = windows[0]
    if user32.IsIconic(window):
        user32.ShowWindow(window, restore)
    if user32.GetForegroundWindow() == window:
        return True

    # Sharing the input state of the thread that owns the foreground window
    # lends this thread its right to hand the foreground on.
    foreground_thread = user32.GetWindowThreadProcessId(user32.GetForegroundWindow(), None)
    this_thread = kernel32.GetCurrentThreadId()
    attached = bool(foreground_thread) and user32.AttachThreadInput(
        this_thread, foreground_thread, True
    )
    try:
        user32.BringWindowToTop(window)
        user32.SetForegroundWindow(window)
    finally:
        if attached:
            user32.AttachThreadInput(this_thread, foreground_thread, False)

    return user32.GetForegroundWindow() == window
