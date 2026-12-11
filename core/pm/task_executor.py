"""
core/pm/task_executor.py — Verified task execution, prompt enrichment,
file-change detection, duplicate prevention, and human approval gates.
"""
from __future__ import annotations

import hashlib
import json
import subprocess
import threading
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from core.pm.lessons import LessonsDB
from core.pm.store import PMStore, _now

# High-risk operation keywords requiring explicit human approval
APPROVAL_FLAGS: Tuple[str, ...] = (
    "destructive",
    "delete_data",
    "delete_important",
    "drop_table",
    "production_db",
    "production_deploy",
    "public_deploy",
    "public_publish",
    "spend_money",
    "significant_cost",
    "secret_change",
    "api_key_change",
    "security_change",
    "major_architecture",
    "irreversible",
    "scope_change",
)


def check_human_approval(task_spec: Any) -> Optional[str]:
    """Return an approval reason if the task requires human sign-off, else None."""
    if isinstance(task_spec, dict):
        if task_spec.get("requires_approval"):
            return str(task_spec.get("approval_reason") or "Marked requires_approval")
        text = " ".join([
            str(task_spec.get("name", "")),
            str(task_spec.get("description", "")),
            str(task_spec.get("objective", "")),
        ]).lower()
    else:
        text = str(task_spec or "").lower()

    for flag in APPROVAL_FLAGS:
        if flag in text:
            return f"Detected high-risk operation flag: {flag}"
    return None


class SnapshotDiff:
    """Detects files created or modified in a workspace directory."""

    @staticmethod
    def capture(workdir: Optional[str]) -> Dict[str, Tuple[int, int]]:
        """Capture {relative_path: (mtime_ns, size)} for files in `workdir`."""
        if not workdir:
            return {}
        root = Path(workdir)
        if not root.is_dir():
            return {}
        snap: Dict[str, Tuple[int, int]] = {}
        for p in root.rglob("*"):
            if not p.is_file():
                continue
            parts = p.relative_to(root).parts
            if any(part.startswith(".") or part == "__pycache__" or part == "node_modules" for part in parts):
                continue
            try:
                st = p.stat()
                snap[str(p.relative_to(root)).replace("\\", "/")] = (st.st_mtime_ns, st.st_size)
            except OSError:
                pass
        return snap

    @staticmethod
    def diff(before: Dict[str, Tuple[int, int]], after: Dict[str, Tuple[int, int]]) -> List[str]:
        """Return sorted list of files added or modified between snapshots."""
        changed = [
            path for path, meta in after.items()
            if before.get(path) != meta
        ]
        return sorted(changed)


