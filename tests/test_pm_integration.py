"""
tests/test_pm_integration.py — Integration tests for AutonomousRunnerV2,
actions/project_manager.py, ActionRegistry discovery, and end-to-end smoke test.
"""
from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import actions.project_manager as pm_action_mod
import core.pm.store as pm_store_mod
from core.action_loader import discover_actions
from core.pm import AutonomousRunnerV2, ExecutorRegistry, PMStore


class TestPMIntegration(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._orig_root = pm_store_mod.PM_ROOT
        pm_store_mod.PM_ROOT = Path(self._tmp.name) / "pm_projects"
        self.workdir = Path(self._tmp.name) / "smoke_ws"
        self.workdir.mkdir(parents=True, exist_ok=True)
        pm_action_mod._RUNNERS.clear()

    def tearDown(self):
        pm_action_mod._RUNNERS.clear()
        pm_store_mod.PM_ROOT = self._orig_root
        self._tmp.cleanup()

    def test_action_discovery_and_registry_invocation(self):
        logs = []
        registry = discover_actions(ROOT / "actions", logger=logs.append)
        self.assertTrue(registry.has("project_manager"))
        self.assertGreaterEqual(len(registry.names()), 10)

        # Invoke through real ActionRegistry API
        out_list = registry.run("project_manager", {"action": "list"})
        self.assertIn("no managed projects", out_list.lower())

        out_create = registry.run("project_manager", {
            "action": "create",
            "name": "RegApp",
            "goal": "Test registry integration",
        })
        self.assertIn("RegApp", out_create)

        out_status = registry.run("project_manager", {"action": "status", "project": "RegApp"})
        self.assertIn("RegApp", out_status)

        out_exec = registry.run("project_manager", {"action": "executors", "project": "RegApp"})
        self.assertIn("available live executors", out_exec.lower())

    def test_runner_v2_wiring_isolation_and_controls(self):
        pm_action_mod.project_manager({"action": "create", "name": "ProjA", "goal": "Goal A"})
        pm_action_mod.project_manager({"action": "create", "name": "ProjB", "goal": "Goal B"})

        st_a = pm_action_mod.project_manager({"action": "run_status", "project": "ProjA"})
        st_b = pm_action_mod.project_manager({"action": "run_status", "project": "ProjB"})
        self.assertIn("IDLE", st_a)
        self.assertIn("IDLE", st_b)

        # Verify V2 runner instances are cached and isolated per project
        self.assertEqual(len(pm_action_mod._RUNNERS), 2)
        for runner in pm_action_mod._RUNNERS.values():
            self.assertIsInstance(runner, AutonomousRunnerV2)

        # Pause / resume / cancel / recover target only ProjA
        p_res = pm_action_mod.project_manager({"action": "pause_run", "project": "ProjA"})
        self.assertIn("PAUSED", p_res)
        self.assertIn("IDLE", pm_action_mod.project_manager({"action": "run_status", "project": "ProjB"}))

        r_res = pm_action_mod.project_manager({"action": "resume_run", "project": "ProjA"})
        self.assertIn("RUNNING", r_res)

        rec_res = pm_action_mod.project_manager({"action": "recover_run", "project": "ProjA"})
        self.assertIn("PAUSED", rec_res)

        c_res = pm_action_mod.project_manager({"action": "cancel_run", "project": "ProjA"})
        self.assertIn("CANCELLED", c_res)

    def test_error_handling_and_false_success_prevention(self):
        # Unknown project
        res = pm_action_mod.project_manager({"action": "run_status", "project": "DoesNotExist"})
        self.assertIn("couldn't find", res.lower())

        # Create project with a phase and task, but NO executor attached
        pm_action_mod.project_manager({"action": "create", "name": "NoExecProj", "goal": "Test"})
        store = PMStore.find_project("NoExecProj")
        store.update_project(
            phases=[{"id": "PHASE_0", "name": "Init", "objective": "Init", "tasks": ["T1"], "dependencies": [], "status": "PENDING"}],
            current_phase="PHASE_0",
        )
        run_res = pm_action_mod.project_manager({
            "action": "run_phase",
            "project": "NoExecProj",
            "phase_id": "PHASE_0",
            "sync": True,
        })
        self.assertIn("BLOCKED", run_res)

    def test_safe_end_to_end_smoke_test_in_disposable_workspace(self):
        pm_action_mod.project_manager({"action": "create", "name": "SmokeProj", "goal": "Create calc.py"})
        store = PMStore.find_project("SmokeProj")
        store.update_project(
            phases=[
                {
                    "id": "PHASE_0",
                    "name": "Build",
                    "objective": "Create calc.py",
                    "dependencies": [],
                    "status": "PENDING",
                    "tasks": [
                        {
                            "id": "T_CALC",
                            "name": "Create calc.py",
                            "description": "Write add(a, b) function in calc.py",
                            "acceptance_criteria": ["calc.add(2, 3) == 5"],
                            "verify_cmd": [sys.executable, "-c", "import calc; assert calc.add(2, 3) == 5; print('SMOKE_OK')"],
                        }
                    ],
                }
            ],
            current_phase="PHASE_0",
        )

        # Inject a harmless mocked executor into the wired V2 runner
        runner = pm_action_mod._get_runner(store, workdir=str(self.workdir))
        runner.executor._executor_fn = lambda prompt, ctx: (
            (self.workdir / "calc.py").write_text("def add(a, b):\n    return a + b\n", encoding="utf-8"),
            {"executed": True, "summary": "Created calc.py"},
        )[1]

        out = pm_action_mod.project_manager({
            "action": "run_project",
            "project": "SmokeProj",
            "workdir": str(self.workdir),
            "sync": True,
        })
        self.assertIn("COMPLETED", out)
        self.assertTrue((self.workdir / "calc.py").exists())

        # Verify checkpoint & recovery consistency
        cp = runner.load_state()
        self.assertEqual(cp["status"], "COMPLETED")
        self.assertEqual(cp["completed_tasks"], ["PHASE_0:0"])
        self.assertTrue(cp["verification_result"]["passed"])
        self.assertIn("SMOKE_OK", cp["verification_result"]["output"])

        # Recover on a completed checkpoint is a safe no-op preserving state
        rec = runner.recover()
        self.assertEqual(rec["status"], "COMPLETED")
        self.assertEqual(rec["completed_tasks"], ["PHASE_0:0"])


if __name__ == "__main__":
    unittest.main()
