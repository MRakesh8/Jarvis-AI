"""
core/context_monitor.py — Continuous 3-Layer Desktop Context Monitor (Part 8).

Layer 1: Lightweight foreground-window polling (title + process, no screenshot).
         Runs every 500 ms on a background thread. Costs one Win32 API call.
Layer 2: Change detection. When the foreground window changes, records the event
         and optionally triggers a Level-2 capture (accessibility, no screenshot).
Layer 3: On-demand. Caller asks for OCR / vision; triggered only on explicit
         request or when an action result needs verification.

Privacy rules:
- No screenshot is saved to disk.
- No screenshot bytes leave the monitor object.
- Titles are sanitised to remove obvious secrets before storage.
- Monitor can be paused / stopped / reset at any time.
- All public attributes are read-only copies (not live references).
"""
from __future__ import annotations

import platform
import re
import threading
import time
from dataclasses import dataclass, field
from typing import List, Optional


# ── secret scrubber ──────────────────────────────────────────────────────────
_SECRET_RE = re.compile(
    r"(api[_-]?key|password|secret|bearer\s+\S{8,}|sk-[a-z0-9]{12,})",
    re.I,
)


def _sanitize(text: str, limit: int = 200) -> str:
    s = " ".join(str(text or "").split())[:limit]
    return "[REDACTED]" if _SECRET_RE.search(s) else s


# ── window snapshot ───────────────────────────────────────────────────────────
@dataclass
class WindowSnapshot:
    """One foreground-window observation (Layer 1)."""
    title: str = ""
    process: str = ""
    pid: int = 0
    timestamp: float = field(default_factory=time.monotonic)

    def matches(self, other: "WindowSnapshot") -> bool:
        return self.title == other.title and self.process == other.process

    def to_dict(self) -> dict:
        return {
            "title":     self.title,
            "process":   self.process,
            "pid":       self.pid,
            "age_sec":   round(time.monotonic() - self.timestamp, 2),
        }


# ── change event ─────────────────────────────────────────────────────────────
@dataclass
class WindowChange:
    from_window: WindowSnapshot
    to_window:   WindowSnapshot
    timestamp:   float = field(default_factory=time.monotonic)

    def to_dict(self) -> dict:
        return {
            "from":    self.from_window.to_dict(),
            "to":      self.to_window.to_dict(),
            "age_sec": round(time.monotonic() - self.timestamp, 2),
        }


# ── Win32 lightweight probe ───────────────────────────────────────────────────
def _probe_foreground() -> WindowSnapshot:
    """Foreground window via Win32 — no screenshot, one syscall."""
    if platform.system() != "Windows":
        return WindowSnapshot()
    try:
        import ctypes
        import ctypes.wintypes as wt

        user32 = ctypes.windll.user32
        hwnd = user32.GetForegroundWindow()
        if not hwnd:
            return WindowSnapshot()

        # Title
        buf = ctypes.create_unicode_buffer(512)
        user32.GetWindowTextW(hwnd, buf, 512)
        title = _sanitize(buf.value or "")

        # PID → process name
        pid = wt.DWORD(0)
        user32.GetWindowThreadProcessId(hwnd, ctypes.byref(pid))
        pid_int = int(pid.value)
        proc = ""
        try:
            import psutil
            p = psutil.Process(pid_int)
            proc = p.name()
        except Exception:
            pass

        return WindowSnapshot(title=title, process=proc, pid=pid_int)
    except Exception:
        return WindowSnapshot()


