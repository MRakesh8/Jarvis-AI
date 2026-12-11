"""
tests/test_pm_runner.py — Tests for Phase 2 AutonomousRunner and runner actions.
"""
from __future__ import annotations

import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import core.pm.store as pm_store_mod
from core.pm import AutonomousRunner, BugTracker, PMSession, PMStore
from actions.project_manager import project_manager


class TestPMRunner(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._orig_root = pm_store_mod.PM_ROOT
        pm_store_mod.PM_ROOT = Path(self._tmp.name)

    def tearDown(self):
        pm_store_mod.PM_ROOT = self._orig_root
        self._tmp.cleanup()

    def _make_project_with_phases(self, phases: list) -> PMStore:
        store = PMStore.create_project("RunnerApp", "Test runner")
        store.update_project(phases=phases, current_phase=phases[0]["id"])
        return store

    def test_dependency_blocking_and_sequential_execution(self):
        phases = [
            {"id": "PHASE_0", "name": "Init", "objective": "Setup", "tasks": ["Task A"], "dependencies": [], "status": "PENDING"},
            {"id": "PHASE_1", "name": "Build", "objective": "Build", "tasks": ["Task B"], "dependencies": ["PHASE_0"], "status": "PENDING"},
        ]
        store = self._make_project_with_phases(phases)

        def ok_exec(prompt, ctx):
            return {"executed": True, "summary": f"Ran {ctx['task_name']}", "files_changed": ["x.py"]}

        runner = AutonomousRunner(
            store,
            executor_fn=ok_exec,
            verify_cmd=[sys.executable, "-c", "print('ok')"],
        )

        # PHASE_1 must be blocked before PHASE_0 completes
        blocked = runner.run_phase("PHASE_1")
        self.assertEqual(blocked["status"], "BLOCKED")

        # Run PHASE_0
        res0 = runner.run_phase("PHASE_0")
        self.assertEqual(res0["status"], "COMPLETED")
        self.assertTrue((store.root / "reports" / "phase_PHASE_0.md").exists())

        # Now PHASE_1 can run
        res1 = runner.run_phase("PHASE_1")
        self.assertEqual(res1["status"], "COMPLETED")
        self.assertEqual(PMSession(store).calculate_progress(), 100)

    def test_bug_detection_and_fix_retry_loop(self):
        phases = [
            {"id": "PHASE_0", "name": "FixLoop", "objective": "Test fix", "tasks": ["Task 1"], "dependencies": [], "status": "PENDING"},
        ]
        store = self._make_project_with_phases(phases)
        calls = {"count": 0}
        flag_file = Path(self._tmp.name) / "fixed.flag"

        def fixing_exec(prompt, ctx):
            calls["count"] += 1
            if ctx.get("is_fix"):
                flag_file.write_text("fixed", encoding="utf-8")
            return {"executed": True, "summary": "Applied change", "files_changed": ["app.py"]}

        verify_script = f"import pathlib, sys; sys.exit(0 if pathlib.Path(r'{flag_file}').exists() else 1)"
        runner = AutonomousRunner(
            store,
            executor_fn=fixing_exec,
            verify_cmd=[sys.executable, "-c", verify_script],
            max_fix_attempts=2,
        )
        res = runner.run_phase("PHASE_0")
        self.assertEqual(res["status"], "COMPLETED")
        self.assertEqual(calls["count"], 2)  # initial + 1 fix
        bugs = BugTracker(store).summary()
        self.assertEqual(bugs["verified"], 1)
        self.assertEqual(bugs["open"], 0)
        self.assertEqual(len(store.load_lessons()), 1)

    def test_human_approval_gate(self):
        phases = [
            {
                "id": "PHASE_0",
                "name": "Deploy",
                "objective": "Deploy",
                "tasks": [{"name": "Run production_db migration", "description": "Drop old tables"}],
                "dependencies": [],
                "status": "PENDING",
            }
        ]
        store = self._make_project_with_phases(phases)
        runner = AutonomousRunner(store, executor_fn=lambda p, c: {"executed": True, "summary": "ok"})

        res = runner.run_phase("PHASE_0", approval_granted=False)
        self.assertEqual(res["status"], "NEEDS_APPROVAL")
        self.assertEqual(runner.load_state()["status"], "NEEDS_APPROVAL")

        # When approval is granted, it proceeds
        res_ok = runner.run_phase("PHASE_0", approval_granted=True)
        self.assertEqual(res_ok["status"], "COMPLETED")

    def test_pause_resume_and_cancel_and_checkpoint_recovery(self):
        phases = [
            {"id": "PHASE_0", "name": "Multi", "objective": "Multi", "tasks": ["T1", "T2"], "dependencies": [], "status": "PENDING"},
        ]
        store = self._make_project_with_phases(phases)
        seen = []

        def slow_exec(prompt, ctx):
            seen.append(ctx["task_name"])
            if ctx["task_name"] == "T1":
                runner.pause()
                # Schedule resume from another thread
                threading.Timer(0.15, runner.resume).start()
            return {"executed": True, "summary": "ok"}

        runner = AutonomousRunner(store, executor_fn=slow_exec)
        res = runner.run_phase("PHASE_0")
        self.assertEqual(res["status"], "COMPLETED")
        self.assertEqual(seen, ["T1", "T2"])

        # Cancel test
        runner.cancel()
        self.assertEqual(runner.load_state()["status"], "CANCELLED")

    def test_runner_actions_never_claim_false_success(self):
        project_manager({"action": "create", "name": "ActRunner", "goal": "Test"})
        st = project_manager({"action": "run_status", "project": "ActRunner"})
        self.assertIn("IDLE", st)

        # Default executor refuses to claim execution without a live executor
        res = project_manager({"action": "run_phase", "project": "ActRunner", "phase_id": "PHASE_0", "sync": True})
        self.assertIn("FAILED", res)


if __name__ == "__main__":
    unittest.main()
