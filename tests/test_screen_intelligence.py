"""
tests/test_screen_intelligence.py — Comprehensive tests for Phase 7B Screen Intelligence Engine.

Covers all 15 required areas using synthetic PNG screenshots, mocked OCR/vision
providers, and temporary filesystem/PMStore fixtures.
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
from core.pm import PMStore
from core.screen_intelligence import (
    CursorTargetResolver,
    EvidenceSource,
    OCRBox,
    OCREngine,
    PerceptionSnapshot,
    ScreenIntelligenceEngine,
    ScreenProjectBridge,
    UIState,
    UIStateReasoner,
    VisionEngine,
)
from actions.screen_intelligence import TOOL, screen_intelligence


def _sample_png_bytes(width: int = 800, height: int = 600) -> bytes:
    from PIL import Image

    img = Image.new("RGB", (width, height), color=(20, 24, 32))
    buf = io.BytesIO()
    img.save(buf, format="PNG")
    return buf.getvalue()


class TestScreenIntelligence(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._orig_root = pm_store_mod.PM_ROOT
        pm_store_mod.PM_ROOT = Path(self._tmp.name) / "pm_projects"
        self._png = _sample_png_bytes()

    def tearDown(self):
        pm_store_mod.PM_ROOT = self._orig_root
        self._tmp.cleanup()

    def test_01_02_03_ocr_extraction_coordinates_and_grouping(self):
        def fake_ocr(_bytes):
            return [
                {"text": "File", "x": 10, "y": 10, "w": 40, "h": 18, "confidence": 0.95},
                {"text": "Edit", "x": 60, "y": 10, "w": 40, "h": 18, "confidence": 0.92},
                {"text": "SyntaxError: invalid syntax", "x": 10, "y": 80, "w": 260, "h": 20, "confidence": 0.88},
            ]

        ocr = OCREngine(ocr_fn=fake_ocr)
        boxes, lines, backend = ocr.extract(self._png)
        self.assertEqual(backend, "custom")
        self.assertEqual(len(boxes), 3)
        self.assertEqual(boxes[0].x, 10)
        self.assertEqual(boxes[0].y, 10)
        self.assertEqual(boxes[0].line_id, boxes[1].line_id)  # same line
        self.assertNotEqual(boxes[0].block_id, boxes[2].block_id)  # separate block
        self.assertEqual(boxes[2].role_hint, "error")
        self.assertEqual(lines[0], "File Edit")

        # ROI offset preservation
        boxes_roi, _, _ = ocr.extract(self._png, roi=(100, 50, 300, 200))
        self.assertEqual(boxes_roi[0].x, 110)
        self.assertEqual(boxes_roi[0].y, 60)

    def test_04_05_06_cursor_target_ranking_and_ambiguity(self):
        resolver = CursorTargetResolver()
        acc = [
            {"name": "Sidebar Panel", "role": "panel", "rect": [0, 0, 300, 600]},
            {"name": "Run Tests", "role": "button", "rect": [40, 100, 120, 32]},
        ]
        ocr = [OCRBox("Run Tests", 45, 104, 110, 24, confidence=0.9)]

        # Cursor inside both panel and button -> button wins (specificity), panel becomes parent_container
        res = resolver.resolve(80, 115, ocr_boxes=ocr, accessibility_elements=acc)
        self.assertIsNotNone(res.best_target)
        self.assertEqual(res.best_target.label, "Run Tests")
        self.assertEqual(res.best_target.parent_container, "Sidebar Panel")
        self.assertFalse(res.ambiguous)
        self.assertEqual(res.confidence, "HIGH")

        # Ambiguity: cursor equidistant between two buttons
        ocr_amb = [
            OCRBox("Save", 100, 100, 50, 25, confidence=0.9),
            OCRBox("Cancel", 190, 100, 60, 25, confidence=0.9),
        ]
        res_amb = resolver.resolve(170, 112, ocr_boxes=ocr_amb)
        self.assertTrue(res_amb.ambiguous)
        self.assertEqual(res_amb.confidence, "LOW")
        self.assertIn("between", res_amb.ambiguity_reason.lower())

    def test_07_08_09_ui_state_reasoning(self):
        reasoner = UIStateReasoner()

        # Visible project entry must NOT be marked OPENED
        snap_vis = PerceptionSnapshot(
            active_window_title="Antigravity Launcher",
            active_process="Antigravity.exe",
            accessibility_elements=[
                {"name": "src", "role": "treeitem", "expanded": False, "selected": True},
                {"name": "core", "role": "treeitem", "expanded": True, "focused": True},
            ],
        )
        vis_data = {
            "visible_project": "Chat-bot",
            "project_state_clues": ["listed in recent projects"],
            "ui_elements": [{"label": "assets", "role": "folder", "state": "VISIBLE"}],
        }
        states = reasoner.reason(snap_vis, [], vis_data)
        by_subj = {(s.subject, s.state) for s in states}
        self.assertIn(("Project: Chat-bot", UIState.VISIBLE), by_subj)
        self.assertNotIn(("Project: Chat-bot", UIState.OPENED), by_subj)
        self.assertIn(("src", UIState.COLLAPSED), by_subj)
        self.assertIn(("src", UIState.SELECTED), by_subj)
        self.assertIn(("core", UIState.EXPANDED), by_subj)
        self.assertIn(("core", UIState.ACTIVE), by_subj)
        self.assertIn(("assets", UIState.VISIBLE), by_subj)

        # Active window title containing project -> OPENED
        snap_open = PerceptionSnapshot(active_window_title="main.py - Chat-bot - Antigravity IDE")
        states_open = reasoner.reason(snap_open, [], {"visible_project": "Chat-bot"})
        self.assertIn(("Project: Chat-bot", UIState.OPENED), {(s.subject, s.state) for s in states_open})

    def test_10_vision_model_handling_and_fallback(self):
        snap = PerceptionSnapshot(screenshot_bytes=self._png, active_window_title="Editor")

        # Valid vision output
        v_ok = VisionEngine(vision_fn=lambda b, p: {"application": "VS Code", "summary": "Editor open"})
        out_ok = v_ok.analyze(snap)
        self.assertTrue(out_ok["available"])
        self.assertEqual(out_ok["application"], "VS Code")

        # Unavailable / None fallback via core.gemini.as_json
        v_none = VisionEngine()
        with patch("core.gemini.as_json", return_value=None):
            out_none = v_none.analyze(snap)
            self.assertFalse(out_none["available"])
            self.assertIn("error", out_none)

    def test_11_12_13_14_evidence_routing_and_project_verification(self):
        # Create a real temporary workspace + PMStore project
        ws_root = Path(self._tmp.name) / "workspaces"
        proj_dir = ws_root / "Chat-bot"
        proj_dir.mkdir(parents=True)
        (proj_dir / "bot.py").write_text("print('bot')\n", encoding="utf-8")

        pm = PMStore.create_project("Chat-bot", "Build chatbot")
        pm.update_project(status="IMPLEMENTATION", current_phase="PHASE_2")

        engine = ScreenIntelligenceEngine(
            ocr_engine=OCREngine(ocr_fn=lambda b: [{"text": "Chat-bot", "x": 20, "y": 20, "w": 90, "h": 20, "confidence": 0.9}]),
            vision_engine=VisionEngine(vision_fn=lambda b, p: {
                "application": "Antigravity IDE",
                "visible_project": "Chat-bot",
                "project_state_clues": ["files open in editor"],
                "summary": "Antigravity IDE showing Chat-bot",
            }),
            project_bridge=ScreenProjectBridge(search_roots=[ws_root]),
        )

        snap = PerceptionSnapshot(
            screenshot_bytes=self._png,
            active_window_title="bot.py - Chat-bot - Antigravity IDE",
            active_process="Antigravity IDE.exe",
        )
        res = engine.analyze(snap, question="Look at the Chat-bot project.")
        self.assertTrue(res.project_context["workspace_verified"])
        self.assertIn("bot.py", res.project_context["top_level_files"])
        self.assertEqual(res.project_context["pm_project"]["name"], "Chat-bot")

        sources = {e.source_type for e in res.evidence}
        self.assertIn(EvidenceSource.DIRECT_OBSERVATION, sources)
        self.assertIn(EvidenceSource.VISION_INTERPRETATION, sources)
        self.assertIn(EvidenceSource.FILESYSTEM_EVIDENCE, sources)

        # Question routing check
        r_cursor = engine.classify_question("What is my mouse pointing at?")
        self.assertTrue(r_cursor["need_cursor"])
        r_err = engine.classify_question("What error do you see?")
        self.assertTrue(r_err["need_error"])

    def test_15_action_tool_and_regression(self):
        self.assertEqual(TOOL["name"], "screen_intelligence")
        self.assertTrue(callable(TOOL["handler"]))

        with patch("core.gemini.as_json", return_value=None):
            out = screen_intelligence({
                "question": "What is on my screen?",
                "perception": {
                    "active_window_title": "Test Window",
                    "active_process": "test.exe",
                },
            })
            self.assertIn("Test Window", out)

        # Invalid parameters never raise
        out_bad = screen_intelligence(None)  # type: ignore[arg-type]
        self.assertIsInstance(out_bad, str)


if __name__ == "__main__":
    unittest.main()
