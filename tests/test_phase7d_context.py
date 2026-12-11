"""
tests/test_phase7d_context.py — Phase 7D Desktop Context Awareness & Session Continuity tests.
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

import core.pm.store as pm_store_mod
from core.action_loader import discover_actions
from core.context import DesktopContextEngine, EvidenceRecord
from core.pm import CheckpointManager, ExecutionTracker, PMStore


class _MockPlayer:
    def __init__(self):
        self.contents = []

    def show_content(self, title: str, text: str):
        self.contents.append((title, text))


class TestPhase7DContextContinuity(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._orig_root = pm_store_mod.PM_ROOT
        pm_store_mod.PM_ROOT = Path(self._tmp.name) / "pm_projects"
        self.ws = Path(self._tmp.name) / "Chat-bot"
        self.ws.mkdir(parents=True, exist_ok=True)
        (self.ws / "app.py").write_text("print('hi')\n", encoding="utf-8")
        (self.ws / "test_app.py").write_text("assert True\n", encoding="utf-8")
        (self.ws / ".git").mkdir()
        (self.ws / ".git" / "HEAD").write_text("ref: refs/heads/main\n", encoding="utf-8")

    def tearDown(self):
        pm_store_mod.PM_ROOT = self._orig_root
        self._tmp.cleanup()

    def test_context_creation_freshness_expiration_and_reset(self):
        ev = EvidenceRecord(key="k", source="test", value="v", ttl_sec=0.05)
        self.assertTrue(ev.is_fresh())
        time.sleep(0.08)
        self.assertFalse(ev.is_fresh())

        eng = DesktopContextEngine()
        eng.record_conversation_turn("Work on Chat-bot", "Starting Chat-bot", decision="Use Python", constraint="No secrets")
        self.assertEqual(len(eng.ctx.conversation.recent_instructions), 1)

        eng.reset_context()
        self.assertEqual(eng.ctx.conversation.recent_instructions, [])
        self.assertIn(eng.ctx.overall_confidence, ("LOW", "UNKNOWN"))

    def test_privacy_redacts_secrets_in_conversation(self):
        eng = DesktopContextEngine()
        eng.record_conversation_turn("My api_key is AIzaSyDummyKey12345678901234567890")
        self.assertEqual(eng.ctx.conversation.recent_instructions[0], "[REDACTED_SENSITIVE_TEXT]")

    def test_app_switching_project_linking_and_workspace_verification(self):
        store = PMStore.create_project("Chat-bot", "Build chatbot")
        store.update_project(workspace=str(self.ws))
        CheckpointManager(store).save(status="PAUSED", current_task="Add memory", last_successful_task="PHASE_0:0")

        current_win = {"title": "Antigravity - Chat-bot", "proc": "Antigravity.exe"}

        def fake_obs(cap):
            return SimpleNamespace(
                active_window=SimpleNamespace(title=current_win["title"], process_name=current_win["proc"]),
                screenshot_bytes=None,
                cursor=None,
            )

        eng = DesktopContextEngine(perception_fn=fake_obs)
        res_app = eng.answer_query("Which application is open?")
        self.assertEqual(res_app["route"], "application")
        self.assertIn("Antigravity.exe", res_app["answer"])

        eng.refresh_project_and_tasks()
        self.assertTrue(eng.ctx.project.workspace_verified)
        self.assertEqual(eng.ctx.project.git_branch, "main")
        self.assertEqual(eng.ctx.project.link_status, "ACTIVE")
        self.assertIn("app.py", eng.ctx.project.relevant_files)
        self.assertIn("test_app.py", eng.ctx.project.tests)

        # Switch application
        current_win["title"] = "Terminal"
        current_win["proc"] = "WindowsTerminal.exe"
        eng.refresh_desktop(capture_screen=False)
        self.assertEqual(eng.ctx.desktop.active_app, "WindowsTerminal.exe")

    def test_conflicting_evidence_and_no_duplicate_execution(self):
        s1 = PMStore.create_project("JarvisApp", "Main")
        s1.update_project(workspace=str(self.ws))
        PMStore.create_project("Chat-bot", "Sidebar")

        def fake_obs(cap):
            return SimpleNamespace(
                active_window=SimpleNamespace(title="Antigravity - JarvisApp", process_name="Antigravity.exe"),
                screenshot_bytes=b"fake" if cap else None,
                cursor=SimpleNamespace(x=10, y=10),
            )

        def fake_intel(obs, q):
            return SimpleNamespace(
                cursor_target=SimpleNamespace(best_target=SimpleNamespace(label="Chat-bot"), confidence="HIGH"),
                ocr_lines=["Chat-bot"],
            )

        eng = DesktopContextEngine(perception_fn=fake_obs, screen_intel_fn=fake_intel)
        eng.refresh_desktop(capture_screen=True)
        res = eng.answer_query("Continue working on my project", project_hint="JarvisApp")
        self.assertEqual(res["route"], "clarification")
        self.assertIn("Chat-bot", res["answer"])

        # Duplicate execution prevention when task is IN_PROGRESS
        eng2 = DesktopContextEngine(perception_fn=lambda c: SimpleNamespace(active_window=None, screenshot_bytes=None))
        t = ExecutionTracker(s1).create_task("PHASE_0", "Active task", name="Active task")
        ExecutionTracker(s1).start_task(t["id"])
        cont = eng2.answer_query("Continue from where we stopped", project_hint="JarvisApp")
        self.assertIn("will not start a duplicate run", cont["answer"])

    def test_missing_evidence_and_action_discovery(self):
        eng = DesktopContextEngine(perception_fn=lambda c: None)
        res = eng.answer_query("Continue from where we stopped")
        self.assertIn("No active managed project", res["answer"])
        self.assertIn(eng.ctx.overall_confidence, ("LOW", "UNKNOWN"))

        reg = discover_actions(ROOT / "actions", logger=lambda *_: None)
        self.assertTrue(reg.has("context_awareness"))
        player = _MockPlayer()
        out = reg.run("context_awareness", {"action": "status"}, ctx={"player": player})
        self.assertTrue(bool(out))
        self.assertEqual(len(player.contents), 1)


if __name__ == "__main__":
    unittest.main()
