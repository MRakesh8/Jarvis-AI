"""
core/pm/progress_monitor.py — Real-time progress snapshot & thread-safe UI reporting.

Reports:
  - Current phase & task
  - Total / completed / failed / blocked / pending tasks
  - Current attempt & verification state
  - Latest error & last checkpoint

Never creates or touches Qt widgets directly; only calls thread-safe `player`
methods (`write_log`, `show_content`) when `player` is provided.
"""
from __future__ import annotations

from typing import Any, Dict, Optional

from core.pm.checkpoint_manager import CheckpointManager
from core.pm.store import PMStore


class ProgressMonitor:
    """Computes and reports autonomous execution progress."""

    def __init__(self, store: PMStore, checkpoint: CheckpointManager, player=None, on_progress=None):
        self.store = store
        self.checkpoint = checkpoint
        self.player = player
        self.on_progress = on_progress

    def _count_roadmap_tasks(self) -> int:
        project = self.store.load_project()
        phases = project.get("phases") or []
        total = 0
        for p in phases:
            tasks = p.get("tasks") or []
            total += len(tasks) if tasks else 1
        return total

    def snapshot(self) -> Dict[str, Any]:
        """Build a complete progress snapshot from project roadmap and checkpoint."""
        state = self.checkpoint.load()
        total_tasks = self._count_roadmap_tasks()
        completed = len(state.get("completed_tasks") or [])
        failed = len(state.get("failed_tasks") or [])
        blocked = len(state.get("blocked_tasks") or [])
        pending = max(0, total_tasks - completed - failed - blocked)
        pct = int((completed / total_tasks) * 100) if total_tasks > 0 else 0

        ver = state.get("verification_result") or {}
        if not ver:
            ver_state = "NOT_RUN"
        elif ver.get("passed"):
            ver_state = "PASSED"
        else:
            ver_state = "FAILED"

        return {
            "project_id": self.store.project_id,
            "run_id": state.get("run_id", ""),
            "status": state.get("status", "IDLE"),
            "current_phase": state.get("current_phase", ""),
            "current_task": state.get("current_task", ""),
            "task_status": state.get("task_status", "PENDING"),
            "current_executor": state.get("executor_name", ""),
            "total_tasks": total_tasks,
            "completed_tasks": completed,
            "failed_tasks": failed,
            "blocked_tasks": blocked,
            "pending_tasks": pending,
            "progress_pct": pct,
            "current_attempt": int(state.get("execution_attempt") or 0),
            "retry_count": int(state.get("retry_count") or 0),
            "verification_state": ver_state,
            "latest_output": str(state.get("execution_output") or "")[:400],
            "latest_error": state.get("error", ""),
            "last_checkpoint": state.get("last_checkpoint", ""),
            "last_successful_task": state.get("last_successful_task", ""),
            "stop_after_task": bool(state.get("stop_after_task", False)),
            "pending_approval": state.get("pending_approval"),
        }

    def format_summary(self, snap: Optional[Dict[str, Any]] = None) -> str:
        """Human-readable progress report."""
        s = snap or self.snapshot()
        lines = [
            f"Project: {s['project_id']} | Status: {s['status']} ({s['progress_pct']}%)",
            f"Phase: {s['current_phase'] or 'None'} | Task: {s['current_task'] or 'None'} ({s['task_status']})",
            f"Tasks: {s['completed_tasks']}/{s['total_tasks']} completed, "
            f"{s['failed_tasks']} failed, {s['blocked_tasks']} blocked, {s['pending_tasks']} pending",
            f"Attempt: {s['current_attempt']} | Verification: {s['verification_state']}",
            f"Last Checkpoint: {s['last_checkpoint'] or 'Never'}",
        ]
        if s["latest_error"]:
            lines.append(f"Latest Error: {s['latest_error']}")
        if s["pending_approval"]:
            lines.append(f"Pending Approval: {s['pending_approval']}")
        return "\n".join(lines)

    def log(self, message: str) -> None:
        """Emit a thread-safe log line to the JARVIS UI and optional progress callback."""
        if self.player is not None:
            try:
                self.player.write_log(f"JARVIS [PM]: {message}")
            except Exception:
                pass
        if callable(self.on_progress):
            try:
                self.on_progress(self.snapshot())
            except Exception:
                pass

    def publish_panel(self, title: Optional[str] = None) -> Dict[str, Any]:
        """Push the current progress summary to the UI content panel."""
        snap = self.snapshot()
        if self.player is not None:
            try:
                self.player.show_content(
                    title or f"PM Progress: {self.store.project_id}",
                    self.format_summary(snap),
                )
            except Exception:
                pass
        return snap
