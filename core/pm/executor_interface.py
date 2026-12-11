"""
core/pm/executor_interface.py — Executor interface & workspace safety utilities.

Provides:
  - ExecutorInterface abstract base class
  - validate_workspace(): prevents escaping into system/protected directories
  - snapshot_workspace() / diff_snapshots(): real file-change detection
"""
from __future__ import annotations

import os
import threading
from abc import ABC, abstractmethod
from pathlib import Path
from typing import Dict, List, Optional, Tuple

from core.pm.execution_result import ExecutionResult

_SKIP_DIRS = {".git", ".venv", "__pycache__", "node_modules", ".pytest_cache"}
_PROTECTED_NAMES = {"windows", "system32", "program files", "program files (x86)"}


def validate_workspace(workspace: str | Path) -> Path:
    """Validate that a workspace path exists, is a directory, and is not a system root."""
    if not workspace or not str(workspace).strip():
        raise ValueError("Workspace path cannot be empty.")
    p = Path(workspace).expanduser().resolve()
    if not p.exists():
        raise ValueError(f"Workspace does not exist: {p}")
    if not p.is_dir():
        raise ValueError(f"Workspace is not a directory: {p}")
    # Reject filesystem root (e.g. C:\ or /)
    if p == p.parent:
        raise ValueError(f"Refusing to use filesystem root as workspace: {p}")
    if p.name.lower() in _PROTECTED_NAMES:
        raise ValueError(f"Refusing to use protected system directory as workspace: {p}")
    return p


def snapshot_workspace(root: Path, max_files: int = 5000) -> Dict[str, Tuple[int, int]]:
    """Capture {relative_path: (mtime_ns, size)} for files inside workspace."""
    snap: Dict[str, Tuple[int, int]] = {}
    count = 0
    for dirpath, dirnames, filenames in os.walk(root):
        dirnames[:] = [d for d in dirnames if d not in _SKIP_DIRS]
        for fn in filenames:
            full = Path(dirpath) / fn
            try:
                st = full.stat()
                rel = str(full.relative_to(root)).replace("\\", "/")
                snap[rel] = (st.st_mtime_ns, st.st_size)
                count += 1
                if count >= max_files:
                    return snap
            except OSError:
                continue
    return snap


def diff_snapshots(
    before: Dict[str, Tuple[int, int]],
    after: Dict[str, Tuple[int, int]],
) -> List[str]:
    """Return sorted list of files created, modified, or deleted."""
    changed = set()
    for path, meta in after.items():
        if path not in before or before[path] != meta:
            changed.add(path)
    for path in before:
        if path not in after:
            changed.add(path)
    return sorted(changed)


class ExecutorInterface(ABC):
    """Abstract base class for live task executors."""

    name: str = "base"

    @abstractmethod
    def is_available(self) -> bool:
        """Return True if the underlying tool/runtime is genuinely present."""

    def capabilities(self) -> dict:
        return {
            "name": self.name,
            "available": self.is_available(),
            "supports_timeout": True,
            "supports_cancel": False,
        }

    @abstractmethod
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
        """Execute a task prompt inside `workspace` and return an ExecutionResult."""