# ── monitor ───────────────────────────────────────────────────────────────────
class ContextMonitor:
    """
    Thread-safe background desktop context monitor.

    Usage::

        monitor = ContextMonitor()
        monitor.start()

        ctx = monitor.current()          # latest snapshot (always fast)
        changes = monitor.recent_changes()

        monitor.pause()
        monitor.resume()
        monitor.stop()
    """

    MAX_HISTORY = 20   # window snapshots kept
    MAX_CHANGES = 50   # change events kept

    def __init__(
        self,
        poll_interval_sec: float = 0.5,
        *,
        on_change=None,   # optional callable(WindowChange) on Layer-1 change
    ):
        self._poll_sec = float(poll_interval_sec)
        self._on_change = on_change

        self._lock    = threading.RLock()
        self._stop    = threading.Event()
        self._pause   = threading.Event()   # set → paused
        self._thread: Optional[threading.Thread] = None

        self._current:  WindowSnapshot        = WindowSnapshot()
        self._previous: WindowSnapshot        = WindowSnapshot()
        self._history:  List[WindowSnapshot]  = []
        self._changes:  List[WindowChange]    = []

        # Layer-2 visible elements cache (populated on demand)
        self._visible_elements: List[str]     = []
        self._elements_ts:      float         = 0.0

    # ── lifecycle ─────────────────────────────────────────────────────────────
    def start(self) -> "ContextMonitor":
        """Start the background polling thread (idempotent)."""
        if self._thread and self._thread.is_alive():
            return self
        self._stop.clear()
        self._pause.clear()
        self._thread = threading.Thread(
            target=self._poll_loop,
            daemon=True,
            name="ContextMonitor",
        )
        self._thread.start()
        return self

    def stop(self) -> None:
        """Stop the monitor. The object can be restarted with start()."""
        self._stop.set()
        if self._thread:
            self._thread.join(timeout=3.0)
            self._thread = None

    def pause(self) -> None:
        """Temporarily stop polling (thread stays alive)."""
        self._pause.set()

    def resume(self) -> None:
        """Resume polling after pause()."""
        self._pause.clear()

    def reset(self) -> None:
        """Clear all history and restart the current snapshot."""
        with self._lock:
            self._current  = WindowSnapshot()
            self._previous = WindowSnapshot()
            self._history.clear()
            self._changes.clear()
            self._visible_elements.clear()
            self._elements_ts = 0.0

    # ── queries ───────────────────────────────────────────────────────────────
    def current(self) -> WindowSnapshot:
        """Return a copy of the most recent foreground-window snapshot."""
        with self._lock:
            return WindowSnapshot(
                title=self._current.title,
                process=self._current.process,
                pid=self._current.pid,
                timestamp=self._current.timestamp,
            )

    def previous(self) -> WindowSnapshot:
        """Return a copy of the previous window (before the last change)."""
        with self._lock:
            return WindowSnapshot(
                title=self._previous.title,
                process=self._previous.process,
                pid=self._previous.pid,
                timestamp=self._previous.timestamp,
            )

    def recent_changes(self, n: int = 10) -> List[WindowChange]:
        """Return the most recent *n* window-change events."""
        with self._lock:
            return list(self._changes[-n:])

    def history(self, n: int = 10) -> List[WindowSnapshot]:
        """Return the last *n* window snapshots (most-recent last)."""
        with self._lock:
            return list(self._history[-n:])

    def status(self) -> dict:
        """Return a human-readable status dictionary."""
        snap = self.current()
        with self._lock:
            n_changes = len(self._changes)
        return {
            "running":      bool(self._thread and self._thread.is_alive()),
            "paused":       self._pause.is_set(),
            "current":      snap.to_dict(),
            "change_count": n_changes,
        }

    # ── Layer 2: on-demand visible elements ───────────────────────────────────
    def visible_elements(self, max_age_sec: float = 3.0) -> List[str]:
        """
        Return a cached list of accessibility element names for the current
        foreground window. Re-queries only if the cache is older than
        *max_age_sec* or the active window changed.

        No screenshot is taken — uses accessibility tree only.
        """
        with self._lock:
            age = time.monotonic() - self._elements_ts
            if age <= max_age_sec and self._visible_elements:
                return list(self._visible_elements)

        elements: List[str] = []
        try:
            from core import screenview
            view = screenview.look(allow_ocr=False)
            for el in (view.elements or [])[:100]:
                name = str(getattr(el, "name", "") or "").strip()
                if name and len(name) <= 80:
                    elements.append(name)
        except Exception:
            pass

        with self._lock:
            self._visible_elements = elements[:50]
            self._elements_ts = time.monotonic()
        return list(elements[:50])

    # ── polling loop (Layer 1) ────────────────────────────────────────────────
    def _poll_loop(self) -> None:
        """Background thread: poll foreground window every _poll_sec."""
        while not self._stop.is_set():
            if not self._pause.is_set():
                try:
                    snap = _probe_foreground()
                    self._record(snap)
                except Exception:
                    pass
            self._stop.wait(timeout=self._poll_sec)

    def _record(self, snap: WindowSnapshot) -> None:
        with self._lock:
            prev = self._current
            same = snap.matches(prev)
            self._current = snap
            self._history.append(snap)
            if len(self._history) > self.MAX_HISTORY:
                self._history = self._history[-self.MAX_HISTORY:]
            if not same and (prev.title or prev.process):
                change = WindowChange(from_window=prev, to_window=snap)
                self._changes.append(change)
                if len(self._changes) > self.MAX_CHANGES:
                    self._changes = self._changes[-self.MAX_CHANGES:]
                self._previous = prev
                # Invalidate visible-elements cache on window switch
                self._visible_elements.clear()
                self._elements_ts = 0.0
                cb = self._on_change
        # Fire callback outside the lock
        if not same and (prev.title or prev.process) and cb:
            try:
                cb(change)
            except Exception:
                pass


# ── module-level singleton ────────────────────────────────────────────────────
_monitor: Optional[ContextMonitor] = None
_monitor_lock = threading.Lock()


def get_monitor(*, auto_start: bool = True) -> ContextMonitor:
    """Return the global ContextMonitor singleton, starting it if needed."""
    global _monitor
    with _monitor_lock:
        if _monitor is None:
            _monitor = ContextMonitor()
        if auto_start and not (_monitor._thread and _monitor._thread.is_alive()):
            _monitor.start()
    return _monitor


def context_summary() -> dict:
    """
    Quick one-shot desktop context summary suitable for injecting into prompts.
    Uses the global singleton.
    """
    mon = get_monitor()
    snap = mon.current()
    changes = mon.recent_changes(5)
    last_change = changes[-1].to_dict() if changes else None
    return {
        "active_app":    snap.process or snap.title or "unknown",
        "window_title":  snap.title,
        "window_age_sec": round(time.monotonic() - snap.timestamp, 1),
        "last_change":   last_change,
        "change_count":  len(mon._changes),
    }
