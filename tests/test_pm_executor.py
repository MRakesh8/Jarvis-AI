"""
tests/test_pm_executor.py — Unit and integration tests for Phase 3 executor adapters.
"""
from __future__ import annotations

import subprocess
import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import core.pm.store as pm_store_mod
from core.pm import (
    AgyCliExecutor,
    AutonomousRunner,
    DevAgentExecutor,
    ExecutionResult,
    ExecutorInterface,
    ExecutorRegistry,
    PMStore,
)
from core.pm.executor_interface import diff_snapshots, snapshot_workspace, validate_workspace
from actions.project_manager import project_manager


class _DummyExecutor(ExecutorInterface):
    name = "dummy"

    def __init__(self, results):
        self._results = list(results)
        self.calls = 0

    def is_available(self) -> bool:
        return True

    def execute(self, prompt, workspace, *, task_id="", timeout_sec=120, cancel_event=None, context=None):
        idx = min(self.calls, len(self._results) - 1)
        self.calls += 1
        res = self._results[idx]
        res.task_id = task_id
        return res


class TestPMExecutor(unittest.TestCase):
    def setUp(self):
        self._tmp = tempfile.TemporaryDirectory()
        self._orig_root = pm_store_mod.PM_ROOT
        pm_store_mod.PM_ROOT = Path(self._tmp.name) / "pm_projects"
        self._ws = Path(self._tmp.name) / "workspace"
        self._ws.mkdir(parents=True, exist_ok=True)

    def tearDown(self):
        pm_store_mod.PM_ROOT = self._orig_root
        self._tmp.cleanup()

    def test_workspace_validation_and_snapshot_diff(self):
        with self.assertRaises(ValueError):
            validate_workspace("")
        with self.assertRaises(ValueError):
            validate_workspace(Path(self._tmp.name) / "missing_dir")
        with self.assertRaises(ValueError):
            validate_workspace("C:\\")

        ws = validate_workspace(self._ws)
        before = snapshot_workspace(ws)
        (ws / "hello.py").write_text("print('hi')\n", encoding="utf-8")
        after = snapshot_workspace(ws)
        changed = diff_snapshots(before, after)
        self.assertEqual(changed, ["hello.py"])

    def test_executor_registry_discovery(self):
        reg = ExecutorRegistry()
        summary = reg.summary()
        names = {s["name"] for s in summary}
        self.assertIn("agy_cli", names)
        self.assertIn("dev_agent", names)

    def test_agy_cli_executor_success_failure_timeout_cancel_missing(self):
        # Missing executable -> BLOCKED
        ex_missing = AgyCliExecutor(executable=str(Path(self._tmp.name) / "no_agy.exe"))
        with patch("core.pm.executor_adapter.find_agy_executable", return_value=None):
            res = ex_missing.execute("Do work", self._ws)
            self.assertFalse(res.executed)
            self.assertEqual(res.status, "BLOCKED")

        # Empty prompt -> FAILED
        fake_exe = Path(self._tmp.name) / "agy.exe"
        fake_exe.write_text("stub", encoding="utf-8")
        ex = AgyCliExecutor(executable=str(fake_exe))
        res_empty = ex.execute("   ", self._ws)
        self.assertEqual(res_empty.status, "FAILED")

        # Success with file change
        mock_proc = MagicMock()
        mock_proc.poll.return_value = 0
        mock_proc.returncode = 0
        mock_proc.communicate.return_value = ("Created app.py", "")

        def fake_popen(*args, **kwargs):
            (self._ws / "app.py").write_text("x = 1\n", encoding="utf-8")
            return mock_proc

        with patch("subprocess.Popen", side_effect=fake_popen):
            res_ok = ex.execute("Create app.py", self._ws, task_id="T1")
            self.assertTrue(res_ok.executed)
            self.assertTrue(res_ok.success)
            self.assertEqual(res_ok.status, "COMPLETED")
            self.assertEqual(res_ok.exit_code, 0)
            self.assertIn("app.py", res_ok.files_changed)

        # Non-zero exit -> FAILED
        mock_fail = MagicMock()
        mock_fail.poll.return_value = 2
        mock_fail.returncode = 2
        mock_fail.communicate.return_value = ("", "Syntax error")
        with patch("subprocess.Popen", return_value=mock_fail):
            res_fail = ex.execute("Run bad task", self._ws)
            self.assertTrue(res_fail.executed)
            self.assertFalse(res_fail.success)
            self.assertEqual(res_fail.status, "FAILED")
            self.assertEqual(res_fail.exit_code, 2)

        # Cancellation -> CANCELLED
        cancel_ev = threading.Event()
        cancel_ev.set()
        mock_hang = MagicMock()
        mock_hang.poll.return_value = None
        with patch("subprocess.Popen", return_value=mock_hang):
            res_cancel = ex.execute("Long task", self._ws, cancel_event=cancel_ev)
            self.assertEqual(res_cancel.status, "CANCELLED")
            mock_hang.terminate.assert_called()

        # Timeout -> TIMEOUT
        mock_timeout = MagicMock()
        mock_timeout.poll.return_value = None
        with patch("subprocess.Popen", return_value=mock_timeout), \
             patch("core.pm.executor_adapter.time.monotonic", side_effect=[0.0, 0.0, 999.0, 999.0]):
            res_to = ex.execute("Slow task", self._ws, timeout_sec=5)
            self.assertEqual(res_to.status, "TIMEOUT")
            mock_timeout.terminate.assert_called()

    def test_runner_with_executor_retries_and_blocked_on_persistent_failure(self):
        store = PMStore.create_project("ExecRunner", "Test retries")
        store.update_project(
            phases=[{"id": "PHASE_0", "name": "Build", "objective": "Build", "tasks": ["T1"], "dependencies": [], "status": "PENDING"}],
            current_phase="PHASE_0",
        )
        fail_res = ExecutionResult(
            executed=True, success=False, status="FAILED", executor_name="dummy", exit_code=1, error="Boom"
        )
        dummy = _DummyExecutor([fail_res, fail_res, fail_res])
        runner = AutonomousRunner(store, executor=dummy, workdir=str(self._ws), max_exec_attempts=3)
        out = runner.run_phase("PHASE_0")
        self.assertEqual(dummy.calls, 3)
        self.assertEqual(out["status"], "FAILED")
        self.assertEqual(runner.load_state()["status"], "BLOCKED")

    def test_runner_with_executor_recovers_on_retry(self):
        store = PMStore.create_project("RetryOK", "Recover on retry")
        store.update_project(
            phases=[{"id": "PHASE_0", "name": "Build", "objective": "Build", "tasks": ["T1"], "dependencies": [], "status": "PENDING"}],
            current_phase="PHASE_0",
        )
        r1 = ExecutionResult(executed=True, success=False, status="TIMEOUT", executor_name="dummy", error="Timed out")
        r2 = ExecutionResult(executed=True, success=True, status="COMPLETED", executor_name="dummy", exit_code=0, stdout="Done", files_changed=["a.py"])
        dummy = _DummyExecutor([r1, r2])
        runner = AutonomousRunner(store, executor=dummy, workdir=str(self._ws), max_exec_attempts=3)
        out = runner.run_phase("PHASE_0")
        self.assertEqual(dummy.calls, 2)
        self.assertEqual(out["status"], "COMPLETED")
        self.assertEqual(runner.load_state()["retry_count"], 1)

    def test_action_executors_command(self):
        project_manager({"action": "create", "name": "ExecAct", "goal": "Test"})
        res = project_manager({"action": "executors", "project": "ExecAct"})
        self.assertIn("agy_cli", res)


if __name__ == "__main__":
    unittest.main()
