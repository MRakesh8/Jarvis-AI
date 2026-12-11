"""
tests/test_pm_phase6_ui.py — Tests for Phase 6 Project Control Center & UI Integration.
"""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import actions.project_manager as pm_action
import core.pm.store as pm_store_mod
from core.action_loader import discover_actions
from core.pm import PMStore, ParallelOrchestrator, ProjectControlCenterService

try:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PyQt6.QtWidgets import QApplication
    from gui.project_center import ProjectControlCenterOverlay
    HAVE_QT = True
except Exception:
    HAVE_QT = False


class TestPhase6ControlCenter(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._orig_root = pm_store_mod.PM_ROOT
        pm_store_mod.PM_ROOT = Path(self._tmp.name) / "pm_projects"
        self.workdir = Path(self._tmp.name) / "ui_ws"
        self.workdir.mkdir(parents=True, exist_ok=True)
        pm_action._RUNNERS.clear()
        pm_action._PARALLEL_RUNNERS.clear()
        self.svc = ProjectControlCenterService()

    def tearDown(self):
        pm_action._RUNNERS.clear()
        pm_action._PARALLEL_RUNNERS.clear()
        pm_store_mod.PM_ROOT = self._orig_root
        self._tmp.cleanup()

    def test_service_create_snapshot_controls_and_audit(self):
        created = self.svc.create_project("UiProj", "Build UI test app")
        self.assertTrue(created["ok"])
        pid = created["project_id"]

        projects = self.svc.list_projects()
        self.assertEqual(len(projects), 1)

        store = PMStore.find_project(pid)
        store.update_project(
            phases=[{
                "id": "PHASE_0",
                "name": "Build",
                "objective": "Parallel tasks",
                "dependencies": [],
                "status": "PENDING",
                "tasks": [
                    {"id": "T1", "name": "Create a.py", "owned_files": ["a.py"]},
                    {"id": "T2", "name": "Create b.py", "owned_files": ["b.py"]},
                ],
            }],
            current_phase="PHASE_0",
        )

        # Register a parallel orchestrator with a deterministic executor
        def exec_fn(prompt, ctx):
            ws = Path(ctx["workdir"])
            fname = "a.py" if "a.py" in ctx["task_name"] else "b.py"
            (ws / fname).write_text("ok = True\n", encoding="utf-8")
            return {"executed": True, "summary": f"Wrote {fname}"}

        with pm_action._RUNNER_LOCK:
            pm_action._PARALLEL_RUNNERS[pid] = ParallelOrchestrator(
                store, workdir=self.workdir, executor_fn=exec_fn
            )

        out = self.svc.start_work(pid, workdir=str(self.workdir), parallel=True, sync=True)
        self.assertIn("COMPLETED", out)

        snap = self.svc.get_snapshot(pid)
        self.assertEqual(snap["orchestrator_state"], "Completed")
        self.assertEqual(snap["project"]["progress_pct"], 100)
        self.assertEqual(len(snap["task_board"]), 2)
        self.assertIn("a.py", snap["changed_files"])
        self.assertIn("b.py", snap["changed_files"])
        self.assertTrue(len(snap["activity_feed"]) >= 3)
        self.assertTrue(bool(snap["final_report"]))

        # Control actions
        self.assertIn("Paused", self.svc.pause(pid))
        self.assertIn("Resumed", self.svc.resume(pid))
        self.assertIn("stop", self.svc.stop_after_current_task(pid).lower())
        self.assertIn("Recovered", self.svc.recover(pid))
        self.assertIn("Cancelled", self.svc.cancel(pid))
        self.assertIn("COMPLETE", self.svc.run_audit(pid, workdir=str(self.workdir)))

    def test_general_purpose_jarvis_actions_preserved(self):
        reg = discover_actions(ROOT / "actions", logger=lambda *_: None)
        names = reg.names()
        self.assertTrue(reg.has("project_manager"))
        self.assertGreaterEqual(len(names), 20)
        # Non-PM general-purpose tools remain active
        for expected in ("web_search", "file_processor", "background_tasks", "dev_agent"):
            self.assertIn(expected, names)

    @unittest.skipUnless(HAVE_QT, "PyQt6 not installed in this Python interpreter")
    def test_qt_project_control_center_overlay(self):
        app = QApplication.instance() or QApplication([])
        ov = ProjectControlCenterOverlay(service=self.svc)
        ov._new_name.setText("QtDemo")
        ov._new_goal.setText("Demo goal")
        ov._on_create_project()

        self.assertEqual(ov._proj_combo.count(), 1)
        ov._on_pause()
        ov._on_resume()
        ov._on_stop_after()
        ov._on_recover()
        ov._on_cancel()
        ov.refresh_view()
        self.assertIn("QtDemo", ov._status_lbl.text())
        ov.close_overlay()
        app.processEvents()


if __name__ == "__main__":
    unittest.main()
