"""Minimal Win32 window helpers (no pywin32 dependency)."""

from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import os

user32 = ctypes.WinDLL("user32", use_last_error=True)
kernel32 = ctypes.WinDLL("kernel32", use_last_error=True)

PROCESS_QUERY_LIMITED_INFORMATION = 0x1000
SW_RESTORE = 9
SW_SHOWNOACTIVATE = 4


class RECT(ctypes.Structure):
    _fields_ = [("left", wt.LONG), ("top", wt.LONG), ("right", wt.LONG), ("bottom", wt.LONG)]


class POINT(ctypes.Structure):
    _fields_ = [("x", wt.LONG), ("y", wt.LONG)]


def _process_name(pid: int) -> str:
    handle = kernel32.OpenProcess(PROCESS_QUERY_LIMITED_INFORMATION, False, pid)
    if not handle:
        return ""
    try:
        size = wt.DWORD(1024)
        buf = ctypes.create_unicode_buffer(size.value)
        if kernel32.QueryFullProcessImageNameW(handle, 0, buf, ctypes.byref(size)):
            return os.path.basename(buf.value)
        return ""
    finally:
        kernel32.CloseHandle(handle)


def iter_windows():
    """Yield (hwnd, pid, title, process_name) for every top-level window."""
    found = []

    @ctypes.WINFUNCTYPE(wt.BOOL, wt.HWND, wt.LPARAM)
    def callback(hwnd, _lparam):
        length = user32.GetWindowTextLengthW(hwnd)
        if length:
            buf = ctypes.create_unicode_buffer(length + 1)
            user32.GetWindowTextW(hwnd, buf, length + 1)
            if user32.IsWindowVisible(hwnd):
                pid = wt.DWORD()
                user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
                found.append((hwnd, pid.value, buf.value, _process_name(pid.value)))
        return True

    user32.EnumWindows(callback, 0)
    return found


def find_by_process(process_name: str):
    target = process_name.casefold()
    candidates = [w for w in iter_windows() if w[3].casefold() == target]
    if not candidates:
        return None
    # Prefer the largest visible window; launchers spawn tiny helper windows.
    return max(candidates, key=lambda w: client_size(w[0])[0] * client_size(w[0])[1])


def find_by_title(fragment: str):
    target = fragment.casefold()
    for hwnd, pid, title, proc in iter_windows():
        if target in title.casefold():
            return (hwnd, pid, title, proc)
    return None


def client_rect(hwnd) -> RECT:
    rect = RECT()
    user32.GetClientRect(hwnd, ctypes.byref(rect))
    return rect


def client_size(hwnd) -> tuple[int, int]:
    try:
        rect = client_rect(hwnd)
        return (rect.right - rect.left, rect.bottom - rect.top)
    except Exception:
        return (0, 0)


def client_screen_rect(hwnd) -> tuple[int, int, int, int]:
    """Return (left, top, width, height) of the client area in screen coords."""
    rect = client_rect(hwnd)
    origin = POINT(0, 0)
    user32.ClientToScreen(hwnd, ctypes.byref(origin))
    return (origin.x, origin.y, rect.right - rect.left, rect.bottom - rect.top)


def move_window(hwnd, x: int, y: int, width: int, height: int) -> None:
    user32.ShowWindow(hwnd, SW_SHOWNOACTIVATE)
    user32.SetWindowPos(hwnd, 0, x, y, width, height, 0x0004 | 0x0010)  # NOZORDER|NOACTIVATE


def foreground_is(hwnd) -> bool:
    return user32.GetForegroundWindow() == hwnd
