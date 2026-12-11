"""
tests/test_phase7f_reliability.py — Phase 7F Desktop Perception Reliability,
Failure Recovery & Resilience tests.
"""
from __future__ import annotations

import sys
import tempfile
import time
import unittest
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.context import DesktopContextEngine
from core.context.models import EvidenceRecord
from core.perception import DesktopPerceptionEngine, WindowInfo
from core.screen_intelligence import (
    CursorTargetResolver,
    OCREngine,
    PerceptionSnapshot,
    ScreenIntelligenceEngine,
    VisionEngine,
)


class TestPhase7FReliability(unittest.TestCase):
    def test_a_capture_failure_empty_and_corrupt_bytes(self):
        # Empty / corrupt bytes in OCR & Vision never crash
        ocr = OCREngine(enable_winrt=False)
        self.assertEqual(ocr.extract(b""), ([], [], "none"))
        self.assertEqual(ocr.extract(b"not-valid-image-bytes"), ([], [], "none"))

        vis = VisionEngine(vision_fn=lambda *_: (_ for _ in ()).throw(TimeoutError("Vision timed out")))
        res_v = vis.analyze(PerceptionSnapshot(screenshot_bytes=b"abc"), "Explain")
        self.assertFalse(res_v["available"])
        self.assertIn("timed out", res_v["error"].lower())

        # Empty mss monitors
        class _EmptyMSS:
            monitors = []
            def __enter__(self): return self
            def __exit__(self, *a): return False

        eng = DesktopPerceptionEngine(
            cursor_fn=lambda: None,
            window_fn=lambda: None,
            dpi_fn=lambda _: 1.0,
            mss_factory=lambda: _EmptyMSS(),
        )
        obs = eng.observe(capture_screen=True)
        self.assertEqual(obs.capture_status, "FAILED")
        self.assertEqual(obs.confidence, 0.0)

    def test_b_real_zero_zero_cursor_vs_unavailable_and_outside_monitors(self):
        class _OneMSS:
            monitors = [
                {"left": 0, "top": 0, "width": 1920, "height": 1080},
                {"left": 0, "top": 0, "width": 1920, "height": 1080},
            ]
            def __enter__(self): return self
            def __exit__(self, *a): return False
            def grab(self, r): raise RuntimeError("skip grab")

        # Real (0, 0) cursor is preserved
        eng_zero = DesktopPerceptionEngine(
            cursor_fn=lambda: (0, 0),
            window_fn=lambda: WindowInfo(hwnd=1, title="App", left=0, top=0, right=500, bottom=500),
            dpi_fn=lambda _: 1.0,
            mss_factory=lambda: _OneMSS(),
        )
        obs0 = eng_zero.observe(capture_screen=False)
        self.assertIsNotNone(obs0.cursor)
        self.assertEqual((obs0.cursor.x, obs0.cursor.y), (0, 0))
        self.assertTrue(obs0.cursor.inside_active_window)

        # Unavailable cursor -> None
        eng_none = DesktopPerceptionEngine(
            cursor_fn=lambda: None,
            window_fn=lambda: None,
            dpi_fn=lambda _: 1.0,
            mss_factory=lambda: _OneMSS(),
        )
        obs_none = eng_none.observe(capture_screen=False)
        self.assertIsNone(obs_none.cursor)

    def test_c_active_window_changes_during_analysis_detected(self):
        state = {"title": "Antigravity - App1", "proc": "Antigravity.exe"}

        def obs_fn(cap):
            return SimpleNamespace(
                active_window=SimpleNamespace(title=state["title"], process_name=state["proc"]),
                screenshot_bytes=b"img" if cap else None,
                cursor=SimpleNamespace(x=10, y=10),
            )

        def slow_intel(obs, q):
            # Simulate user switching windows while OCR/vision runs
            state["title"] = "Windows Terminal"
            state["proc"] = "WindowsTerminal.exe"
            return SimpleNamespace(cursor_target=None, ocr_lines=["ready"])

        eng = DesktopContextEngine(perception_fn=obs_fn, screen_intel_fn=slow_intel)
        eng.refresh_desktop(capture_screen=True, question="What is on my screen?")
        self.assertTrue(any("Active window changed during analysis" in c for c in eng.ctx.conflicts))
        self.assertEqual(eng.ctx.desktop.window_title, "Windows Terminal")

    def test_d_e_f_ocr_exception_vision_malformed_and_invalid_accessibility(self):
        ocr = OCREngine(ocr_fn=lambda _: (_ for _ in ()).throw(RuntimeError("OCR crashed")), enable_winrt=False)
        boxes, lines, bk = ocr.extract(b"fake")
        self.assertEqual(boxes, [])
        self.assertEqual(lines, [])
        self.assertEqual(bk, "error")

        vis = VisionEngine(vision_fn=lambda *_: "not-a-dict")
        v_res = vis.analyze(PerceptionSnapshot(screenshot_bytes=b"fake"), "Read")
        self.assertFalse(v_res["available"])

        # Invalid accessibility elements skipped safely
        resolver = CursorTargetResolver()
        c_res = resolver.resolve(
            100,
            100,
            accessibility_elements=[
                {"name": "", "rect": [0, 0, 100, 100]},
                {"name": "BadRect", "rect": [0, 0]},
            ],
        )
        self.assertIsNone(c_res.best_target)

    def test_h_context_expiration_drops_confidence_while_retaining_conversation(self):
        eng = DesktopContextEngine(window_ttl_sec=0.05, perception_fn=lambda c: None)
        eng.record_conversation_turn("Fix auth bug", "Working on auth")
        eng.ctx.evidence["active_window"] = EvidenceRecord(
            key="active_window", source="desktop_perception", value="Code", confidence="HIGH", observed=True, ttl_sec=0.05
        )
        time.sleep(0.08)
        eng._recompute_confidence()
        self.assertEqual(eng.ctx.overall_confidence, "LOW")
        self.assertEqual(len(eng.ctx.conversation.recent_instructions), 1)


if __name__ == "__main__":
    unittest.main()