class TaskPromptBuilder:
    """Builds rich task execution prompts without creating duplicate task records."""

    def __init__(self, store: PMStore):
        self.store = store

    def build(
        self,
        phase_id: str,
        task_name: str,
        task_description: str,
        *,
        requirements: Optional[List[str]] = None,
        acceptance: Optional[List[str]] = None,
        testing: Optional[List[str]] = None,
        files_to_create: Optional[List[str]] = None,
        files_to_modify: Optional[List[str]] = None,
        previous_failures: Optional[List[str]] = None,
        extra_context: str = "",
    ) -> str:
        project = self.store.load_project()
        spec = project.get("specification") or {}
        phases = project.get("phases") or []
        phase_data = next((p for p in phases if p.get("id") == phase_id), {})
        completed = [p.get("name", p.get("id", "")) for p in phases if p.get("status") == "COMPLETED"]

        lines = [
            "=" * 70,
            "JARVIS AUTONOMOUS EXECUTION ENGINE — TASK PROMPT",
            f"Generated: {datetime.now().isoformat(timespec='seconds')}",
            "=" * 70,
            "",
            "## PROJECT CONTEXT",
            f"- Project: {project.get('name', 'Unknown')}",
            f"- Goal: {project.get('goal', '')}",
            f"- Phase: {phase_id} — {phase_data.get('name', '')}",
            f"- Phase Objective: {phase_data.get('objective', '')}",
            f"- Completed Phases: {', '.join(completed) if completed else 'None yet'}",
            "",
        ]

        if spec:
            lines += [
                "## SPECIFICATION & ARCHITECTURE",
                f"- Objective: {spec.get('objective', '')}",
                f"- Platform: {spec.get('platform', '')}",
                f"- Tech Stack: {json.dumps(spec.get('tech_stack', {}), ensure_ascii=False)}",
            ]
            if spec.get("architecture"):
                lines.append(f"- Architecture: {json.dumps(spec.get('architecture'), ensure_ascii=False)[:1500]}")
            lines.append("")

        lines += [
            "## TASK",
            f"**{task_name}**",
            "",
            task_description,
            "",
        ]

        if requirements:
            lines += ["## REQUIREMENTS"] + [f"- {r}" for r in requirements] + [""]
        if files_to_create:
            lines += ["## FILES TO CREATE"] + [f"- `{f}`" for f in files_to_create] + [""]
        if files_to_modify:
            lines += ["## FILES TO MODIFY"] + [f"- `{f}`" for f in files_to_modify] + [""]

        ac_list = acceptance or phase_data.get("acceptance_criteria") or []
        if ac_list:
            lines += ["## ACCEPTANCE CRITERIA"] + [f"- {a}" for a in ac_list] + [""]

        test_list = testing or phase_data.get("testing_requirements") or []
        if test_list:
            lines += ["## TESTING REQUIREMENTS"] + [f"- {t}" for t in test_list] + [""]

        lessons_block = LessonsDB(self.store).lessons_for_prompt_injection()
        if lessons_block:
            lines += [lessons_block, ""]

        # Include relevant previous failures from tasks or bugs
        failures = list(previous_failures or [])
        if not failures:
            for t in self.store.load_tasks():
                if t.get("status") == "FAILED" and t.get("phase") == phase_id and t.get("result"):
                    failures.append(f"{t.get('name', 'task')}: {str(t.get('result'))[:250]}")
        if failures:
            lines += ["## PREVIOUS FAILURES TO AVOID"] + [f"- {f}" for f in failures[-5:]] + [""]

        if extra_context:
            lines += ["## ADDITIONAL CONTEXT", extra_context, ""]

        lines.append("=" * 70)
        return "\n".join(lines)


