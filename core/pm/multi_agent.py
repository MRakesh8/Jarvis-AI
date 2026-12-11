"""
core/pm/multi_agent.py — Future multi-agent orchestration interfaces.

Prepares clean contracts and conflict-detection primitives for future parallel
worker agents (Master Orchestrator -> Worker Agents A/B with isolated workspaces
and explicit file ownership).

Does NOT launch parallel editing in Phase 4; single-agent continuous mode
remains the default.
"""
from __future__ import annotations

import threading
from abc import ABC, abstractmethod
from dataclasses import asdict, dataclass, field
from datetime import datetime
from typing import Any, Dict, List, Optional, Set, Tuple

WORKER_STATES: Tuple[str, ...] = (
    "AVAILABLE",
    "IDLE",
    "ASSIGNED",
    "RUNNING",
    "VERIFYING",
    "COMPLETED",
    "FAILED",
    "BLOCKED",
    "PAUSED",
    "CANCELLED",
)


def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


@dataclass
class TaskBoardEntry:
    """One task entry on a shared multi-agent task board."""
    task_key: str
    phase_id: str
    title: str
    project_id: str = ""
    description: str = ""
    dependencies: List[str] = field(default_factory=list)
    owned_files: List[str] = field(default_factory=list)
    owner_agent: str = ""
    workspace_path: str = ""
    status: str = "PENDING"  # PENDING, ASSIGNED, RUNNING, VERIFYING, COMPLETED, FAILED, BLOCKED, PAUSED, CANCELLED
    attempt: int = 0
    started_at: str = ""
    completed_at: str = ""
    executor: str = ""
    output: str = ""
    verification_result: Dict[str, Any] = field(default_factory=dict)
    error: str = ""
    checkpoint: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class WorkerStatus:
    """Live state of one parallel worker."""
    worker_id: str
    state: str = "AVAILABLE"
    current_task: str = ""
    workspace_path: str = ""
    owned_files: List[str] = field(default_factory=list)
    attempt: int = 0
    latest_output: str = ""
    latest_error: str = ""
    logs: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


class WorkspaceIsolationPolicy:
    """Enforces workspace & file-ownership isolation between parallel workers."""

    @staticmethod
    def validate_isolation(entries: List[TaskBoardEntry]) -> List[str]:
        """Return conflict descriptions if active workers share a workspace or file."""
        conflicts: List[str] = []
        active = [e for e in entries if e.status in ("CLAIMED", "ASSIGNED", "RUNNING", "VERIFYING", "IN_PROGRESS")]
        seen_workspaces: Dict[str, str] = {}
        seen_files: Dict[str, str] = {}

        for e in active:
            if e.workspace_path:
                prev = seen_workspaces.get(e.workspace_path)
                if prev and prev != e.owner_agent:
                    conflicts.append(
                        f"Workspace '{e.workspace_path}' claimed by both '{prev}' and '{e.owner_agent}'."
                    )
                seen_workspaces[e.workspace_path] = e.owner_agent

            for f in e.owned_files:
                prev_owner = seen_files.get(f)
                if prev_owner and prev_owner != e.owner_agent:
                    conflicts.append(
                        f"File '{f}' owned by both '{prev_owner}' and '{e.owner_agent}'."
                    )
                seen_files[f] = e.owner_agent

        return conflicts


class SharedTaskBoard:
    """Thread-safe task board for coordinating future worker agents."""

    def __init__(self):
        self._lock = threading.RLock()
        self._entries: Dict[str, TaskBoardEntry] = {}

    def register(self, entry: TaskBoardEntry) -> None:
        with self._lock:
            self._entries[entry.task_key] = entry

    def claim(
        self,
        task_key: str,
        agent_id: str,
        *,
        workspace_path: str = "",
        owned_files: Optional[List[str]] = None,
    ) -> bool:
        """Atomically claim a pending task if dependencies and isolation allow."""
        with self._lock:
            entry = self._entries.get(task_key)
            if entry is None or entry.status != "PENDING":
                return False
            completed: Set[str] = {k for k, v in self._entries.items() if v.status == "COMPLETED"}
            if not all(dep in completed for dep in entry.dependencies):
                return False

            candidate = TaskBoardEntry(
                task_key=entry.task_key,
                phase_id=entry.phase_id,
                title=entry.title,
                project_id=entry.project_id,
                description=entry.description,
                dependencies=list(entry.dependencies),
                owner_agent=agent_id,
                workspace_path=workspace_path,
                owned_files=list(owned_files if owned_files is not None else entry.owned_files),
                status="ASSIGNED",
                attempt=entry.attempt + 1,
                started_at=_now(),
                checkpoint=_now(),
            )
            probe = [v for k, v in self._entries.items() if k != task_key] + [candidate]
            if WorkspaceIsolationPolicy.validate_isolation(probe):
                return False

            self._entries[task_key] = candidate
            return True

    def update_entry(self, task_key: str, **fields: Any) -> Optional[TaskBoardEntry]:
        with self._lock:
            entry = self._entries.get(task_key)
            if entry is None:
                return None
            for k, v in fields.items():
                if hasattr(entry, k):
                    setattr(entry, k, v)
            entry.checkpoint = _now()
            return entry

    def select_parallel_pair(self, max_workers: int = 2) -> List[TaskBoardEntry]:
        """Select up to `max_workers` (capped at 2) independent eligible tasks.

        If independence (disjoint non-empty `owned_files`) cannot be proven,
        returns at most 1 task so execution falls back to sequential mode.
        """
        with self._lock:
            cap = max(1, min(2, int(max_workers)))
            completed: Set[str] = {k for k, v in self._entries.items() if v.status == "COMPLETED"}
            eligible = [
                e for e in self._entries.values()
                if e.status == "PENDING" and all(dep in completed for dep in e.dependencies)
            ]
            if not eligible:
                return []
            first = eligible[0]
            if cap == 1 or not first.owned_files:
                return [first]

            selected = [first]
            claimed_files: Set[str] = set(first.owned_files)
            for cand in eligible[1:]:
                if not cand.owned_files:
                    continue
                if claimed_files.isdisjoint(cand.owned_files):
                    selected.append(cand)
                    claimed_files.update(cand.owned_files)
                    if len(selected) >= cap:
                        break
            return selected

    def complete(self, task_key: str) -> None:
        with self._lock:
            if task_key in self._entries:
                self._entries[task_key].status = "COMPLETED"
                self._entries[task_key].completed_at = _now()
                self._entries[task_key].checkpoint = _now()

    def snapshot(self) -> List[Dict[str, Any]]:
        with self._lock:
            return [e.to_dict() for e in self._entries.values()]

    def list_entries(self) -> List[TaskBoardEntry]:
        with self._lock:
            return list(self._entries.values())


class WorkerAgentInterface(ABC):
    """Contract for a future isolated worker agent."""

    @property
    @abstractmethod
    def agent_id(self) -> str: ...

    @abstractmethod
    def execute_assigned(self, entry: TaskBoardEntry, prompt: str) -> dict: ...


class MasterOrchestratorInterface(ABC):
    """Contract for a future master orchestrator coordinating multiple workers."""

    @abstractmethod
    def dispatch_eligible(self, board: SharedTaskBoard) -> int: ...

    @abstractmethod
    def integrate_and_verify(self, board: SharedTaskBoard) -> dict: ...
