"""
tests/test_pm_system.py — Unit and integration tests for JARVIS Project Management System.

Uses unittest and a temporary directory for PM_ROOT so production data is never touched.
Mocks core.gemini.as_json for deterministic offline testing of spec/roadmap generation
and also tests fallback behavior when the LLM returns None.
"""
from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from unittest.mock import patch

# Ensure project root is on sys.path
ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import core.pm.store as pm_store_mod
from core.pm import (
    BugTracker,
    EnvManager,
    ExecutionTracker,
    LessonsDB,
    PMSession,
    PMStore,
    PhaseReporter,
    PromptEngine,
)
from actions.project_manager import TOOL, project_manager


class TestPMSystem(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._orig_root = pm_store_mod.PM_ROOT
        pm_store_mod.PM_ROOT = Path(self._tmp.name)

    def tearDown(self):
        pm_store_mod.PM_ROOT = self._orig_root
        self._tmp.cleanup()

    def test_project_creation_and_persistence(self):
        store = PMStore.create_project("Test App", "Build a test CLI")
        self.assertTrue(store.root.exists())

        # Reload from a fresh PMStore instance
        reloaded = PMStore.find_project("Test App")
        self.assertIsNotNone(reloaded)
        self.assertEqual(reloaded.project_id, store.project_id)
        data = reloaded.load_project()
        self.assertEqual(data["name"], "Test App")
        self.assertEqual(data["goal"], "Build a test CLI")
        self.assertEqual(data["status"], "REQUIREMENTS")

        listed = PMStore.list_projects()
        self.assertEqual(len(listed), 1)
        self.assertEqual(listed[0]["name"], "Test App")

    def test_requirements_interview_flow(self):
        store = PMStore.create_project("Interview App", "Goal")
        session = PMSession(store)

        group, q = session.get_next_question()
        self.assertEqual(group, "purpose")
        self.assertIn("problem", q.lower())

        next_q = session.record_answer("purpose", "Automate daily builds")
        self.assertEqual(session.current_interview_group(), "users")
        self.assertTrue(len(next_q) > 0)

        # Skip ui_ux after advancing to it
        for grp in ("users", "platform", "features"):
            session.record_answer(grp, f"Answer for {grp}")
        self.assertEqual(session.current_interview_group(), "ui_ux")
        session.skip_group("ui_ux")
        self.assertEqual(session.current_interview_group(), "technology")

        # Complete remaining groups
        while not session.is_interview_complete():
            g, _ = session.get_next_question()
            session.record_answer(g, f"Answer for {g}")

        self.assertTrue(session.is_interview_complete())
        summary = session.requirements_summary()
        self.assertIn("Automate daily builds", summary)
        self.assertNotIn("(skipped)", summary)

    def test_spec_and_roadmap_generation_and_fallback(self):
        store = PMStore.create_project("Spec App", "Build a REST API")
        session = PMSession(store)
        session.record_answer("purpose", "Fast API service")

        # Test fallback when LLM returns None
        with patch("core.gemini.as_json", return_value=None):
            spec = session.generate_specification()
            self.assertEqual(spec["project_name"], "Spec App")
            self.assertIn("_note", spec)

            roadmap = session.generate_roadmap()
            self.assertGreaterEqual(len(roadmap), 3)
            self.assertEqual(roadmap[0]["id"], "PHASE_0")

        # Test normal LLM response
        mock_spec = {
            "project_name": "Spec App",
            "objective": "Provide REST API",
            "platform": "Backend API",
            "tech_stack": {"backend": "FastAPI"},
            "functional_requirements": ["FR-1: Health endpoint"],
        }
        mock_roadmap = [
            {
                "id": "PHASE_0",
                "name": "Audit",
                "objective": "Check env",
                "tasks": ["Inspect workspace"],
                "acceptance_criteria": ["Workspace verified"],
                "testing_requirements": ["Env check"],
                "status": "PENDING",
            }
        ]
        with patch("core.gemini.as_json", side_effect=[mock_spec, mock_roadmap]):
            spec = session.generate_specification()
            self.assertEqual(spec["objective"], "Provide REST API")
            roadmap = session.generate_roadmap()
            self.assertEqual(len(roadmap), 1)
            self.assertEqual(roadmap[0]["name"], "Audit")

        session.advance_phase("PHASE_0", "COMPLETED")
        self.assertEqual(session.calculate_progress(), 100)

    def test_execution_tracker_and_prompt_engine(self):
        store = PMStore.create_project("Prompt App", "Build tracker")
        session = PMSession(store)
        with patch("core.gemini.as_json", return_value=None):
            session.generate_roadmap()

        # Record a high-confidence lesson to verify prompt injection
        ldb = LessonsDB(store)
        ldb.record(
            failure="Qt widget created on worker thread",
            root_cause="Direct QWidget instantiation outside main thread",
            corrective_action="Use player.show_content()",
            verification="Tested in GUI",
            reusable_lesson="Never create Qt widgets on worker threads.",
            confidence="HIGH",
        )

        pe = PromptEngine(store)
        prompt = pe.generate_task_prompt(
            "Build module",
            "Create core module",
            "PHASE_1",
            requirements=["Must be thread-safe"],
            acceptance=["Unit tests pass"],
        )
        self.assertIn("Build module", prompt)
        self.assertIn("Never create Qt widgets on worker threads.", prompt)
        self.assertIn("Must be thread-safe", prompt)

        et = ExecutionTracker(store)
        tasks = et.list_tasks("PHASE_1")
        self.assertEqual(len(tasks), 1)
        tid = tasks[0]["id"]
        et.start_task(tid)
        et.complete_task(tid, "Done", files_changed=["a.py"], test_results="1 passed")
        summary = et.summary()
        self.assertEqual(summary["COMPLETED"], 1)

        bug_prompt = pe.generate_bug_fix_prompt(
            "BUG-0001", "Crash on None", "Crashes when player is None",
            "Missing null check", ["actions/project_manager.py"], "Add if player is not None",
        )
        self.assertIn("BUG-0001", bug_prompt)

    def test_bug_tracker_lifecycle(self):
        store = PMStore.create_project("Bug App", "Test bugs")
        bt = BugTracker(store)
        bug = bt.report("Null pointer", "Crashes on empty input", "CRITICAL", phase="PHASE_1")
        self.assertEqual(bug["id"], "BUG-0001")
        self.assertEqual(bug["status"], "OPEN")
        self.assertEqual(len(bt.critical_bugs()), 1)

        bt.investigate("BUG-0001", "Missing check", "Add guard")
        bt.start_fix("BUG-0001")
        bt.mark_fixed("BUG-0001", "Added guard")
        bt.verify("BUG-0001", "Unit test passed")

        s = bt.summary()
        self.assertEqual(s["open"], 0)
        self.assertEqual(s["verified"], 1)
        self.assertIn("BUG-0001", bt.format_bug_list())

    def test_reporter_and_env_manager(self):
        store = PMStore.create_project("Report App", "Test reporting")
        env = EnvManager(store).setup_environment("AUTO_DETECT")
        self.assertEqual(env["type"], "STANDARD_ANTIGRAVITY")
        self.assertFalse(env["capabilities"]["gui_click_type"])
        self.assertTrue(env["capabilities"]["file_read_write"])

        rep = PhaseReporter(store)
        md = rep.phase_report(
            phase_id="PHASE_1",
            status="COMPLETED",
            work_done="Implemented core modules",
            files_changed=["core/pm/store.py"],
            tests_run="unittest",
            test_results="All passed",
            bugs_found=[],
            bugs_fixed=[],
            remaining="None",
            ac_results={"Core modules exist": "PASS"},
        )
        self.assertIn("Implemented core modules", md)
        self.assertEqual(store.load_report("PHASE_1"), md)

        final_md = rep.final_report(
            features_implemented=["PM Core"],
            final_status="COMPLETE AND VERIFIED",
            recommendation="READY TO USE",
        )
        self.assertIn("COMPLETE AND VERIFIED", final_md)
        self.assertEqual(store.load_report("FINAL"), final_md)

    def test_action_tool_and_error_handling(self):
        self.assertEqual(TOOL["name"], "project_manager")
        self.assertTrue(callable(TOOL["handler"]))

        # Create via action
        res = project_manager({"action": "create", "name": "VoiceApp", "goal": "Voice test"})
        self.assertIn("VoiceApp", res)

        # List via action
        res_list = project_manager({"action": "list"})
        self.assertIn("VoiceApp", res_list)

        # Status via action
        res_status = project_manager({"action": "status", "project": "VoiceApp"})
        self.assertIn("VoiceApp", res_status)

        # Missing project error handling (never raises)
        res_missing = project_manager({"action": "status", "project": "NonExistentProject"})
        self.assertIn("couldn't find", res_missing.lower())

        # Unknown action error handling
        res_unknown = project_manager({"action": "does_not_exist", "project": "VoiceApp"})
        self.assertIn("unknown", res_unknown.lower())

        # Non-dict parameters never raise
        res_none = project_manager(None)  # type: ignore[arg-type]
        self.assertIsInstance(res_none, str)

    def test_path_safety_and_corruption_recovery(self):
        with self.assertRaises(ValueError):
            PMStore("../escape")
        with self.assertRaises(ValueError):
            PMStore("a/b")

        store = PMStore.create_project("CorruptApp", "Test recovery")
        proj_file = store.root / "project.json"
        proj_file.write_text("{bad json", encoding="utf-8")
        loaded = store.load_project()
        self.assertEqual(loaded, {})
        broken_files = list(store.root.glob("project.json.broken-*"))
        self.assertEqual(len(broken_files), 1)


if __name__ == "__main__":
    unittest.main()
