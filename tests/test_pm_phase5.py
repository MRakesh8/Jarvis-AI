"""
tests/test_pm_phase5.py — Tests for Phase 5 Safe Two-Worker Parallel Execution.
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
from core.pm import (
    AutonomousRunnerV2,
    PMStore,
    ParallelOrchestrator,
    SharedTaskBoard,
    TaskBoardEntry,
    WorkspaceIsolator,
)


class TestPhase5ParallelExecution(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._orig_root = pm_store_mod.PM_ROOT
        pm_store_mod.PM_ROOT = Path(self._tmp.name) / "pm_projects"
        self.workdir = Path(self._tmp.name) / "base_ws"
        self.workdir.mkdir(parents=True, exist_ok=True)

    def tearDown(self):
        pm_store_mod.PM_ROOT = self._orig_root
        self._tmp.cleanup()

    def _make_project(self, name: str, phases: list) -> PMStore:
        store = PMStore.create_project(name, "Parallel execution test")
        store.update_project(phases=phases, current_phase=phases[0]["id"])
        return store

    def test_concurrent_two_worker_execution_and_dependent_sequential_task(self):
        store = self._make_project("ParConc", [
            {
                "id": "PHASE_0",
                "name": "Build",
                "objective": "Parallel modules + integration test",
                "dependencies": [],
                "status": "PENDING",
                "tasks": [
                    {"id": "T1", "name": "Build mod_a", "owned_files": ["mod_a.py"]},
                    {"id": "T2", "name": "Build mod_b", "owned_files": ["mod_b.py"]},
                    {
                        "id": "T3",
                        "name": "Build test_ab",
                        "depends_on": ["T1", "T2"],
                        "owned_files": ["test_ab.py"],
                        "verify_cmd": [sys.executable, "-m", "unittest", "test_ab.py"],
                    },
                ],
            }
        ])

        barrier = threading.Barrier(2, timeout=3.0)
        seen_workspaces = {}

        def exec_fn(prompt, ctx):
            tname = ctx["task_name"]
            ws = Path(ctx["workdir"])
            seen_workspaces[tname] = str(ws)
            if tname in ("Build mod_a", "Build mod_b"):
                # Proves both workers are running truly concurrently!
                barrier.wait()
            if tname == "Build mod_a":
                (ws / "mod_a.py").write_text("def a(): return 10\n", encoding="utf-8")
            elif tname == "Build mod_b":
                (ws / "mod_b.py").write_text("def b(): return 20\n", encoding="utf-8")
            elif tname == "Build test_ab":
                (ws / "test_ab.py").write_text(
                    "import unittest\nfrom mod_a import a\nfrom mod_b import b\n"
                    "class T(unittest.TestCase):\n"
                    "    def test_sum(self): self.assertEqual(a() + b(), 30)\n",
                    encoding="utf-8",
                )
            return {"executed": True, "summary": f"Done {tname}"}

        orch = ParallelOrchestrator(store, workdir=self.workdir, executor_fn=exec_fn, max_workers=5)
        self.assertEqual(orch.max_workers, 2)  # Max worker limit enforced!

        res = orch.run_project()
        self.assertEqual(res["status"], "COMPLETED")
        self.assertNotEqual(seen_workspaces["Build mod_a"], seen_workspaces["Build mod_b"])
        self.assertTrue((self.workdir / "mod_a.py").exists())
        self.assertTrue((self.workdir / "mod_b.py").exists())
        self.assertTrue((self.workdir / "test_ab.py").exists())
        self.assertEqual(res["integration"]["status"], "VERIFIED")
        self.assertEqual(res["audit"]["final_status"], "COMPLETE")

    def test_duplicate_claim_and_overlapping_file_ownership_fallback(self):
        board = SharedTaskBoard()
        board.register(TaskBoardEntry(task_key="P0:0", phase_id="P0", title="A", owned_files=["shared.py"]))
        board.register(TaskBoardEntry(task_key="P0:1", phase_id="P0", title="B", owned_files=["shared.py"]))

        # Select parallel pair must fall back to 1 task because owned_files overlap
        pair = board.select_parallel_pair(max_workers=2)
        self.assertEqual(len(pair), 1)

        # Duplicate claim prevented
        self.assertTrue(board.claim("P0:0", "worker-a", workspace_path="/tmp/a"))
        self.assertFalse(board.claim("P0:0", "worker-b", workspace_path="/tmp/b"))

    def test_worker_a_failure_while_worker_b_continues(self):
        store = self._make_project("ParFailIsol", [
            {
                "id": "PHASE_0",
                "name": "Mixed",
                "objective": "One fails, one succeeds",
                "dependencies": [],
                "status": "PENDING",
                "tasks": [
                    {"id": "TA", "name": "Task A", "owned_files": ["a.py"]},
                    {"id": "TB", "name": "Task B", "owned_files": ["b.py"]},
                ],
            }
        ])

        def exec_fn(prompt, ctx):
            ws = Path(ctx["workdir"])
            if ctx["task_name"] == "Task A":
                return {"executed": False, "error": "Simulated failure in A"}
            (ws / "b.py").write_text("ok = True\n", encoding="utf-8")
            return {"executed": True, "summary": "Task B ok"}

        orch = ParallelOrchestrator(
            store,
            workdir=self.workdir,
            executor_fn=exec_fn,
            max_task_attempts=2,
            continue_on_independent=True,
        )
        res = orch.run_project()
        self.assertEqual(res["status"], "BLOCKED")
        # Worker B's file was still safely integrated!
        self.assertTrue((self.workdir / "b.py").exists())
        cp = orch.checkpoint.load()
        self.assertIn("PHASE_0:1", cp["completed_tasks"])
        self.assertIn("PHASE_0:0", cp["blocked_tasks"])

    def test_integration_conflict_detection_blocks_unsafe_merge(self):
        isolator = WorkspaceIsolator(self.workdir)
        try:
            w1 = isolator.provision("worker-a")
            w2 = isolator.provision("worker-b")
            (w1 / "app.py").write_text("v = 1\n", encoding="utf-8")
            (w2 / "app.py").write_text("v = 2\n", encoding="utf-8")

            res = isolator.integrate([
                {"worker_id": "worker-a", "workspace": str(w1), "owned_files": ["app.py"], "files_changed": ["app.py"]},
                {"worker_id": "worker-b", "workspace": str(w2), "owned_files": ["app.py"], "files_changed": ["app.py"]},
            ])
            self.assertFalse(res["ok"])
            self.assertTrue(any("Integration conflict" in c for c in res["conflicts"]))
            self.assertFalse((self.workdir / "app.py").exists())
        finally:
            isolator.cleanup()

    def test_pause_resume_cancel_rate_limit_and_recovery(self):
        store = self._make_project("ParCtrl", [
            {
                "id": "PHASE_0",
                "name": "Ctrl",
                "objective": "Ctrl",
                "dependencies": [],
                "status": "PENDING",
                "tasks": [
                    {"id": "T1", "name": "T1", "owned_files": ["f1.py"]},
                    {"id": "T2", "name": "T2", "owned_files": ["f2.py"]},
                ],
            }
        ])

        def rate_limit_exec(prompt, ctx):
            return {"executed": False, "error": "429 RESOURCE_EXHAUSTED rate limit"}

        orch = ParallelOrchestrator(store, workdir=self.workdir, executor_fn=rate_limit_exec)
        res = orch.run_project()
        self.assertEqual(res["status"], "PAUSED")
        self.assertEqual(res.get("reason"), "RATE_LIMITED")

        # Pause / Resume / Cancel / Recover
        self.assertEqual(orch.pause()["status"], "PAUSED")
        self.assertEqual(orch.resume()["status"], "RUNNING")
        self.assertEqual(orch.recover()["status"], "PAUSED")
        self.assertEqual(orch.cancel()["status"], "CANCELLED")

    def test_no_false_success_without_executor(self):
        store = self._make_project("ParNoExec", [
            {
                "id": "PHASE_0",
                "name": "NoExec",
                "objective": "NoExec",
                "dependencies": [],
                "status": "PENDING",
                "tasks": [{"id": "T1", "name": "T1", "owned_files": ["x.py"]}],
            }
        ])
        orch = ParallelOrchestrator(store, workdir=self.workdir, max_task_attempts=1, continue_on_independent=False)
        res = orch.run_project()
        self.assertEqual(res["status"], "BLOCKED")

    def test_measured_sequential_vs_parallel_timing(self):
        tasks = [
            {"id": "T1", "name": "Slow A", "owned_files": ["sa.py"]},
            {"id": "T2", "name": "Slow B", "owned_files": ["sb.py"]},
        ]

        def timed_exec(prompt, ctx):
            time.sleep(0.25)
            ws = Path(ctx.get("workdir") or self.workdir)
            fname = "sa.py" if ctx["task_name"] == "Slow A" else "sb.py"
            (ws / fname).write_text("x = 1\n", encoding="utf-8")
            return {"executed": True, "summary": "ok"}

        seq_store = self._make_project("SeqBench", [{"id": "PHASE_0", "name": "S", "objective": "S", "dependencies": [], "status": "PENDING", "tasks": tasks}])
        seq_ws = self.workdir / "seq"
        seq_ws.mkdir(exist_ok=True)
        t0 = time.monotonic()
        seq_res = AutonomousRunnerV2(seq_store, executor_fn=timed_exec, workdir=str(seq_ws)).run_project()
        seq_dur = time.monotonic() - t0
        self.assertEqual(seq_res["status"], "COMPLETED")

        par_store = self._make_project("ParBench", [{"id": "PHASE_0", "name": "P", "objective": "P", "dependencies": [], "status": "PENDING", "tasks": tasks}])
        par_ws = self.workdir / "par"
        par_ws.mkdir(exist_ok=True)
        t1 = time.monotonic()
        par_res = ParallelOrchestrator(par_store, workdir=par_ws, executor_fn=timed_exec).run_project()
        par_dur = time.monotonic() - t1
        self.assertEqual(par_res["status"], "COMPLETED")
        self.assertLess(par_dur, seq_dur)


if __name__ == "__main__":
    unittest.main()
