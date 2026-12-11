"""
core/pm/executor_adapter.py — Concrete executor adapters.

Adapters:
  - AgyCliExecutor: Invokes AGY CLI (`agy.exe`) in non-interactive print mode.
  - DevAgentExecutor: Delegates to JARVIS's built-in `actions.dev_agent._improve_folder`.
  - SubprocessExecutor: Runs explicit shell/script commands inside a validated workspace.
"""
from __future__ import annotations

import os
import shutil
import subprocess
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import List, Optional

from core.pm.execution_result import ExecutionResult
from core.pm.executor_interface import (
    ExecutorInterface,
    diff_snapshots,
    snapshot_workspace,
    validate_workspace,
)

_DEFAULT_AGY_PATHS = (
    Path.home() / ".gemini" / "bin" / "agy.exe",
    Path.home() / ".gemini" / "antigravity" / "bin" / "agy.exe",
)


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def find_agy_executable() -> Optional[str]:
    found = shutil.which("agy")
    if found:
        return found
    for candidate in _DEFAULT_AGY_PATHS:
        if candidate.exists():
            return str(candidate)
    return None


class AgyCliExecutor(ExecutorInterface):
    """Executes prompts via AGY CLI (`agy.exe -p=...`) in a validated workspace."""

    name = "agy_cli"

    def __init__(self, executable: Optional[str] = None, mode: str = "accept-edits"):
        self._executable = executable
        self.mode = mode

    def executable(self) -> Optional[str]:
        return self._executable or find_agy_executable()

    def is_available(self) -> bool:
        exe = self.executable()
        return bool(exe and Path(exe).exists())

    def capabilities(self) -> dict:
        return {
            "name": self.name,
            "available": self.is_available(),
            "executable": self.executable() or "",
            "supports_timeout": True,
            "supports_cancel": True,
        }

    def execute(
        self,
        prompt: str,
        workspace: str | Path,
        *,
        task_id: str = "",
        timeout_sec: int = 120,
        cancel_event: Optional[threading.Event] = None,
        context: Optional[dict] = None,
    ) -> ExecutionResult:
        started_at = _now()
        t0 = time.monotonic()

        if not prompt or not prompt.strip():
            return ExecutionResult(
                executed=False,
                success=False,
                status="FAILED",
                executor_name=self.name,
                task_id=task_id,
                started_at=started_at,
                completed_at=_now(),
                error="Prompt cannot be empty.",
            )

        exe = self.executable()
        if not exe or not Path(exe).exists():
            return ExecutionResult(
                executed=False,
                success=False,
                status="BLOCKED",
                executor_name=self.name,
                task_id=task_id,
                started_at=started_at,
                completed_at=_now(),
                error="AGY CLI executable not found.",
            )

        try:
            ws = validate_workspace(workspace)
        except ValueError as exc:
            return ExecutionResult(
                executed=False,
                success=False,
                status="BLOCKED",
                executor_name=self.name,
                task_id=task_id,
                started_at=started_at,
                completed_at=_now(),
                error=str(exc),
            )

        before = snapshot_workspace(ws)
        cmd = [
            exe,
            f"--print-timeout={max(5, int(timeout_sec))}s",
            f"--mode={self.mode}",
            f"--add-dir={ws}",
            "--output-format=text",
            f"-p={prompt}",
        ]

        proc = None
        try:
            proc = subprocess.Popen(
                cmd,
                cwd=str(ws),
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
                encoding="utf-8",
                errors="replace",
            )
            deadline = time.monotonic() + max(5, int(timeout_sec))
            while proc.poll() is None:
                if cancel_event is not None and cancel_event.is_set():
                    proc.terminate()
                    try:
                        proc.wait(timeout=3)
                    except subprocess.TimeoutExpired:
                        proc.kill()
                    after = snapshot_workspace(ws)
                    return ExecutionResult(
                        executed=True,
                        success=False,
                        status="CANCELLED",
                        executor_name=self.name,
                        task_id=task_id,
                        started_at=started_at,
                        completed_at=_now(),
                        duration=round(time.monotonic() - t0, 3),
                        exit_code=-1,
                        files_changed=diff_snapshots(before, after),
                        error="Execution cancelled.",
                    )
                if time.monotonic() >= deadline:
                    proc.terminate()
                    try:
                        proc.wait(timeout=3)
                    except subprocess.TimeoutExpired:
                        proc.kill()
                    after = snapshot_workspace(ws)
                    return ExecutionResult(
                        executed=True,
                        success=False,
                        status="TIMEOUT",
                        executor_name=self.name,
                        task_id=task_id,
                        started_at=started_at,
                        completed_at=_now(),
                        duration=round(time.monotonic() - t0, 3),
                        exit_code=-1,
                        files_changed=diff_snapshots(before, after),
                        error=f"AGY CLI timed out after {timeout_sec}s.",
                    )
                time.sleep(0.1)

            stdout, stderr = proc.communicate(timeout=5)
            after = snapshot_workspace(ws)
            changed = diff_snapshots(before, after)
            ok = proc.returncode == 0
            return ExecutionResult(
                executed=True,
                success=ok,
                status="COMPLETED" if ok else "FAILED",
                executor_name=self.name,
                task_id=task_id,
                started_at=started_at,
                completed_at=_now(),
                duration=round(time.monotonic() - t0, 3),
                exit_code=proc.returncode,
                stdout=(stdout or "")[:8000],
                stderr=(stderr or "")[:4000],
                error="" if ok else ((stderr or stdout or f"Exited with code {proc.returncode}")[:500]),
                files_changed=changed,
            )
        except Exception as exc:
            if proc is not None and proc.poll() is None:
                try:
                    proc.kill()
                except Exception:
                    pass
            return ExecutionResult(
                executed=False,
                success=False,
                status="FAILED",
                executor_name=self.name,
                task_id=task_id,
                started_at=started_at,
                completed_at=_now(),
                duration=round(time.monotonic() - t0, 3),
                error=f"AGY CLI execution error: {exc}",
            )


