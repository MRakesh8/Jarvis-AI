"""
core/pm/executor_registry.py — Discovers and selects available task executors.
"""
from __future__ import annotations

from typing import Dict, List, Optional

from core.pm.executor_adapter import AgyCliExecutor, DevAgentExecutor
from core.pm.executor_interface import ExecutorInterface


class ExecutorRegistry:
    """Registry of available live execution adapters."""

    def __init__(self, player=None):
        self._executors: Dict[str, ExecutorInterface] = {}
        self.register(AgyCliExecutor())
        self.register(DevAgentExecutor(player=player))

    def register(self, executor: ExecutorInterface) -> None:
        self._executors[executor.name] = executor

    def get(self, name: str) -> Optional[ExecutorInterface]:
        return self._executors.get(name)

    def available(self) -> List[ExecutorInterface]:
        return [ex for ex in self._executors.values() if ex.is_available()]

    def select_best(self, preferred: str = "") -> Optional[ExecutorInterface]:
        if preferred and preferred in self._executors:
            ex = self._executors[preferred]
            if ex.is_available():
                return ex
        for name in ("agy_cli", "dev_agent"):
            ex = self._executors.get(name)
            if ex and ex.is_available():
                return ex
        return None

    def summary(self) -> List[dict]:
        return [ex.capabilities() for ex in self._executors.values()]
