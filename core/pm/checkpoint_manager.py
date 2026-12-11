"""
core/pm/checkpoint_manager.py — Persistent checkpointing and crash recovery.

Persists full autonomous execution state to `<project_root>/checkpoint.json`
using PMStore's atomic file-write primitives so interruptions, pauses, or
cancellations never corrupt state.
"""
from __future__ import annotations

import threading
from pathlib import Path
from typing import Any, Dict, List, Optional

from core.pm.store import PMStore, _now, _read, _write

VALID_RUNNER_STATUSES = (
    "IDLE",
    "RUNNING",
    "PAUSED",
    "CANCELLED",
    "NEEDS_APPROVAL",
    "BLOCKED",
    "COMPLETED",
    "FAILED",
)


def _default_checkpoint(project_id: str) -> Dict[str, Any]:
    return {
        "project_id": project_id,
        "run_id": "",
        "status": "IDLE",
        "current_phase": "",
        "current_task": "",
        "current_task_id": "",
        "task_status": "PENDING",
        "executor_name": "",
        "execution_attempt": 0,
        "retry_count": 0,
        "generated_prompt": "",
        "execution_output": "",
        "changed_files": [],
        "verification_result": {},
        "bugs": [],
        "lessons": [],
        "completed_tasks": [],
        "failed_tasks": [],
        "blocked_tasks": [],
        "in_progress_tasks": [],
        "last_successful_task": "",
        "pending_approval": None,
        "stop_after_task": False,
        "error": "",
        "last_checkpoint": "",
        "interrupted_recovery_count": 0,
        "recovery_log": [],
    }


