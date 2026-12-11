"""
core/pm/execution_result.py — Structured execution result contract.

Every executor returns an ExecutionResult (or its dict representation)
so AutonomousRunner never relies on unverified free-text claims.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import List


@dataclass
class ExecutionResult:
    executed: bool
    success: bool
    status: str  # COMPLETED | FAILED | TIMEOUT | BLOCKED | CANCELLED
    executor_name: str
    task_id: str = ""
    started_at: str = ""
    completed_at: str = ""
    duration: float = 0.0
    exit_code: int = -1
    stdout: str = ""
    stderr: str = ""
    error: str = ""
    files_changed: List[str] = field(default_factory=list)
    verification_status: str = "NOT_VERIFIED"

    def to_dict(self) -> dict:
        return asdict(self)
