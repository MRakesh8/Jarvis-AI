"""
tests/test_phase7e_grounding.py — Phase 7E Context-Grounded Screen Understanding
& Answer Accuracy tests.
"""
from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import core.pm.store as pm_store_mod
from core.context import DesktopContextEngine
from core.context.models import EvidenceRecord
from core.pm import CheckpointManager, PMStore


class TestPhase7EGrounding(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._orig_root = pm_store_mod.PM_ROOT
        pm_store_mod.PM_ROOT = Path(self._tmp.name) / "pm_projects"
        self.ws = Path(self._tmp.name) / "Jarvis AI"
        self.ws.mkdir(parents=True, exist_ok=True)
        (self.ws / "main.py").write_text("print('ok')\n", encoding="utf-8")

    def tearDown(self):
        pm_store_mod.PM_ROOT = self._orig_root
        self._tmp.cleanup()

    def test_question_routing_skips_unnecessary_captures(self):
        capture_calls = []

        def fake_obs(cap):
            capture_calls.append(cap)
            return SimpleNamespace(
                active_window=SimpleNamespace(title="Antigravity - Jarvis AI", process_name="Antigravity.exe"),
                screenshot_bytes=b"png" if cap else None,
                cursor=SimpleNamespace(x=50, y=50),
            )

        def fake_intel(obs, q):
            return SimpleNamespace(
                cursor_target=SimpleNamespace(best_target=SimpleNamespace(label="Run Button"), confidence="HIGH"),
                ocr_lines=["Run Button", "Error: failed"],
            )

        eng = DesktopContextEngine(perception_fn=fake_obs, screen_intel_fn=fake_intel)

        # App question -> skips screenshot capture
        r_app = eng.answer_query("Which application is open?")
        self.assertEqual(r_app["route"], "application")
        self.assertTrue(r_app["skipped_capture"])
        self.assertFalse(r_app["captured_screen"])
        self.assertEqual(r_app["confidence"], "HIGH")
        self.assertEqual(capture_calls, [False])

        # Cursor question -> captures screen on demand
        r_cur = eng.answer_query("What is my mouse pointing at?")
        self.assertEqual(r_cur["route"], "cursor")
        self.assertTrue(r_cur["captured_screen"])
        self.assertIn("Run Button", r_cur["answer"])
        self.assertEqual(capture_calls, [False, True, False])

        # Screen / Error question -> captures screen on demand
        r_err = eng.answer_query("What error is shown on my screen?")
        self.assertEqual(r_err["route"], "screen")
        self.assertTrue(r_err["captured_screen"])
        self.assertIn("Error: failed", r_err["answer"])

    def test_confidence_never_inflates_from_weak_inferred_sources(self):
        eng = DesktopContextEngine(perception_fn=lambda c: None)
        eng.ctx.evidence["inf1"] = EvidenceRecord(key="inf1", source="guess1", value="x", confidence="LOW", observed=False)
        eng.ctx.evidence["inf2"] = EvidenceRecord(key="inf2", source="guess2", value="x", confidence="LOW", observed=False)
        eng._recompute_confidence()
        self.assertEqual(eng.ctx.overall_confidence, "LOW")

    def test_project_conflict_and_grounded_clarification(self):
        s1 = PMStore.create_project("Jarvis AI", "Main")
        s1.update_project(workspace=str(self.ws))
        PMStore.create_project("Chat-bot", "Other")

        def fake_obs(cap):
            return SimpleNamespace(
                active_window=SimpleNamespace(title="Antigravity - Jarvis AI", process_name="Antigravity.exe"),
                screenshot_bytes=b"img" if cap else None,
                cursor=SimpleNamespace(x=20, y=100),
            )

        def fake_intel(obs, q):
            return SimpleNamespace(
                cursor_target=SimpleNamespace(best_target=SimpleNamespace(label="Chat-bot"), confidence="HIGH"),
                ocr_lines=["Chat-bot"],
            )

        eng = DesktopContextEngine(perception_fn=fake_obs, screen_intel_fn=fake_intel)
        res = eng.answer_query("What is my mouse pointing at for this project?", project_hint="Jarvis AI")
        self.assertEqual(res["route"], "clarification")
        self.assertIn("Antigravity.exe is the active application", res["answer"])
        self.assertIn("Chat-bot", res["answer"])
        self.assertIn("Jarvis AI", res["answer"])
        self.assertEqual(res["confidence"], "MEDIUM")

    def test_continuity_without_capture_and_unknown_when_unlinked(self):
        eng = DesktopContextEngine(perception_fn=lambda c: None)
        res_unknown = eng.answer_query("Continue my previous task")
        self.assertEqual(res_unknown["confidence"], "UNKNOWN")
        self.assertIn("UNKNOWN", res_unknown["answer"])

        store = PMStore.create_project("Jarvis AI", "Main")
        store.update_project(workspace=str(self.ws))
        CheckpointManager(store).save(status="PAUSED", current_task="Phase 7E")
        res_ok = eng.answer_query("Continue my previous task", project_hint="Jarvis AI")
        self.assertTrue(res_ok["skipped_capture"])
        self.assertIn("Jarvis AI", res_ok["answer"])
        self.assertIn("OPENED", res_ok["answer"])


if __name__ == "__main__":
    unittest.main()