class CheckpointManager:
    """Thread-safe checkpoint persistence and interruption recovery."""

    def __init__(self, store: PMStore, filename: str = "checkpoint.json"):
        self.store = store
        self.path: Path = store.root / filename
        self._lock = threading.RLock()

    def load(self) -> Dict[str, Any]:
        """Load the current checkpoint from disk, filling any missing defaults."""
        with self._lock:
            base = _default_checkpoint(self.store.project_id)
            data = _read(self.path, {})
            if isinstance(data, dict):
                base.update(data)
            return base

    def save(self, **updates: Any) -> Dict[str, Any]:
        """Atomically update and persist checkpoint fields."""
        with self._lock:
            state = self.load()
            for k, v in updates.items():
                if k == "status" and v is not None:
                    val = str(v).upper()
                    if val not in VALID_RUNNER_STATUSES:
                        raise ValueError(f"Invalid runner status: {v!r}")
                    state[k] = val
                else:
                    state[k] = v
            state["last_checkpoint"] = _now()
            _write(self.path, state)
            return state

    def mark_task_started(
        self,
        task_key: str,
        task_id: str,
        phase_id: str,
        task_name: str,
        attempt: int,
        prompt: str,
    ) -> Dict[str, Any]:
        """Record that a task execution attempt has started."""
        with self._lock:
            state = self.load()
            in_prog = list(state.get("in_progress_tasks") or [])
            if task_key not in in_prog:
                in_prog.append(task_key)
            return self.save(
                status="RUNNING",
                current_phase=phase_id,
                current_task=task_name,
                current_task_id=task_id,
                task_status="IN_PROGRESS",
                execution_attempt=attempt,
                generated_prompt=prompt[:12000],
                in_progress_tasks=in_prog,
                error="",
            )

    def mark_task_completed(
        self,
        task_key: str,
        execution_output: str,
        verification_result: Dict[str, Any],
        bugs: Optional[List[str]] = None,
        lessons: Optional[List[str]] = None,
        changed_files: Optional[List[str]] = None,
    ) -> Dict[str, Any]:
        """Record successful task completion and verification."""
        with self._lock:
            state = self.load()
            completed = list(state.get("completed_tasks") or [])
            if task_key not in completed:
                completed.append(task_key)
            in_prog = [k for k in (state.get("in_progress_tasks") or []) if k != task_key]
            failed = [k for k in (state.get("failed_tasks") or []) if k != task_key]
            blocked = [k for k in (state.get("blocked_tasks") or []) if k != task_key]

            all_bugs = list(dict.fromkeys((state.get("bugs") or []) + (bugs or [])))
            all_lessons = list(dict.fromkeys((state.get("lessons") or []) + (lessons or [])))
            all_files = sorted(set(state.get("changed_files") or []) | set(changed_files or []))

            return self.save(
                task_status="COMPLETED",
                execution_output=execution_output[:12000],
                changed_files=all_files,
                verification_result=verification_result,
                completed_tasks=completed,
                in_progress_tasks=in_prog,
                failed_tasks=failed,
                blocked_tasks=blocked,
                bugs=all_bugs,
                lessons=all_lessons,
                last_successful_task=task_key,
            )

    def mark_task_failed(
        self,
        task_key: str,
        error: str,
        *,
        blocked: bool = False,
        execution_output: str = "",
        verification_result: Optional[Dict[str, Any]] = None,
        bugs: Optional[List[str]] = None,
    ) -> Dict[str, Any]:
        """Record task failure or blocked state, preserving evidence."""
        with self._lock:
            state = self.load()
            in_prog = [k for k in (state.get("in_progress_tasks") or []) if k != task_key]
            failed = list(state.get("failed_tasks") or [])
            blocked_list = list(state.get("blocked_tasks") or [])

            if blocked:
                if task_key not in blocked_list:
                    blocked_list.append(task_key)
                task_status = "BLOCKED"
                runner_status = "BLOCKED"
            else:
                if task_key not in failed:
                    failed.append(task_key)
                task_status = "FAILED"
                runner_status = "FAILED"

            all_bugs = list(dict.fromkeys((state.get("bugs") or []) + (bugs or [])))
            return self.save(
                status=runner_status,
                task_status=task_status,
                execution_output=execution_output[:12000],
                verification_result=verification_result or state.get("verification_result", {}),
                in_progress_tasks=in_prog,
                failed_tasks=failed,
                blocked_tasks=blocked_list,
                bugs=all_bugs,
                error=error,
            )

    def validate(self) -> List[str]:
        """Validate loaded checkpoint structure and return any integrity warnings."""
        state = self.load()
        warnings: List[str] = []
        if state.get("status") not in VALID_RUNNER_STATUSES:
            warnings.append(f"Invalid status: {state.get('status')!r}")
        for list_key in ("completed_tasks", "failed_tasks", "blocked_tasks", "in_progress_tasks", "bugs", "lessons"):
            if not isinstance(state.get(list_key), list):
                warnings.append(f"Field '{list_key}' is not a list")
        return warnings

    def recover(self, *, workspace_files: Optional[List[str]] = None) -> Dict[str, Any]:
        """Recover safely after an unexpected interruption.

        - Validates checkpoint fields.
        - Clears stale `in_progress_tasks` so interrupted tasks become eligible again.
        - Transitions stale `RUNNING` status to `PAUSED` (ready to resume) and increments
          `interrupted_recovery_count`.
        - Preserves completed, failed, blocked tasks, bugs, and lessons.
        - Records recovery actions in `recovery_log`.
        """
        with self._lock:
            state = self.load()
            warnings = self.validate()
            if warnings:
                state["status"] = "PAUSED" if state.get("status") not in VALID_RUNNER_STATUSES else state["status"]
            was_running = state.get("status") == "RUNNING" or bool(state.get("in_progress_tasks"))
            if not was_running:
                return state
            count = int(state.get("interrupted_recovery_count") or 0) + 1
            interrupted = list(state.get("in_progress_tasks") or [])
            log = list(state.get("recovery_log") or [])
            log.append({
                "timestamp": _now(),
                "interrupted_tasks": interrupted,
                "workspace_files_count": len(workspace_files or []),
                "warnings": warnings,
                "action": "Reset interrupted tasks to PENDING and status to PAUSED",
            })
            return self.save(
                status="PAUSED",
                task_status="PENDING",
                in_progress_tasks=[],
                stop_after_task=False,
                interrupted_recovery_count=count,
                recovery_log=log[-20:],
                error=state.get("error") or "Recovered from interruption; ready to resume.",
            )

    def reset(self) -> Dict[str, Any]:
        """Reset checkpoint to clean IDLE state."""
        with self._lock:
            fresh = _default_checkpoint(self.store.project_id)
            fresh["last_checkpoint"] = _now()
            _write(self.path, fresh)
            return fresh
