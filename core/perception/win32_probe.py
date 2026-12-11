"""
core/perception/win32_probe.py — Read-only Windows desktop, cursor, DPI, and
active-window inspection using ctypes + psutil.

Never terminates or manipulates processes. Gracefully degrades on failure.
"""
from __future__ import annotations

import ctypes
import ctypes.wintypes as wt
import platform
from typing import List, Optional, Tuple

from core.perception.models import MonitorInfo, WindowInfo


def _is_windows() -> bool:
    return platform.system().lower() == "windows"


def get_cursor_position() -> Optional[Tuple[int, int]]:
    """Return global (x, y) cursor coordinates, or None if unavailable."""
    if not _is_windows():
        return None
    try:
        pt = wt.POINT()
        if ctypes.windll.user32.GetCursorPos(ctypes.byref(pt)):
            return int(pt.x), int(pt.y)
    except Exception:
        pass
    return None


def get_dpi_scale(hwnd: int = 0) -> float:
    """Return DPI scale factor (e.g. 1.0, 1.25, 1.5) for `hwnd` or system."""
    if not _is_windows():
        return 1.0
    try:
        user32 = ctypes.windll.user32
        if hwnd and hasattr(user32, "GetDpiForWindow"):
            dpi = int(user32.GetDpiForWindow(hwnd))
            if dpi > 0:
                return round(dpi / 96.0, 3)
        if hasattr(user32, "GetDpiForSystem"):
            dpi = int(user32.GetDpiForSystem())
            if dpi > 0:
                return round(dpi / 96.0, 3)
    except Exception:
        pass
    return 1.0


def get_active_window() -> Optional[WindowInfo]:
    """Read-only inspection of the current foreground window."""
    if not _is_windows():
        return None
    try:
        user32 = ctypes.windll.user32
        hwnd = int(user32.GetForegroundWindow() or 0)
        if not hwnd:
            return None

        length = int(user32.GetWindowTextLengthW(hwnd) or 0)
        buf = ctypes.create_unicode_buffer(max(1, length + 1))
        user32.GetWindowTextW(hwnd, buf, len(buf))
        title = buf.value or ""

        rect = wt.RECT()
        if not user32.GetWindowRect(hwnd, ctypes.byref(rect)):
            return WindowInfo(hwnd=hwnd, title=title, is_foreground=True)

        pid_val = wt.DWORD(0)
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid_val))
        pid = int(pid_val.value) if pid_val.value else None
        proc_name = ""
        if pid:
            try:
                import psutil
                proc_name = psutil.Process(pid).name()
            except Exception:
                proc_name = ""

        return WindowInfo(
            hwnd=hwnd,
            title=title,
            left=int(rect.left),
            top=int(rect.top),
            right=int(rect.right),
            bottom=int(rect.bottom),
            is_foreground=True,
            pid=pid,
            process_name=proc_name,
        )
    except Exception:
        return None


def find_monitor_for_point(
    x: int,
    y: int,
    monitors: List[MonitorInfo],
) -> Optional[MonitorInfo]:
    """Return the monitor containing global point (x, y), handling negative coords."""
    for m in monitors:
        if m.contains(x, y):
            return m
    if not monitors:
        return None
    # Nearest monitor fallback if cursor is slightly outside reported rects
    def _dist(m: MonitorInfo) -> float:
        cx = max(m.left, min(x, m.right - 1))
        cy = max(m.top, min(y, m.bottom - 1))
        return (x - cx) ** 2 + (y - cy) ** 2

    return min(monitors, key=_dist)
