"""
tests/test_pm_phase6_2_workspace.py — Workspace Fidelity & Existing Project Validation.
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
from core.pm import (
    AutonomousRunnerV2,
    PMStore,
    ParallelOrchestrator,
    ProjectControlCenterService,
    TaskExecutor,
)

try:
    os.environ.setdefault("QT_QPA_PLATFORM", "offscreen")
    from PyQt6.QtWidgets import QApplication
    from gui.project_center import ProjectControlCenterOverlay
    HAVE_QT = True
except Exception:
    HAVE_QT = False


def _seed_existing_project(root: Path) -> Path:
    root.mkdir(parents=True, exist_ok=True)
    (root / "README.md").write_text("# Existing Sample Project\nUtility math package.\n", encoding="utf-8")
    (root / "src").mkdir(exist_ok=True)
    (root / "src" / "__init__.py").write_text("", encoding="utf-8")
    (root / "src" / "existing_module.py").write_text(
        "def greet(name: str) -> str:\n    return f'Hello, {name}'\n",
        encoding="utf-8",
    )
    (root / "tests").mkdir(exist_ok=True)
    (root / "tests" / "test_existing_module.py").write_text(
        "import unittest\nfrom src.existing_module import greet\n"
        "class TestExisting(unittest.TestCase):\n"
        "    def test_greet(self):\n        self.assertEqual(greet('World'), 'Hello, World')\n",
        encoding="utf-8",
    )
    return root


class TestPhase62WorkspaceFidelity(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._orig_root = pm_store_mod.PM_ROOT
        pm_store_mod.PM_ROOT = Path(self._tmp.name) / "pm_projects"
        self.ws1 = _seed_existing_project(Path(self._tmp.name) / "workspace_test_project")
        self.ws2 = _seed_existing_project(Path(self._tmp.name) / "second_project")
        pm_action._RUNNERS.clear()
        pm_action._PARALLEL_RUNNERS.clear()
        self.svc = ProjectControlCenterService()

    def tearDown(self):
        pm_action._RUNNERS.clear()
        pm_action._PARALLEL_RUNNERS.clear()
        pm_store_mod.PM_ROOT = self._orig_root
        self._tmp.cleanup()

    def test_a_b_existing_folder_selection_and_analysis(self):
        created = self.svc.create_project("ExistingProj", "Improve existing project", workspace=str(self.ws1))
        pid = created["project_id"]
        snap = self.svc.get_snapshot(pid)
        self.assertTrue(snap["workspace"]["valid"])
        self.assertEqual(snap["workspace"]["path"], str(self.ws1.resolve()))

        info = self.svc.analyze_workspace(pid)
        self.assertEqual(info["workspace"], str(self.ws1.resolve()))
        self.assertIn("Existing Sample Project", info["readme_preview"])
        self.assertIn("src/existing_module.py", info["source_files"])
        self.assertIn("tests/test_existing_module.py", info["test_files"])

    def test_c_d_e_f_modify_existing_create_new_and_parallel_integration(self):
        created = self.svc.create_project("ParExisting", "Modify and extend", workspace=str(self.ws1))
        pid = created["project_id"]
        store = PMStore.find_project(pid)
        store.update_project(
            phases=[{
                "id": "PHASE_0",
                "name": "Extend",
                "objective": "Modify existing_module and add helper",
                "dependencies": [],
                "status": "PENDING",
                "tasks": [
                    {
                        "id": "T1",
                        "name": "Improve existing_module.py",
                        "owned_files": ["src/existing_module.py"],
                        "verify_cmd": [sys.executable, "-c", "from src.existing_module import greet; assert greet('World') == 'Hello, World!'"],
                    },
                    {
                        "id": "T2",
                        "name": "Create new_helper.py",
                        "owned_files": ["src/new_helper.py"],
                        "verify_cmd": [sys.executable, "-c", "from src.new_helper import add; assert add(2, 3) == 5"],
                    },
                ],
            }],
            current_phase="PHASE_0",
        )

        seen_sources = []

        def exec_fn(prompt, ctx):
            ws = Path(ctx["workdir"])
            # Confirm worker isolated workspace inherited pre-existing README & tests
            seen_sources.append((ctx["worker_id"], (ws / "README.md").exists(), (ws / "src" / "existing_module.py").exists()))
            if "existing_module" in ctx["task_name"]:
                (ws / "src" / "existing_module.py").write_text(
                    "def greet(name: str) -> str:\n    return f'Hello, {name}!'\n",
                    encoding="utf-8",
                )
            else:
                (ws / "src" / "new_helper.py").write_text(
                    "def add(a: int, b: int) -> int:\n    return a + b\n",
                    encoding="utf-8",
                )
            return {"executed": True, "summary": f"Updated in {ws}"}

        orch = ParallelOrchestrator(
            store,
            workdir=self.ws1,
            executor_fn=exec_fn,
            regression_cmd=[sys.executable, "-m", "unittest", "discover", "-s", "tests"],
        )
        # Update test_existing_module expectation to match improved greeting before running
        (self.ws1 / "tests" / "test_existing_module.py").write_text(
            "import unittest\nfrom src.existing_module import greet\n"
            "class TestExisting(unittest.TestCase):\n"
            "    def test_greet(self):\n        self.assertEqual(greet('World'), 'Hello, World!')\n",
            encoding="utf-8",
        )
        res = orch.run_project()
        self.assertEqual(res["status"], "COMPLETED")
        self.assertTrue(all(has_readme and has_src for _, has_readme, has_src in seen_sources))
        # Verify changes landed in self.ws1 and NOT in self.ws2
        self.assertIn("Hello, {name}!", (self.ws1 / "src" / "existing_module.py").read_text(encoding="utf-8"))
        self.assertTrue((self.ws1 / "src" / "new_helper.py").exists())
        self.assertFalse((self.ws2 / "src" / "new_helper.py").exists())

    def test_g_workspace_switching_and_ui_sync(self):
        p1 = self.svc.create_project("ProjOne", "First", workspace=str(self.ws1))["project_id"]
        p2 = self.svc.create_project("ProjTwo", "Second", workspace=str(self.ws2))["project_id"]

        self.assertEqual(self.svc.get_snapshot(p1)["workspace"]["path"], str(self.ws1.resolve()))
        self.assertEqual(self.svc.get_snapshot(p2)["workspace"]["path"], str(self.ws2.resolve()))

        if HAVE_QT:
            app = QApplication.instance() or QApplication([])
            ov = ProjectControlCenterOverlay(service=self.svc)
            idx1 = ov._proj_combo.findData(p1)
            idx2 = ov._proj_combo.findData(p2)
            ov._proj_combo.setCurrentIndex(idx2)
            self.assertEqual(ov._ws_edit.text(), str(self.ws2.resolve()))
            ov._proj_combo.setCurrentIndex(idx1)
            self.assertEqual(ov._ws_edit.text(), str(self.ws1.resolve()))
            self.assertIn(str(self.ws1.resolve()), ov._status_lbl.text())
            ov.close_overlay()
            app.processEvents()

    def test_h_missing_workspace_stops_safely_without_creating_folder(self):
        missing = Path(self._tmp.name) / "nonexistent_dir"
        self.assertFalse(missing.exists())

        p1 = self.svc.create_project("MissingWsProj", "Test")["project_id"]
        with self.assertRaises(ValueError):
            self.svc.set_workspace(p1, str(missing))
        self.assertFalse(missing.exists())

        # ParallelOrchestrator rejects missing workspace
        store = PMStore.find_project(p1)
        with self.assertRaises(ValueError):
            ParallelOrchestrator(store, workdir=missing)
        self.assertFalse(missing.exists())

        # TaskExecutor rejects missing workspace
        ex = TaskExecutor(store, executor_fn=lambda p, c: {"executed": True}, workdir=str(missing))
        res = ex.execute("PHASE_0:0", "prompt", {})
        self.assertFalse(res["executed"])
        self.assertIn("does not exist", res["error"])
        self.assertFalse(missing.exists())

        # project_manager action rejects missing workspace
        msg = pm_action.project_manager({
            "action": "run_parallel",
            "project": p1,
            "workdir": str(missing),
            "sync": True,
        })
        self.assertIn("does not exist", msg)
        self.assertFalse(missing.exists())

    def test_i_checkpoint_and_recovery_preserve_workspace(self):
        pid = self.svc.create_project("RecWsProj", "Recover", workspace=str(self.ws1))["project_id"]
        store = PMStore.find_project(pid)
        store.update_project(
            phases=[{"id": "PHASE_0", "name": "P", "objective": "O", "dependencies": [], "status": "PENDING", "tasks": ["T1", "T2"]}],
            current_phase="PHASE_0",
        )
        runner = AutonomousRunnerV2(store, executor_fn=lambda p, c: {"executed": True, "summary": "ok"}, workdir=str(self.ws1))
        runner.checkpoint.save(workspace=str(self.ws1.resolve()))
        runner.checkpoint.mark_task_completed("PHASE_0:0", "T1 ok", {"passed": True})
        runner.checkpoint.mark_task_started("PHASE_0:1", "TASK-2", "PHASE_0", "T2", 1, "p")

        rec = runner.recover()
        self.assertEqual(rec["status"], "PAUSED")
        self.assertEqual(rec["workspace"], str(self.ws1.resolve()))

        seen = []
        runner.executor._executor_fn = lambda p, c: (seen.append((c["task_name"], runner.executor.workdir)), {"executed": True, "summary": "ok"})[1]
        res = runner.run_project()
        self.assertEqual(res["status"], "COMPLETED")
        self.assertEqual(seen, [("T2", str(self.ws1))])


if __name__ == "__main__":
    unittest.main()
