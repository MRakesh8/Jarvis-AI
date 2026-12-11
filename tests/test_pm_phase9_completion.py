"""
tests/test_pm_phase9_completion.py — Phase 9 Autonomous Project Execution & Completion Engine tests.
"""
from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import actions.project_manager as pm_action
import core.pm.store as pm_store_mod
from core.pm import PMStore, ProjectCompletionEngine, parse_natural_language_goal


class TestPhase9CompletionEngine(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._orig_root = pm_store_mod.PM_ROOT
        pm_store_mod.PM_ROOT = Path(self._tmp.name) / "pm_projects"
        self.ws = Path(self._tmp.name) / "sample_proj"
        self.ws.mkdir(parents=True, exist_ok=True)
        (self.ws / "README.md").write_text("# Sample Project\n", encoding="utf-8")
        (self.ws / "mod_a.py").write_text("# TODO: implement add\ndef add(a, b): return 0\n", encoding="utf-8")
        (self.ws / "mod_b.py").write_text("# TODO: implement mul\ndef mul(a, b): return 0\n", encoding="utf-8")
        (self.ws / "test_mods.py").write_text(
            "import unittest\nfrom mod_a import add\nfrom mod_b import mul\n"
            "class T(unittest.TestCase):\n"
            "    def test_add(self): self.assertEqual(add(2, 3), 5)\n"
            "    def test_mul(self): self.assertEqual(mul(3, 4), 12)\n",
            encoding="utf-8",
        )

    def tearDown(self):
        pm_store_mod.PM_ROOT = self._orig_root
        self._tmp.cleanup()

    def test_goal_parsing_and_read_only_analysis(self):
        sg = parse_natural_language_goal("Find the bugs in this project and fix them", workspace=str(self.ws))
        self.assertEqual(sg.scope, "bugs")
        self.assertEqual(sg.project_name, "sample_proj")

        store = PMStore.create_project("SampleProj", sg.goal)
        eng = ProjectCompletionEngine(store, workdir=self.ws)
        analysis = eng.analyze(run_existing_tests=True)
        self.assertIn("Python", analysis["tech_stack"])
        self.assertEqual(len(analysis["todos"]), 2)
        self.assertTrue(analysis["test_status"]["ran"])
        self.assertFalse(analysis["test_status"]["passed"])

    def test_plan_only_and_full_parallel_completion_with_bug_fix(self):
        store = PMStore.create_project("SamplePar", "Complete remaining TODOs")
        eng = ProjectCompletionEngine(store, workdir=self.ws)

        # 1. Plan-only step (editable before execution)
        plan_res = eng.execute_and_complete("Analyze this project and complete the remaining work", plan_only=True)
        self.assertTrue(plan_res["plan_ready"])
        self.assertEqual(plan_res["completion_status"], "IN_PROGRESS")
        tasks = plan_res["phases"][0]["tasks"]
        self.assertEqual(len(tasks), 3)  # 2 TODO tasks + 1 verify task

        # 2. Full autonomous execution with parallel workers + bounded bug fix
        def exec_fn(prompt, ctx):
            ws = Path(ctx.get("workdir") or self.ws)
            tname = ctx.get("task_name", "")
            if "mod_a.py" in tname:
                (ws / "mod_a.py").write_text("def add(a, b): return a + b\n", encoding="utf-8")
            elif "mod_b.py" in tname:
                (ws / "mod_b.py").write_text("def mul(a, b): return a * b\n", encoding="utf-8")
            return {"executed": True, "summary": f"Updated {tname}"}

        eng_run = ProjectCompletionEngine(store, workdir=self.ws, executor_fn=exec_fn)
        res = eng_run.execute_and_complete("Analyze this project and complete the remaining work")
        self.assertEqual(res["completion_status"], "COMPLETED")
        self.assertEqual(res["mode"], "parallel")
        self.assertEqual(res["audit"]["final_status"], "COMPLETE")
        self.assertTrue((store.root / "reports" / "phase_FINAL.md").exists())

    def test_action_routing_plan_and_complete_without_executor_blocks_honestly(self):
        pm_action.project_manager({"action": "create", "name": "ActComp", "goal": "Test"})
        out_plan = pm_action.project_manager({
            "action": "plan_project",
            "project": "ActComp",
            "workdir": str(self.ws),
            "goal": "Implement features",
        })
        self.assertIn("IN_PROGRESS", out_plan)

        out_comp = pm_action.project_manager({
            "action": "complete_project",
            "project": "ActComp",
            "workdir": str(self.ws),
        })
        self.assertIn("BLOCKED", out_comp)


if __name__ == "__main__":
    unittest.main()
