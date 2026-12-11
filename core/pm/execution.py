"""
core/pm/execution.py — Task execution tracker.

Tracks every task across phases with statuses:
  PENDING, READY, IN_PROGRESS, COMPLETED, FAILED, BLOCKED, NEEDS_REVIEW
"""
from __future__ import annotations

from datetime import datetime
from typing import List, Optional

from core.pm.store import PMStore

TASK_STATUSES = (
    "PENDING",
    "READY",
    "IN_PROGRESS",
    "COMPLETED",
    "FAILED",
    "BLOCKED",
    "NEEDS_REVIEW",
)


class ExecutionTracker:
    """Tracks task execution, timing, changed files, tests, and verification."""

    def __init__(self, store: PMStore):
        self.store = store

    def create_task(
        self,
        phase: str,
        objective: str,
        *,
        name: str = "",
        prompt: str = "",
        environment: str = "STANDARD_ANTIGRAVITY",
        status: str = "PENDING",
    ) -> dict:
        status = status.upper()
        if status not in TASK_STATUSES:
            status = "PENDING"
        return self.store.add_task({
            "phase": phase,
            "name": name or objective[:60],
            "objective": objective,
            "prompt": prompt,
            "execution_environment": environment,
            "status": status,
            "start_time": "",
            "completion_time": "",
            "result": "",
            "files_changed": [],
            "test_results": "",
            "bugs": [],
            "verification_evidence": "",
        })

    def start_task(self, task_id: str, environment: str = "") -> Optional[dict]:
        updates = {
            "status": "IN_PROGRESS",
            "start_time": datetime.now().isoformat(timespec="seconds"),
        }
        if environment:
            updates["execution_environment"] = environment
        return self.store.update_task(task_id, **updates)

    def complete_task(
        self,
        task_id: str,
        result: str,
        *,
        files_changed: Optional[List[str]] = None,
        test_results: str = "",
        bugs: Optional[List[str]] = None,
        verification_evidence: str = "",
        needs_review: bool = False,
    ) -> Optional[dict]:
        status = "NEEDS_REVIEW" if needs_review else "COMPLETED"
        return self.store.update_task(
            task_id,
            status=status,
            completion_time=datetime.now().isoformat(timespec="seconds"),
            result=result,
            files_changed=files_changed or [],
            test_results=test_results,
            bugs=bugs or [],
            verification_evidence=verification_evidence,
        )

    def fail_task(self, task_id: str, reason: str, bugs: Optional[List[str]] = None) -> Optional[dict]:
        return self.store.update_task(
            task_id,
            status="FAILED",
            completion_time=datetime.now().isoformat(timespec="seconds"),
            result=reason,
            bugs=bugs or [],
        )

    def block_task(self, task_id: str, reason: str) -> Optional[dict]:
        return self.store.update_task(
            task_id,
            status="BLOCKED",
            result=reason,
        )

    def list_tasks(self, phase: Optional[str] = None) -> List[dict]:
        tasks = self.store.load_tasks()
        if phase:
            return [t for t in tasks if t.get("phase") == phase]
        return tasks

    def summary(self) -> dict:
        tasks = self.store.load_tasks()
        counts = {s: 0 for s in TASK_STATUSES}
        for t in tasks:
            s = t.get("status", "PENDING")
            counts[s] = counts.get(s, 0) + 1
        return {"total": len(tasks), **counts}
