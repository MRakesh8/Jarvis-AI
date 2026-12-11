"""
tests/test_pm_phase12_workflow.py — Phase 12 JARVIS <-> Antigravity Autonomous Project Workflow tests.
"""
from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import actions.project_manager as pm_action
import core.pm.store as pm_store_mod
from core.pm import (
    BugTracker,
    CheckpointManager,
    PMStore,
    ProjectCompletionEngine,
    ProjectControlCenterService,
)


class _DummyContextEngine:
    def __init__(self, *, conflicts=None, pm_project_id="", workspace_verified=False, workspace_path=""):
        self.ctx = SimpleNamespace(
            conflicts=list(conflicts or []),
            project=SimpleNamespace(
                pm_project_id=pm_project_id,
                workspace_verified=workspace_verified,
                workspace_path=workspace_path,
            ),
        )

    def refresh_desktop(self, capture_screen: bool = False):
        return self.ctx

    def refresh_project_and_tasks(self, project_hint: str = ""):
        return self.ctx


class TestPhase12Workflow(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._orig_root = pm_store_mod.PM_ROOT
        pm_store_mod.PM_ROOT = Path(self._tmp.name) / "pm_projects"
        self.ws = Path(self._tmp.name) / "demo_ws"
        self.ws.mkdir(parents=True, exist_ok=True)
        (self.ws / "README.md").write_text("# Demo WS\n", encoding="utf-8")
        (self.ws / "calc.py").write_text(
            "# TODO: implement sub\ndef sub(a, b): return 0\n",
            encoding="utf-8",
        )
        (self.ws / "test_calc.py").write_text(
            "import unittest\nfrom calc import sub\n"
            "class T(unittest.TestCase):\n"
            "    def test_sub(self): self.assertEqual(sub(5, 2), 3)\n",
            encoding="utf-8",
        )
        pm_action._RUNNERS.clear()
        pm_action._PARALLEL_RUNNERS.clear()

    def tearDown(self):
        pm_action._RUNNERS.clear()
        pm_action._PARALLEL_RUNNERS.clear()
        pm_store_mod.PM_ROOT = self._orig_root
        self._tmp.cleanup()

    def test_resolve_project_from_context_explicit_and_desktop(self):
        store = PMStore.create_project("DemoProj", "Fix calc")
        store.update_project(workspace=str(self.ws))

        # 1. Explicit project_hint + workspace_hint
        res1 = ProjectCompletionEngine.resolve_project_from_context(
            project_hint="DemoProj",
            workspace_hint=str(self.ws),
            context_engine=_DummyContextEngine(),
        )
        self.assertTrue(res1["ok"])
        self.assertEqual(res1["store"].project_id, store.project_id)
        self.assertEqual(Path(res1["workspace"]).resolve(), self.ws.resolve())

        # 2. DesktopContextEngine fallback when hints omitted
        ctx_eng = _DummyContextEngine(
            pm_project_id=store.project_id,
            workspace_verified=True,
            workspace_path=str(self.ws),
        )
        res2 = ProjectCompletionEngine.resolve_project_from_context(context_engine=ctx_eng)
        self.assertTrue(res2["ok"])
        self.assertEqual(res2["store"].project_id, store.project_id)

    def test_resolve_project_uncertainty_and_conflict_ask_clarification(self):
        # 1. No project/workspace -> clarification required
        res_missing = ProjectCompletionEngine.resolve_project_from_context(
            context_engine=_DummyContextEngine(),
        )
        self.assertFalse(res_missing["ok"])
        self.assertTrue(res_missing["needs_clarification"])

        # 2. Context conflict -> clarification required
        ctx_conflict = _DummyContextEngine(
            conflicts=["Active window workspace differs from active PM project"],
            pm_project_id="some_id",
            workspace_verified=True,
            workspace_path=str(self.ws),
        )
        res_conf = ProjectCompletionEngine.resolve_project_from_context(context_engine=ctx_conflict)
        self.assertFalse(res_conf["ok"])
        self.assertTrue(res_conf["needs_clarification"])
        self.assertIn("active window workspace", res_conf["reason"].lower())

    def test_auto_select_executor_and_missing_executor_blocked(self):
        store = PMStore.create_project("AutoExec", "Complete calc")
        store.update_project(workspace=str(self.ws))

        class _FakeLiveExec:
            def __init__(self, avail):
                self._avail = avail

            def is_available(self):
                return self._avail

            def execute(self, prompt, ws, task_id="", context=None):
                (Path(ws) / "calc.py").write_text("def sub(a, b): return a - b\n", encoding="utf-8")
                return SimpleNamespace(
                    executed=True,
                    stdout="Updated calc.py",
                    stderr="",
                    error="",
                    files_changed=["calc.py"],
                    status="COMPLETED",
                )

        class _FakeReg:
            def __init__(self, avail, player=None):
                self._avail = avail

            def select_best(self, name=""):
                return _FakeLiveExec(self._avail)

        # 1. Missing executor -> BLOCKED
        with patch("core.pm.completion_engine.ExecutorRegistry", return_value=_FakeReg(False)):
            eng_blocked = ProjectCompletionEngine(store, workdir=self.ws, auto_select_executor=True)
            res_blocked = eng_blocked.execute_and_complete("Complete remaining work")
            self.assertEqual(res_blocked["completion_status"], "BLOCKED")

        # 2. Available executor auto-selected -> COMPLETED
        store_ok = PMStore.create_project("AutoExecOK", "Complete calc")
        store_ok.update_project(workspace=str(self.ws))
        with patch("core.pm.completion_engine.ExecutorRegistry", return_value=_FakeReg(True)):
            eng_ok = ProjectCompletionEngine(store_ok, workdir=self.ws, auto_select_executor=True)
            res_ok = eng_ok.execute_and_complete("Complete remaining work")
            self.assertEqual(res_ok["completion_status"], "COMPLETED")
            self.assertEqual(res_ok["audit"]["final_status"], "COMPLETE")

    def test_blockers_action_reports_clean_and_blocked_states(self):
        store = PMStore.create_project("BlockerProj", "Check blockers")
        store.update_project(workspace=str(self.ws))

        clean = pm_action.project_manager({"action": "blockers", "project": "BlockerProj"})
        self.assertIn("no blockers", clean.lower())

        CheckpointManager(store).save(blocked_tasks=["t1"], error="Executor unavailable")
        BugTracker(store).report("Broken test", "test_sub failed", severity="HIGH")

        blocked = pm_action.project_manager({"action": "blockers", "project": "BlockerProj"})
        self.assertIn("blocked tasks", blocked.lower())
        self.assertIn("open bugs", blocked.lower())
        self.assertIn("executor unavailable", blocked.lower())

    def test_sequential_fallback_on_approval_gate_and_bug_fix_limit(self):
        store = PMStore.create_project("SeqGate", "Run with gate")
        store.update_project(workspace=str(self.ws))

        # Approval-gated plan falls back to sequential mode and pauses for approval
        def noop_exec(prompt, ctx):
            return {"executed": True, "summary": "noop"}

        eng = ProjectCompletionEngine(store, workdir=self.ws, executor_fn=noop_exec)
        phases = [
            {
                "id": "p1",
                "name": "Phase 1",
                "tasks": [
                    {
                        "id": "t_gate",
                        "name": "Risky migration",
                        "description": "Needs approval",
                        "approval_required": True,
                        "requires_approval": True,
                        "verify_cmd": "",
                    }
                ],
            }
        ]
        self.assertFalse(eng._can_run_parallel(phases))

        res_gate = eng.execute_and_complete("Deploy changes", custom_phases=phases)
        self.assertEqual(res_gate["mode"], "sequential")
        self.assertIn(res_gate["completion_status"], ("NEEDS_APPROVAL", "BLOCKED"))
        self.assertEqual(res_gate["run_result"]["status"], "NEEDS_APPROVAL")

        # Bounded bug-fix failure: never fixes code, hits retry limit and blocks/fails honestly
        store2 = PMStore.create_project("BugLimit", "Hit limit")
        store2.update_project(workspace=str(self.ws))
        eng2 = ProjectCompletionEngine(store2, workdir=self.ws, executor_fn=noop_exec, max_fix_attempts=1)
        res_fail = eng2.execute_and_complete("Fix all bugs")
        self.assertIn(res_fail["completion_status"], ("BLOCKED", "FAILED"))

    def test_pause_resume_cancel_recovery_and_control_center_snapshot(self):
        created = ProjectControlCenterService.create_project(
            "CtrlProj",
            goal="Verify control center",
            workspace=str(self.ws),
        )
        self.assertTrue(created["ok"])
        pid = created["project_id"]
        store = PMStore.find_project(pid)
        self.assertIsNotNone(store)

        # Simulate interrupted RUNNING checkpoint -> recover_run transitions to PAUSED
        CheckpointManager(store).save(
            status="RUNNING",
            current_task="Implement feature",
            current_task_id="t1",
        )
        rec = pm_action.project_manager({"action": "recover_run", "project": pid})
        self.assertIn("PAUSED", rec)

        svc = ProjectControlCenterService()
        snap = svc.get_snapshot(pid)
        self.assertEqual(snap["project"]["id"], pid)
        self.assertEqual(Path(snap["workspace"]["path"]).resolve(), self.ws.resolve())
        self.assertEqual(snap["orchestrator_state"], "Paused")

        # Cancel run updates persisted checkpoint to CANCELLED
        cancel_msg = pm_action.project_manager({"action": "cancel_run", "project": pid})
        self.assertIn("CANCELLED", cancel_msg)
        snap2 = svc.get_snapshot(pid)
        self.assertEqual(snap2["orchestrator_state"], "Cancelled")


if __name__ == "__main__":
    unittest.main()
