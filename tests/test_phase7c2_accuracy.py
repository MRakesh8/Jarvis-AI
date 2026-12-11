"""
tests/test_phase7c2_accuracy.py — Phase 7C.2 Screen Understanding Accuracy & Evidence tests.
"""
from __future__ import annotations

import io
import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from PIL import Image, ImageDraw, ImageFont

from core.screen_intelligence import (
    CursorTargetResolver,
    OCREngine,
    PerceptionSnapshot,
    ScreenIntelligenceEngine,
    UIState,
    VisionEngine,
)


def _render_test_image(lines: list[str]) -> bytes:
    img = Image.new("RGB", (640, 260), color=(255, 255, 255))
    draw = ImageDraw.Draw(img)
    font = ImageFont.load_default(size=24) if hasattr(ImageFont, "load_default") else ImageFont.load_default()
    y = 20
    for line in lines:
        draw.text((24, y), line, fill=(0, 0, 0), font=font)
        y += 50
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


class TestPhase7C2Accuracy(unittest.TestCase):
    def test_winrt_ocr_real_windows_extraction_and_timing(self):
        if OCREngine.available_backend() != "winrt_ocr":
            self.skipTest(f"WinRT OCR not active backend ({OCREngine.available_backend()})")
        img_bytes = _render_test_image(["Chat-bot", "Error: Connection refused", "C:\\workspace\\app.py"])
        eng = OCREngine()
        boxes, lines, backend = eng.extract(img_bytes)
        self.assertEqual(backend, "winrt_ocr")
        joined = " ".join(lines).lower()
        self.assertIn("chat", joined)
        self.assertIn("error", joined)
        self.assertTrue(any(b.role_hint == "error" for b in boxes))

    def test_cursor_child_inside_parent_not_ambiguous_vs_sibling_overlap_ambiguous(self):
        resolver = CursorTargetResolver()
        # Child button inside large parent sidebar -> must pick child without ambiguity
        res1 = resolver.resolve(
            80,
            120,
            accessibility_elements=[
                {"name": "Sidebar", "role": "panel", "rect": [0, 0, 300, 900]},
                {"name": "Chat-bot", "role": "treeitem", "rect": [20, 105, 180, 30]},
            ],
        )
        self.assertIsNotNone(res1.best_target)
        self.assertEqual(res1.best_target.label, "Chat-bot")
        self.assertEqual(res1.best_target.parent_container, "Sidebar")
        self.assertFalse(res1.ambiguous)
        self.assertEqual(res1.confidence, "HIGH")

        # Two equal-sized overlapping elements -> must flag ambiguity
        res2 = resolver.resolve(
            100,
            100,
            accessibility_elements=[
                {"name": "Save", "role": "button", "rect": [80, 85, 80, 30]},
                {"name": "Save Draft", "role": "button", "rect": [80, 85, 80, 30]},
            ],
        )
        self.assertTrue(res2.ambiguous)

    def test_negative_monitor_roi_and_app_only_skips_ocr_vision(self):
        img_bytes = _render_test_image(["Terminal Ready"])
        eng = ScreenIntelligenceEngine(
            ocr_engine=OCREngine(ocr_fn=lambda _: [{"text": "Terminal", "x": 10, "y": 10, "w": 80, "h": 20, "confidence": 0.9}], enable_winrt=False),
            vision_engine=VisionEngine(vision_fn=lambda *_: {"available": False, "error": "Disabled"}),
        )

        # App-only question skips OCR and Vision for low latency
        snap_app = PerceptionSnapshot(
            active_window_title="Antigravity - Jarvis AI",
            active_process="Antigravity.exe",
            screenshot_bytes=img_bytes,
        )
        res_app = eng.analyze(snap_app, "What application am I in?")
        self.assertEqual(res_app.timing_ms.get("ocr_ms"), 0.0)
        self.assertEqual(res_app.timing_ms.get("vision_ms"), 0.0)
        self.assertEqual(res_app.app_name, "Antigravity.exe")

        # Negative monitor coordinates (-1920, 0) map cleanly to local ROI
        snap_neg = PerceptionSnapshot(
            active_window_title="Editor",
            active_process="code.exe",
            cursor_x=-1800,
            cursor_y=100,
            screenshot_bytes=img_bytes,
            extra={"monitor_left": -1920, "monitor_top": 0},
        )
        res_neg = eng.analyze(snap_neg, "What is under my cursor?")
        self.assertIn("ocr_ms", res_neg.timing_ms)

    def test_missing_ocr_and_capture_failure_graceful_degradation(self):
        eng = ScreenIntelligenceEngine(
            ocr_engine=OCREngine(enable_winrt=False),
            vision_engine=VisionEngine(vision_fn=lambda *_: {"available": False, "error": "Vision off"}),
        )
        snap = PerceptionSnapshot(
            active_window_title="",
            active_process="",
            screenshot_bytes=None,
            extra={"perception_errors": ["BitBlt blocked"]},
        )
        res = eng.analyze(snap, "Read my screen")
        self.assertIn("BitBlt blocked", res.uncertainty)
        self.assertTrue(len(res.uncertainty) >= 1)


if __name__ == "__main__":
    unittest.main()
