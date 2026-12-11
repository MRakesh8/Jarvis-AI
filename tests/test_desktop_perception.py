"""
tests/test_desktop_perception.py — Phase 7A Desktop Perception Engine tests.

Clearly separates mocked unit tests from live desktop perception verification.
"""
from __future__ import annotations

import io
import sys
import threading
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import PIL.Image

from core.perception import (
    DesktopPerceptionEngine,
    MonitorInfo,
    WindowInfo,
    compute_cursor_roi,
    compute_window_roi,
    expand_roi,
)


class _FakeShot:
    def __init__(self, width: int, height: int):
        img = PIL.Image.new("RGB", (width, height), color=(30, 60, 90))
        self.rgb = img.tobytes()
        self.size = (width, height)


class _FakeMSS:
    def __init__(self, monitors, fail_grab: bool = False):
        self.monitors = monitors
        self._fail = fail_grab

    def __enter__(self):
        return self

    def __exit__(self, *args):
        return False

    def grab(self, rect):
        if self._fail:
            raise RuntimeError("Simulated grab failure")
        return _FakeShot(rect["width"], rect["height"])


class TestDesktopPerceptionMocked(unittest.TestCase):
    def test_screen_metadata_cursor_inside_and_outside_window(self):
        mons = [
            {"left": 0, "top": 0, "width": 1920, "height": 1080},  # virtual
            {"left": 0, "top": 0, "width": 1920, "height": 1080},  # primary
        ]
        win = WindowInfo(
            hwnd=101,
            title="Test Editor",
            left=100,
            top=100,
            right=900,
            bottom=700,
            is_foreground=True,
            pid=4242,
            process_name="code.exe",
        )
        eng = DesktopPerceptionEngine(
            cursor_fn=lambda: (250, 300),
            window_fn=lambda: win,
            dpi_fn=lambda hwnd: 1.25,
            mss_factory=lambda: _FakeMSS(mons),
        )
        obs = eng.observe(capture_screen=True, include_rois=True, expand_factor=1.5)
        self.assertEqual(obs.capture_status, "OK")
        self.assertEqual(obs.screen_width, 1920)
        self.assertEqual(obs.screen_height, 1080)
        self.assertEqual(obs.dpi_scale, 1.25)
        self.assertEqual(obs.active_window.title, "Test Editor")
        self.assertEqual(obs.active_window.process_name, "code.exe")
        self.assertTrue(obs.cursor.inside_active_window)
        self.assertEqual((obs.cursor.rel_x, obs.cursor.rel_y), (150, 200))
        self.assertIsNotNone(obs.screenshot_bytes)
        self.assertIn("cursor", obs.regions)
        self.assertIn("active_window", obs.regions)
        self.assertIn("expanded", obs.regions)
        self.assertIsNotNone(obs.regions["cursor"].image_bytes)

        # Cursor outside active window
        eng_out = DesktopPerceptionEngine(
            cursor_fn=lambda: (1500, 900),
            window_fn=lambda: win,
            dpi_fn=lambda hwnd: 1.0,
            mss_factory=lambda: _FakeMSS(mons),
        )
        obs_out = eng_out.observe(capture_screen=True, include_rois=False)
        self.assertFalse(obs_out.cursor.inside_active_window)
        self.assertIsNone(obs_out.cursor.rel_x)

    def test_multi_monitor_negative_coordinates_and_roi_clamping(self):
        # Secondary monitor to the left with negative coordinates
        mons = [
            {"left": -1920, "top": 0, "width": 3840, "height": 1080},
            {"left": 0, "top": 0, "width": 1920, "height": 1080},
            {"left": -1920, "top": 0, "width": 1920, "height": 1080},
        ]
        eng = DesktopPerceptionEngine(
            cursor_fn=lambda: (-1900, 10),
            window_fn=lambda: None,
            dpi_fn=lambda hwnd: 1.5,
            mss_factory=lambda: _FakeMSS(mons),
        )
        obs = eng.observe(capture_screen=True, include_rois=True, roi_width=640, roi_height=400)
        self.assertEqual(obs.active_monitor_index, 2)
        self.assertEqual(obs.cursor.monitor_index, 2)
        c_roi = obs.regions["cursor"]
        # Clamped safely to left monitor [-1920, 0) x [0, 1080)
        self.assertEqual(c_roi.left, -1920)
        self.assertEqual(c_roi.top, 0)
        self.assertEqual(c_roi.width, 640)
        self.assertEqual(c_roi.height, 400)

        # Expand ROI stays clamped inside monitor
        mon2 = MonitorInfo(index=2, left=-1920, top=0, width=1920, height=1080)
        exp = expand_roi(c_roi, mon2, factor=2.0)
        self.assertGreaterEqual(exp.left, -1920)
        self.assertLessEqual(exp.right, 0)

    def test_capture_failure_and_unavailable_window_cursor(self):
        mons = [
            {"left": 0, "top": 0, "width": 1280, "height": 720},
            {"left": 0, "top": 0, "width": 1280, "height": 720},
        ]
        eng_fail = DesktopPerceptionEngine(
            cursor_fn=lambda: None,
            window_fn=lambda: None,
            dpi_fn=lambda hwnd: 1.0,
            mss_factory=lambda: _FakeMSS(mons, fail_grab=True),
        )
        obs = eng_fail.observe(capture_screen=True)
        self.assertEqual(obs.capture_status, "FAILED")
        self.assertEqual(obs.confidence, 0.0)
        self.assertTrue(len(obs.errors) >= 1)

        # Partial observation (no screenshot requested, cursor missing)
        obs_part = eng_fail.observe(capture_screen=False)
        self.assertEqual(obs_part.capture_status, "PARTIAL")

    def test_thread_safety_concurrent_observations(self):
        mons = [
            {"left": 0, "top": 0, "width": 1280, "height": 720},
            {"left": 0, "top": 0, "width": 1280, "height": 720},
        ]
        eng = DesktopPerceptionEngine(
            cursor_fn=lambda: (100, 100),
            window_fn=lambda: WindowInfo(hwnd=1, title="App", left=0, top=0, right=500, bottom=500),
            dpi_fn=lambda hwnd: 1.0,
            mss_factory=lambda: _FakeMSS(mons),
        )
        results = []
        threads = [threading.Thread(target=lambda: results.append(eng.observe(capture_screen=True).capture_status)) for _ in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join(timeout=3.0)
        self.assertEqual(results, ["OK", "OK", "OK", "OK"])

    def test_existing_screen_processor_regression(self):
        import actions.screen_processor as sp
        self.assertTrue(callable(getattr(sp, "_capture_screen", None)))
        self.assertTrue(callable(getattr(sp, "_compress", None)))


class TestDesktopPerceptionLive(unittest.TestCase):
    def test_live_windows_desktop_observation(self):
        eng = DesktopPerceptionEngine()
        obs = eng.observe(capture_screen=True, include_rois=True)
        if obs.capture_status == "FAILED" and any("BitBlt" in e for e in obs.errors):
            self.skipTest(f"Headless/non-interactive session blocks GDI BitBlt: {obs.errors}")
        self.assertIn(obs.capture_status, ("OK", "PARTIAL"))
        self.assertGreaterEqual(len(obs.monitors), 1)
        self.assertGreater(obs.screen_width, 0)
        self.assertGreater(obs.screen_height, 0)
        self.assertIsNotNone(obs.screenshot_bytes)
        self.assertIsNotNone(obs.cursor)


if __name__ == "__main__":
    unittest.main()
