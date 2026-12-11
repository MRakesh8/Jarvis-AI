"""
tests/test_pm_phase4.py — Tests for Phase 4 Continuous Autonomous Project Execution.
"""
from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import core.pm.store as pm_store_mod
from core.pm import (
    AutonomousRunnerV2,
    BugTracker,
    PMStore,
    ProjectAuditor,
    SharedTaskBoard,
    TaskBoardEntry,
    WorkspaceIsolationPolicy,
)


class TestPhase4ContinuousExecution(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._orig_root = pm_store_mod.PM_ROOT
        pm_store_mod.PM_ROOT = Path(self._tmp.name) / "pm_projects"
        self.workdir = Path(self._tmp.name) / "e2e_ws"
        self.workdir.mkdir(parents=True, exist_ok=True)

    def tearDown(self):
        pm_store_mod.PM_ROOT = self._orig_root
        self._tmp.cleanup()

    def _make_project(self, phases: list) -> PMStore:
        store = PMStore.create_project("Phase4App", "Continuous execution test")
        store.update_project(phases=phases, current_phase=phases[0]["id"])
        return store

    def test_dependency_cycle_and_invalid_reference_detection(self):
        # Task cycle: T1 -> T2 -> T1
        store = self._make_project([
            {
                "id": "PHASE_0",
                "name": "Cycle",
                "objective": "Cycle",
                "dependencies": [],
                "status": "PENDING",
                "tasks": [
                    {"id": "T1", "name": "A", "depends_on": ["T2"]},
                    {"id": "T2", "name": "B", "depends_on": ["T1"]},
                ],
            }
        ])
        runner = AutonomousRunnerV2(store, executor_fn=lambda p, c: {"executed": True, "summary": "ok"})
        res = runner.run_project()
        self.assertEqual(res["status"], "BLOCKED")
        self.assertIn("cycle", res["error"].lower())

        # Invalid ref
        store2 = self._make_project([
            {
                "id": "PHASE_0",
                "name": "BadRef",
                "objective": "BadRef",
                "dependencies": ["PHASE_99"],
                "status": "PENDING",
                "tasks": ["T1"],
            }
        ])
        runner2 = AutonomousRunnerV2(store2, executor_fn=lambda p, c: {"executed": True, "summary": "ok"})
        res2 = runner2.run_project()
        self.assertEqual(res2["status"], "BLOCKED")
        self.assertIn("unknown phase", res2["error"].lower())

    def test_stop_after_current_task_and_run_limits(self):
        store = self._make_project([
            {
                "id": "PHASE_0",
                "name": "Multi",
                "objective": "Multi",
                "dependencies": [],
                "status": "PENDING",
                "tasks": ["T1", "T2", "T3"],
            }
        ])
        seen = []

        def exec_fn(prompt, ctx):
            seen.append(ctx["task_name"])
            if ctx["task_name"] == "T1":
                runner.stop_after_current_task()
            return {"executed": True, "summary": "ok"}

        runner = AutonomousRunnerV2(store, executor_fn=exec_fn)
        res = runner.run_project()
        self.assertEqual(res["status"], "PAUSED")
        self.assertTrue(res.get("stopped_after_task"))
        self.assertEqual(seen, ["T1"])

        # Resume completes T2 and T3
        res2 = runner.run_project()
        self.assertEqual(res2["status"], "COMPLETED")
        self.assertEqual(seen, ["T1", "T2", "T3"])

        # max_tasks_per_run limit
        store2 = PMStore.create_project("Phase4Lim", "Limit test")
        store2.update_project(
            phases=[{"id": "PHASE_0", "name": "Lim", "objective": "Lim", "dependencies": [], "status": "PENDING", "tasks": ["A", "B"]}],
            current_phase="PHASE_0",
        )
        runner2 = AutonomousRunnerV2(
            store2,
            executor_fn=lambda p, c: {"executed": True, "summary": "ok"},
            max_tasks_per_run=1,
        )
        r_lim = runner2.run_project()
        self.assertEqual(r_lim["status"], "PAUSED")
        self.assertEqual(r_lim["progress"]["completed_tasks"], 1)

    def test_stuck_task_repeated_executor_error_and_independent_continuation(self):
        store = self._make_project([
            {
                "id": "PHASE_0",
                "name": "Mixed",
                "objective": "Mixed",
                "dependencies": [],
                "status": "PENDING",
                "tasks": [
                    {"id": "T_FAIL", "name": "BrokenTask", "description": "Always fails"},
                    {"id": "T_OK", "name": "IndependentTask", "description": "Independent"},
                ],
            }
        ])
        calls = {"fail": 0, "ok": 0}

        def exec_fn(prompt, ctx):
            if ctx["task_name"] == "BrokenTask":
                calls["fail"] += 1
                return {"executed": False, "error": "Connection refused 127.0.0.1"}
            calls["ok"] += 1
            return {"executed": True, "summary": "ok"}

        runner = AutonomousRunnerV2(
            store,
            executor_fn=exec_fn,
            max_task_attempts=5,
            continue_on_independent=True,
        )
        res = runner.run_project()
        # T_FAIL stops at 3 attempts (initial + 2 repeats) instead of 5, and T_OK still runs!
        self.assertEqual(calls["fail"], 3)
        self.assertEqual(calls["ok"], 1)
        self.assertEqual(res["status"], "BLOCKED")

    def test_progress_callbacks_and_project_auditor(self):
        store = self._make_project([
            {"id": "PHASE_0", "name": "Audit", "objective": "Audit", "dependencies": [], "status": "PENDING", "tasks": ["T1"]}
        ])
        snapshots = []
        runner = AutonomousRunnerV2(
            store,
            executor_fn=lambda p, c: {"executed": True, "summary": "ok"},
            on_progress=snapshots.append,
        )
        res = runner.run_project()
        self.assertEqual(res["status"], "COMPLETED")
        self.assertTrue(len(snapshots) >= 1)
        self.assertEqual(res["audit"]["final_status"], "COMPLETE")

        # Critical open bug causes COMPLETE WITH LIMITATIONS
        BugTracker(store).report("Critical issue", "Broken auth", severity="CRITICAL")
        audit2 = ProjectAuditor(store, runner.checkpoint).audit(run_final_verify=False)
        self.assertFalse(audit2["passed"])
        self.assertEqual(audit2["final_status"], "COMPLETE WITH LIMITATIONS")

    def test_multi_agent_board_and_workspace_isolation(self):
        board = SharedTaskBoard()
        board.register(TaskBoardEntry(task_key="P0:0", phase_id="P0", title="Mod A"))
        board.register(TaskBoardEntry(task_key="P0:1", phase_id="P0", title="Mod B"))

        self.assertTrue(board.claim("P0:0", "agent-a", workspace_path="/ws/a", owned_files=["a.py"]))
        # Same workspace or file conflict rejected
        self.assertFalse(board.claim("P0:1", "agent-b", workspace_path="/ws/a", owned_files=["b.py"]))
        self.assertFalse(board.claim("P0:1", "agent-b", workspace_path="/ws/b", owned_files=["a.py"]))
        # Isolated workspace & disjoint files accepted
        self.assertTrue(board.claim("P0:1", "agent-b", workspace_path="/ws/b", owned_files=["b.py"]))
        self.assertEqual(WorkspaceIsolationPolicy.validate_isolation(board.list_entries()), [])

    def test_multi_task_dependent_e2e_smoke_test(self):
        store = self._make_project([
            {
                "id": "PHASE_0",
                "name": "Module",
                "objective": "Build mathutil",
                "dependencies": [],
                "status": "PENDING",
                "tasks": [
                    {
                        "id": "T1",
                        "name": "Create mathutil.py",
                        "description": "Create multiply(a, b)",
                    },
                    {
                        "id": "T2",
                        "name": "Create test_mathutil.py",
                        "description": "Create unit test for mathutil",
                        "depends_on": ["T1"],
                    },
                ],
            },
            {
                "id": "PHASE_1",
                "name": "Verification",
                "objective": "Run tests",
                "dependencies": ["PHASE_0"],
                "status": "PENDING",
                "tasks": [
                    {
                        "id": "T3",
                        "name": "Run mathutil tests",
                        "description": "Execute unittest",
                        "verify_cmd": [sys.executable, "-m", "unittest", "test_mathutil.py"],
                    }
                ],
            },
        ])
        order = []

        def exec_fn(prompt, ctx):
            order.append(ctx["task_name"])
            if ctx["task_name"] == "Create mathutil.py":
                (self.workdir / "mathutil.py").write_text("def multiply(a, b):\n    return a * b\n", encoding="utf-8")
            elif ctx["task_name"] == "Create test_mathutil.py":
                (self.workdir / "test_mathutil.py").write_text(
                    "import unittest\nfrom mathutil import multiply\n"
                    "class T(unittest.TestCase):\n"
                    "    def test_mul(self):\n        self.assertEqual(multiply(3, 4), 12)\n",
                    encoding="utf-8",
                )
            return {"executed": True, "summary": f"Completed {ctx['task_name']}"}

        runner = AutonomousRunnerV2(store, executor_fn=exec_fn, workdir=str(self.workdir))
        res = runner.run_project()
        self.assertEqual(res["status"], "COMPLETED")
        self.assertEqual(order, ["Create mathutil.py", "Create test_mathutil.py", "Run mathutil tests"])
        self.assertEqual(res["audit"]["final_status"], "COMPLETE")
        self.assertTrue((store.root / "reports" / "phase_FINAL.md").exists())


if __name__ == "__main__":
    unittest.main()
