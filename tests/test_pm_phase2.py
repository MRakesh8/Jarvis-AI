"""
tests/test_pm_phase2.py — Comprehensive tests for Phase 2 Autonomous Execution Engine.
"""
from __future__ import annotations

import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import core.pm.store as pm_store_mod
from core.pm.autonomous_runner import AutonomousRunnerV2, TaskSelector
from core.pm.bug_tracker import BugTracker
from core.pm.checkpoint_manager import CheckpointManager
from core.pm.progress_monitor import ProgressMonitor
from core.pm.store import PMStore
from core.pm.task_executor import SnapshotDiff, TaskExecutor, check_human_approval
from core.pm.verification_engine import VerificationEngine


class _MockPlayer:
    def __init__(self):
        self.logs = []
        self.contents = []

    def write_log(self, msg: str):
        self.logs.append(msg)

    def show_content(self, title: str, text: str):
        self.contents.append((title, text))


class TestPhase2AutonomousEngine(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._orig_root = pm_store_mod.PM_ROOT
        pm_store_mod.PM_ROOT = Path(self._tmp.name) / "pm_projects"
        self.workdir = Path(self._tmp.name) / "workspace"
        self.workdir.mkdir(parents=True, exist_ok=True)

    def tearDown(self):
        pm_store_mod.PM_ROOT = self._orig_root
        self._tmp.cleanup()

    def _make_project(self, phases: list) -> PMStore:
        store = PMStore.create_project("Phase2App", "Autonomous execution test")
        store.update_project(phases=phases, current_phase=phases[0]["id"])
        return store

    def test_task_selection_and_task_level_dependencies(self):
        phases = [
            {
                "id": "PHASE_0",
                "name": "Core",
                "objective": "Build core",
                "dependencies": [],
                "status": "PENDING",
                "tasks": [
                    {"id": "T1", "name": "Setup", "description": "Setup"},
                    {"id": "T2", "name": "Build", "description": "Build", "depends_on": ["T1"]},
                    {"id": "T3", "name": "Test", "description": "Test", "depends_on": ["T2"]},
                ],
            },
            {
                "id": "PHASE_1",
                "name": "Polish",
                "objective": "Polish",
                "dependencies": ["PHASE_0"],
                "status": "PENDING",
                "tasks": ["Docs"],
            },
        ]
        store = self._make_project(phases)
        cp = CheckpointManager(store)
        selector = TaskSelector(store, cp)

        t1 = selector.select_next_task()
        self.assertIsNotNone(t1)
        self.assertEqual(t1["id"], "T1")

        # Mark T1 in_progress -> T2 is still blocked by T1, so select_next_task returns None
        cp.mark_task_started(t1["key"], "TASK-1", "PHASE_0", "Setup", 1, "prompt")
        self.assertIsNone(selector.select_next_task())

        # Complete T1 -> T2 becomes eligible
        cp.mark_task_completed(t1["key"], "ok", {"passed": True})
        t2 = selector.select_next_task()
        self.assertEqual(t2["id"], "T2")

        # Complete T2 -> T3 becomes eligible
        cp.mark_task_completed(t2["key"], "ok", {"passed": True})
        t3 = selector.select_next_task()
        self.assertEqual(t3["id"], "T3")

    def test_full_autonomous_project_run_and_snapshot_diff(self):
        phases = [
            {
                "id": "PHASE_0",
                "name": "Init",
                "objective": "Create module",
                "dependencies": [],
                "status": "PENDING",
                "tasks": [
                    {
                        "id": "T_INIT",
                        "name": "Create app.py",
                        "description": "Write app.py",
                        "acceptance_criteria": ["app.py exists and compiles"],
                    }
                ],
            },
            {
                "id": "PHASE_1",
                "name": "Verify",
                "objective": "Run app",
                "dependencies": ["PHASE_0"],
                "status": "PENDING",
                "tasks": ["Final check"],
            },
        ]
        store = self._make_project(phases)
        player = _MockPlayer()

        def exec_fn(prompt, ctx):
            if ctx["task_name"] == "Create app.py":
                (self.workdir / "app.py").write_text("x = 42\nprint(x)\n", encoding="utf-8")
            return {"executed": True, "summary": f"Ran {ctx['task_name']}"}

        runner = AutonomousRunnerV2(
            store,
            executor_fn=exec_fn,
            verify_cmd=[sys.executable, "-c", "print('verified')"],
            workdir=str(self.workdir),
            player=player,
        )
        res = runner.run_project()
        self.assertEqual(res["status"], "COMPLETED")
        snap = runner.get_progress()
        self.assertEqual(snap["progress_pct"], 100)
        self.assertEqual(snap["completed_tasks"], 2)
        self.assertEqual(snap["verification_state"], "PASSED")
        self.assertTrue(len(player.logs) >= 2)
        self.assertTrue(len(player.contents) >= 1)

        # Verify SnapshotDiff detected app.py
        tasks = store.load_tasks()
        init_task = next(t for t in tasks if t["name"] == "Create app.py")
        self.assertIn("app.py", init_task["files_changed"])

    def test_duplicate_execution_prevention(self):
        store = self._make_project([
            {"id": "PHASE_0", "name": "Dup", "objective": "Dup", "tasks": ["T1"], "dependencies": [], "status": "PENDING"}
        ])
        entered = threading.Event()
        release = threading.Event()

        def slow_exec(prompt, ctx):
            entered.set()
            release.wait(timeout=2.0)
            return {"executed": True, "summary": "done"}

        executor = TaskExecutor(store, executor_fn=slow_exec)
        results = {}

        def t1():
            results["first"] = executor.execute("PHASE_0:0", "p", {})

        th = threading.Thread(target=t1)
        th.start()
        self.assertTrue(entered.wait(timeout=2.0))

        second = executor.execute("PHASE_0:0", "p", {})
        self.assertFalse(second["executed"])
        self.assertTrue(second["duplicate"])

        release.set()
        th.join(timeout=2.0)
        self.assertTrue(results["first"]["executed"])

    def test_checkpoint_persistence_and_crash_recovery(self):
        phases = [
            {
                "id": "PHASE_0",
                "name": "CrashTest",
                "objective": "Recover",
                "tasks": ["T1", "T2"],
                "dependencies": [],
                "status": "PENDING",
            }
        ]
        store = self._make_project(phases)
        cp = CheckpointManager(store)

        # Simulate T1 completed, T2 crashed mid-flight
        cp.mark_task_completed("PHASE_0:0", "T1 ok", {"passed": True})
        cp.mark_task_started("PHASE_0:1", "TASK-2", "PHASE_0", "T2", 1, "prompt for T2")

        recovered = cp.recover()
        self.assertEqual(recovered["status"], "PAUSED")
        self.assertEqual(recovered["in_progress_tasks"], [])
        self.assertEqual(recovered["interrupted_recovery_count"], 1)
        self.assertEqual(recovered["completed_tasks"], ["PHASE_0:0"])

        # Now run_project resumes and only executes T2
        seen = []

        def exec_fn(prompt, ctx):
            seen.append(ctx["task_name"])
            return {"executed": True, "summary": "T2 ok"}

        runner = AutonomousRunnerV2(store, executor_fn=exec_fn)
        res = runner.run_project()
        self.assertEqual(res["status"], "COMPLETED")
        self.assertEqual(seen, ["T2"])

    def test_bug_fix_loop_with_regression_and_lesson_recording(self):
        phases = [
            {"id": "PHASE_0", "name": "Fix", "objective": "Fix bug", "tasks": ["Implement"], "dependencies": [], "status": "PENDING"}
        ]
        store = self._make_project(phases)
        flag = self.workdir / "fixed.txt"
        reg_flag = self.workdir / "reg_ok.txt"
        reg_flag.write_text("ok", encoding="utf-8")

        def exec_fn(prompt, ctx):
            if ctx.get("is_fix"):
                flag.write_text("fixed", encoding="utf-8")
            return {"executed": True, "summary": "Applied code"}

        verify_script = f"import pathlib, sys; sys.exit(0 if pathlib.Path(r'{flag}').exists() else 1)"
        reg_script = f"import pathlib, sys; sys.exit(0 if pathlib.Path(r'{reg_flag}').exists() else 1)"

        runner = AutonomousRunnerV2(
            store,
            executor_fn=exec_fn,
            verify_cmd=[sys.executable, "-c", verify_script],
            regression_cmd=[sys.executable, "-c", reg_script],
            workdir=str(self.workdir),
            max_fix_attempts=3,
        )
        res = runner.run_phase("PHASE_0")
        self.assertEqual(res["status"], "COMPLETED")
        bugs = BugTracker(store).summary()
        self.assertEqual(bugs["verified"], 1)
        self.assertEqual(bugs["open"], 0)
        self.assertEqual(len(store.load_lessons()), 1)

    def test_repeated_identical_failure_stops_loop_and_blocks(self):
        phases = [
            {"id": "PHASE_0", "name": "Loop", "objective": "Stop loop", "tasks": ["Broken"], "dependencies": [], "status": "PENDING"}
        ]
        store = self._make_project(phases)
        calls = {"n": 0}

        def useless_exec(prompt, ctx):
            calls["n"] += 1
            return {"executed": True, "summary": "No real fix"}

        runner = AutonomousRunnerV2(
            store,
            executor_fn=useless_exec,
            verify_cmd=[sys.executable, "-c", "import sys; print('AssertionError: always fails'); sys.exit(1)"],
            max_task_attempts=3,
            max_fix_attempts=5,
        )
        res = runner.run_phase("PHASE_0")
        self.assertEqual(res["status"], "BLOCKED")
        # Initial attempt (1) + 2 identical fix attempts before loop breaker stops (total 3)
        self.assertEqual(calls["n"], 3)
        bugs = store.load_bugs()
        self.assertEqual(bugs[0]["status"], "BLOCKED")
        self.assertEqual(runner.load_state()["status"], "BLOCKED")

    def test_verification_catches_python_syntax_error(self):
        bad_file = self.workdir / "broken.py"
        bad_file.write_text("def foo(:\n  pass\n", encoding="utf-8")
        verifier = VerificationEngine(workdir=str(self.workdir))
        res = verifier.verify_task(files_changed=["broken.py"])
        self.assertFalse(res["passed"])
        self.assertTrue(any("Syntax error" in i for i in res["inspection"]["issues"]))

    def test_pause_resume_cancel_and_invalid_states(self):
        phases = [
            {"id": "PHASE_0", "name": "Control", "objective": "Ctrl", "tasks": ["T1", "T2"], "dependencies": [], "status": "PENDING"}
        ]
        store = self._make_project(phases)

        def exec_fn(prompt, ctx):
            if ctx["task_name"] == "T1":
                runner.pause()
                threading.Timer(0.12, runner.resume).start()
            return {"executed": True, "summary": "ok"}

        runner = AutonomousRunnerV2(store, executor_fn=exec_fn)
        res = runner.run_phase("PHASE_0")
        self.assertEqual(res["status"], "COMPLETED")

        # Cancel preserves state cleanly
        st = runner.cancel()
        self.assertEqual(st["status"], "CANCELLED")

        # Missing phase returns FAILED
        bad = runner.run_phase("NON_EXISTENT")
        self.assertEqual(bad["status"], "FAILED")

        # Invalid status rejected
        with self.assertRaises(ValueError):
            CheckpointManager(store).save(status="BOGUS_STATUS")

    def test_human_approval_gates(self):
        self.assertIsNone(check_human_approval({"name": "Write unit tests", "description": "Add pytest"}))
        self.assertIsNotNone(check_human_approval({"name": "Update api_key_change", "description": "Rotate secret"}))
        self.assertIsNotNone(check_human_approval({"name": "Run production_deploy", "description": "Deploy live"}))

        phases = [
            {
                "id": "PHASE_0",
                "name": "Risk",
                "objective": "Deploy",
                "tasks": [{"name": "Run production_deploy", "description": "Push to prod"}],
                "dependencies": [],
                "status": "PENDING",
            }
        ]
        store = self._make_project(phases)
        runner = AutonomousRunnerV2(store, executor_fn=lambda p, c: {"executed": True, "summary": "ok"})
        res = runner.run_phase("PHASE_0", approval_granted=False)
        self.assertEqual(res["status"], "NEEDS_APPROVAL")

        res_ok = runner.run_phase("PHASE_0", approval_granted=True)
        self.assertEqual(res_ok["status"], "COMPLETED")

    def test_no_executor_never_claims_false_success(self):
        phases = [
            {"id": "PHASE_0", "name": "NoExec", "objective": "Test", "tasks": ["T1"], "dependencies": [], "status": "PENDING"}
        ]
        store = self._make_project(phases)
        runner = AutonomousRunnerV2(store, max_task_attempts=1)
        res = runner.run_phase("PHASE_0")
        self.assertEqual(res["status"], "BLOCKED")
        self.assertIn("No live executor_fn", res["error"])


if __name__ == "__main__":
    unittest.main()