class DevAgentExecutor(ExecutorInterface):
    """Executes prompts using JARVIS's built-in actions.dev_agent._improve_folder."""

    name = "dev_agent"

    def __init__(self, player=None):
        self.player = player

    def is_available(self) -> bool:
        try:
            import actions.dev_agent as da
            return callable(getattr(da, "_improve_folder", None))
        except Exception:
            return False

    def execute(
        self,
        prompt: str,
        workspace: str | Path,
        *,
        task_id: str = "",
        timeout_sec: int = 120,
        cancel_event: Optional[threading.Event] = None,
        context: Optional[dict] = None,
    ) -> ExecutionResult:
        started_at = _now()
        t0 = time.monotonic()

        if not prompt or not prompt.strip():
            return ExecutionResult(
                executed=False,
                success=False,
                status="FAILED",
                executor_name=self.name,
                task_id=task_id,
                started_at=started_at,
                completed_at=_now(),
                error="Prompt cannot be empty.",
            )

        try:
            ws = validate_workspace(workspace)
        except ValueError as exc:
            return ExecutionResult(
                executed=False,
                success=False,
                status="BLOCKED",
                executor_name=self.name,
                task_id=task_id,
                started_at=started_at,
                completed_at=_now(),
                error=str(exc),
            )

        try:
            import actions.dev_agent as da
        except Exception as exc:
            return ExecutionResult(
                executed=False,
                success=False,
                status="BLOCKED",
                executor_name=self.name,
                task_id=task_id,
                started_at=started_at,
                completed_at=_now(),
                error=f"dev_agent unavailable: {exc}",
            )

        before = snapshot_workspace(ws)
        try:
            output = da._improve_folder(ws, prompt, self.player)
            after = snapshot_workspace(ws)
            changed = diff_snapshots(before, after)
            low = str(output or "").lower()
            failed = ("failed" in low or "could not" in low or "error" in low) and not changed
            return ExecutionResult(
                executed=True,
                success=not failed,
                status="FAILED" if failed else "COMPLETED",
                executor_name=self.name,
                task_id=task_id,
                started_at=started_at,
                completed_at=_now(),
                duration=round(time.monotonic() - t0, 3),
                exit_code=1 if failed else 0,
                stdout=str(output or "")[:8000],
                error=str(output or "")[:500] if failed else "",
                files_changed=changed,
            )
        except Exception as exc:
            return ExecutionResult(
                executed=True,
                success=False,
                status="FAILED",
                executor_name=self.name,
                task_id=task_id,
                started_at=started_at,
                completed_at=_now(),
                duration=round(time.monotonic() - t0, 3),
                error=f"dev_agent error: {exc}",
            )