class TaskExecutor:
    """Executes tasks through a verified backend and captures real evidence."""

    def __init__(
        self,
        store: PMStore,
        *,
        executor_fn: Optional[Callable[[str, dict], dict]] = None,
        workdir: Optional[str] = None,
        use_dev_agent: bool = False,
        timeout_sec: int = 180,
    ):
        self.store = store
        self.workdir = workdir
        self.use_dev_agent = use_dev_agent
        self.timeout_sec = max(5, int(timeout_sec))
        self._executor_fn = executor_fn
        self._active_lock = threading.Lock()
        self._active_keys: set[str] = set()

    def is_active(self, task_key: str) -> bool:
        with self._active_lock:
            return task_key in self._active_keys

    def _acquire(self, task_key: str) -> bool:
        with self._active_lock:
            if task_key in self._active_keys:
                return False
            self._active_keys.add(task_key)
            return True

    def _release(self, task_key: str) -> None:
        with self._active_lock:
            self._active_keys.discard(task_key)

    def _run_dev_agent(self, prompt: str, context: dict) -> dict:
        """Execute synchronously via actions.dev_agent._improve_folder when workdir is set."""
        if not self.workdir:
            return {
                "executed": False,
                "summary": "",
                "files_changed": [],
                "error": "dev_agent requires a target workdir.",
            }
        try:
            from actions import dev_agent as da
            folder = Path(self.workdir).resolve()
            if not folder.exists() or not folder.is_dir():
                return {
                    "executed": False,
                    "summary": "",
                    "files_changed": [],
                    "error": f"Workspace does not exist: {folder}",
                }
            result_text = da._improve_folder(folder, prompt, player=context.get("player"))
            return {
                "executed": True,
                "summary": str(result_text or "dev_agent completed"),
                "files_changed": [],
                "output": str(result_text or ""),
            }
        except Exception as exc:
            return {
                "executed": False,
                "summary": "",
                "files_changed": [],
                "error": f"dev_agent execution failed: {exc}",
            }

    def _run_subprocess_command(self, cmd: Any) -> dict:
        """Execute an explicit task shell/command if provided."""
        try:
            proc = subprocess.run(
                cmd,
                cwd=self.workdir,
                shell=isinstance(cmd, str),
                capture_output=True,
                text=True,
                timeout=self.timeout_sec,
            )
            out = ((proc.stdout or "") + ("\n" + proc.stderr if proc.stderr else "")).strip()
            ok = proc.returncode == 0
            return {
                "executed": True,
                "success": ok,
                "summary": f"Command exited with code {proc.returncode}",
                "output": out[:8000],
                "files_changed": [],
                "error": "" if ok else (out[:500] or f"Exit code {proc.returncode}"),
            }
        except Exception as exc:
            return {
                "executed": False,
                "summary": "",
                "files_changed": [],
                "output": "",
                "error": f"Subprocess execution error: {exc}",
            }

    def execute(self, task_key: str, prompt: str, context: dict) -> Dict[str, Any]:
        """Run one execution attempt, preventing duplicate concurrent execution."""
        if self.workdir:
            ws_path = Path(self.workdir)
            if not ws_path.exists() or not ws_path.is_dir():
                return {
                    "executed": False,
                    "duplicate": False,
                    "summary": "",
                    "output": "",
                    "files_changed": [],
                    "error": f"Workspace does not exist or is not a directory: {self.workdir}",
                    "started_at": _now(),
                    "finished_at": _now(),
                }

        if not self._acquire(task_key):
            return {
                "executed": False,
                "duplicate": True,
                "summary": "",
                "files_changed": [],
                "output": "",
                "error": f"Duplicate execution prevented for {task_key}.",
                "started_at": _now(),
                "finished_at": _now(),
            }

        started_at = _now()
        snap_before = SnapshotDiff.capture(self.workdir)
        try:
            if self._executor_fn is not None:
                res = self._executor_fn(prompt, context) or {}
            elif context.get("command"):
                res = self._run_subprocess_command(context["command"])
            elif self.use_dev_agent:
                res = self._run_dev_agent(prompt, context)
            else:
                res = {
                    "executed": False,
                    "summary": "Prompt generated and saved; no live executor attached.",
                    "files_changed": [],
                    "output": "",
                    "error": "No live executor_fn or dev_agent configured for autonomous execution.",
                }

            snap_after = SnapshotDiff.capture(self.workdir)
            detected_changes = SnapshotDiff.diff(snap_before, snap_after)
            reported_changes = list(res.get("files_changed") or [])
            merged_changes = sorted(set(reported_changes) | set(detected_changes))

            return {
                "executed": bool(res.get("executed", False)),
                "duplicate": False,
                "summary": str(res.get("summary") or ""),
                "output": str(res.get("output") or res.get("summary") or ""),
                "files_changed": merged_changes,
                "error": str(res.get("error") or ""),
                "started_at": started_at,
                "finished_at": _now(),
                "prompt_hash": hashlib.sha256(prompt.encode("utf-8", errors="replace")).hexdigest()[:12],
            }
        except Exception as exc:
            return {
                "executed": False,
                "duplicate": False,
                "summary": "",
                "output": "",
                "files_changed": [],
                "error": f"Executor raised {type(exc).__name__}: {exc}",
                "started_at": started_at,
                "finished_at": _now(),
            }
        finally:
            self._release(task_key)
