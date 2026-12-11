"""
tests/test_phase7c_integration.py — Phase 7C End-to-End Integration Tests.

Validates the connected pipeline:
  DesktopPerceptionEngine -> DesktopObservation -> PerceptionSnapshot.from_observation()
  -> ScreenIntelligenceEngine -> actions.screen_intelligence
across Scenarios A-G, plus headless live-probe degradation and performance timing.
"""
from __future__ import annotations

import io
import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import core.pm.store as pm_store_mod
from core.perception import DesktopPerceptionEngine, WindowInfo
from core.pm import PMStore
from core.screen_intelligence import (
    OCREngine,
    PerceptionSnapshot,
    ScreenIntelligenceEngine,
    ScreenProjectBridge,
    VisionEngine,
)
from actions.screen_intelligence import screen_intelligence


class _FakeMSS:
    def __init__(self, w=1280, h=720):
        from PIL import Image
        img = Image.new("RGB", (w, h), (30, 34, 42))
        self.rgb = img.tobytes()
        self.size = (w, h)
        self.monitors = [{"left": 0, "top": 0, "width": w, "height": h}, {"left": 0, "top": 0, "width": w, "height": h}]

    def __enter__(self):
        return self

    def __exit__(self, *a):
        pass

    def grab(self, mon):
        return self


class TestPhase7CIntegration(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._orig_root = pm_store_mod.PM_ROOT
        pm_store_mod.PM_ROOT = Path(self._tmp.name) / "pm_projects"
        self._ws_root = Path(self._tmp.name) / "workspaces"
        self._chatbot_dir = self._ws_root / "Chat-bot"
        self._chatbot_dir.mkdir(parents=True)
        (self._chatbot_dir / "main.py").write_text("print('chatbot')\n", encoding="utf-8")

        pm = PMStore.create_project("Chat-bot", "AI chatbot")
        pm.update_project(status="IMPLEMENTATION", current_phase="PHASE_2")

    def tearDown(self):
        pm_store_mod.PM_ROOT = self._orig_root
        self._tmp.cleanup()

    def _observe(self, cursor=(100, 200), title="main.py - Chat-bot - Antigravity IDE", proc="Antigravity IDE.exe", capture=True):
        pe = DesktopPerceptionEngine(
            cursor_fn=lambda: cursor,
            window_fn=lambda: WindowInfo(hwnd=1, title=title, left=0, top=0, right=1280, bottom=720, is_foreground=True, process_name=proc),
            dpi_fn=lambda _h: 1.0,
            mss_factory=lambda: _FakeMSS(),
        )
        return pe.observe(capture_screen=capture, include_rois=capture)

    def test_scenario_a_active_window_skips_unnecessary_capture(self):
        obs = self._observe(capture=False, title="Antigravity IDE", proc="Antigravity IDE.exe")
        snap = PerceptionSnapshot.from_observation(obs)
        self.assertIsNone(snap.screenshot_bytes)
        res = ScreenIntelligenceEngine().analyze(snap, question="What application am I currently using?")
        self.assertIn("Antigravity IDE", res.answer)
        self.assertEqual(res.timing_ms.get("ocr_ms"), 0.0)
        self.assertEqual(res.timing_ms.get("vision_ms"), 0.0)

    def test_scenario_b_and_c_antigravity_sidebar_chatbot_cursor(self):
        obs = self._observe(cursor=(90, 210), title="Antigravity IDE", proc="Antigravity IDE.exe")
        snap = PerceptionSnapshot.from_observation(
            obs,
            accessibility_elements=[
                {"name": "Projects Sidebar", "role": "panel", "rect": [0, 40, 260, 680]},
                {"name": "Chat-bot", "role": "treeitem", "rect": [24, 196, 180, 28], "selected": True, "expanded": False},
            ],
        )
        engine = ScreenIntelligenceEngine(
            ocr_engine=OCREngine(ocr_fn=lambda b: [{"text": "Chat-bot", "x": 30, "y": 200, "w": 80, "h": 20, "confidence": 0.94}]),
            vision_engine=VisionEngine(vision_fn=lambda b, p: {
                "application": "Antigravity IDE",
                "visible_project": "Chat-bot",
                "project_state_clues": ["highlighted in sidebar"],
                "summary": "Antigravity sidebar showing Chat-bot project",
            }),
            project_bridge=ScreenProjectBridge(search_roots=[self._ws_root]),
        )
        res = engine.analyze(snap, question="What is my mouse pointing at?")
        self.assertIsNotNone(res.cursor_target)
        self.assertEqual(res.cursor_target.best_target.label, "Chat-bot")
        self.assertEqual(res.cursor_target.best_target.parent_container, "Projects Sidebar")
        self.assertIn("Chat-bot", res.answer)
        self.assertTrue(res.project_context.get("workspace_verified"))

    def test_scenario_d_e_f_g(self):
        # D: Project progress
        obs = self._observe(cursor=(400, 300), title="main.py - Chat-bot - Antigravity IDE")
        snap = PerceptionSnapshot.from_observation(obs)
        engine = ScreenIntelligenceEngine(
            ocr_engine=OCREngine(ocr_fn=lambda b: [{"text": "TypeError: bad arg", "x": 300, "y": 500, "w": 220, "h": 22, "confidence": 0.91}]),
            vision_engine=VisionEngine(vision_fn=lambda b, p: {
                "application": "Antigravity IDE",
                "visible_project": "Chat-bot",
                "running_indicators": ["pytest running"],
                "errors_visible": ["TypeError: bad arg"],
                "summary": "Editor and terminal open",
            }),
            project_bridge=ScreenProjectBridge(search_roots=[self._ws_root]),
        )
        res_d = engine.analyze(snap, question="What work has been completed in this project?")
        self.assertTrue(res_d.project_context.get("workspace_verified"))
        self.assertEqual(res_d.project_context["pm_project"]["name"], "Chat-bot")

        # E: Screen explanation
        res_e = engine.analyze(snap, question="Explain what is happening on this screen.")
        self.assertIn("Editor and terminal open", res_e.answer)

        # F: Error understanding
        res_f = engine.analyze(snap, question="What is this error and how can I fix it?")
        self.assertIn("TypeError: bad arg", res_f.answer)

        # G: Ambiguous cursor
        snap_amb = PerceptionSnapshot.from_observation(obs)
        engine_amb = ScreenIntelligenceEngine(
            ocr_engine=OCREngine(ocr_fn=lambda b: [
                {"text": "Save", "x": 260, "y": 190, "w": 45, "h": 22, "confidence": 0.9},
                {"text": "Cancel", "x": 335, "y": 190, "w": 55, "h": 22, "confidence": 0.9},
            ]),
            vision_engine=VisionEngine(vision_fn=lambda b, p: {"available": False, "error": "skipped"}),
        )
        res_g = engine_amb.analyze(snap_amb, question="What am I pointing at?")
        self.assertTrue(res_g.cursor_target.ambiguous)
        self.assertIn("between", res_g.answer.lower())

    def test_live_headless_graceful_degradation(self):
        # Calls real actions/screen_intelligence.py without mocked perception
        with patch("core.gemini.as_json", return_value=None):
            out = screen_intelligence({"question": "What is on my screen?"})
            self.assertIsInstance(out, str)
            self.assertTrue(len(out) > 0)


if __name__ == "__main__":
    unittest.main()
