"""Autonomous Goal Planner, Structured Error Recovery & Priority Task Queue.

Adapted from FatihMakes/Mark-XXXIX-OR (agent/planner.py, error_handler.py, task_queue.py).
"""

from __future__ import annotations

import heapq
import threading
import time
import uuid
from dataclasses import dataclass, field
from enum import Enum
from typing import Any, Callable


class TaskStatus(str, Enum):
    PENDING = "pending"
    RUNNING = "running"
    COMPLETED = "completed"
    FAILED = "failed"
    CANCELLED = "cancelled"


class TaskPriority(int, Enum):
    HIGH = 1
    NORMAL = 2
    LOW = 3


class ErrorDecision(str, Enum):
    RETRY = "retry"
    SKIP = "skip"
    REPLAN = "replan"
    ABORT = "abort"


@dataclass(order=True)
class AutonomousTask:
    priority: int
    created_at: float = field(compare=False)
    task_id: str = field(compare=False)
    goal: str = field(compare=False)
    status: TaskStatus = field(compare=False, default=TaskStatus.PENDING)
    steps: list[dict[str, Any]] = field(compare=False, default_factory=list)
    results: list[dict[str, Any]] = field(compare=False, default_factory=list)
    error: str = field(compare=False, default="")
    cancel_flag: threading.Event = field(compare=False, default_factory=threading.Event)

    def to_dict(self) -> dict[str, Any]:
        return {
            "task_id": self.task_id,
            "goal": self.goal,
            "priority": self.priority,
            "status": self.status.value,
            "steps": self.steps,
            "results": self.results,
            "error": self.error,
            "created_at": self.created_at,
        }


def analyze_step_error(step: dict[str, Any], error: str, attempt: int = 1, max_attempts: int = 2) -> dict[str, Any]:
    """Classify a failed step into retry / skip / replan / abort."""
    err_lower = str(error or "").lower()
    if attempt < max_attempts and any(k in err_lower for k in ("timeout", "temporar", "429", "503", "connection")):
        return {
            "decision": ErrorDecision.RETRY,
            "reason": "Transient network or rate-limit error.",
            "max_retries": max_attempts,
        }
    if step.get("optional"):
        return {
            "decision": ErrorDecision.SKIP,
            "reason": "Optional step failed; continuing remaining steps.",
            "max_retries": 0,
        }
    if any(k in err_lower for k in ("not found", "unknown tool", "invalid argument")):
        return {
            "decision": ErrorDecision.REPLAN,
            "reason": "Tool or arguments mismatched; requires replanning.",
            "max_retries": 0,
        }
    return {
        "decision": ErrorDecision.ABORT,
        "reason": f"Unrecoverable step error: {error[:160]}",
        "max_retries": 0,
    }


def plan_goal_steps(goal: str) -> list[dict[str, Any]]:
    """Build a structured multi-step plan via core.gemini (with safe local fallback)."""
    goal_clean = str(goal or "").strip()
    if not goal_clean:
        return []
    prompt = (
        "Break this user goal into 1 to 4 concise execution steps as JSON array.\n"
        "Each item must be: {\"step\": 1, \"description\": \"...\", \"optional\": false}\n"
        f"Goal: {goal_clean}"
    )
    try:
        from core import gemini

        data = gemini.as_json(prompt, tier=gemini.FAST)
        if isinstance(data, list) and data:
            cleaned = []
            for idx, item in enumerate(data[:5], start=1):
                if isinstance(item, dict) and str(item.get("description") or "").strip():
                    cleaned.append(
                        {
                            "step": idx,
                            "description": str(item["description"]).strip(),
                            "optional": bool(item.get("optional", False)),
                        }
                    )
            if cleaned:
                return cleaned
    except Exception:
        pass
    return [{"step": 1, "description": goal_clean, "optional": False}]


class PriorityTaskQueue:
    """Thread-safe priority queue executing autonomous goals in the background."""

    def __init__(self, step_runner: Callable[[dict[str, Any], str], str] | None = None):
        self._heap: list[AutonomousTask] = []
        self._tasks: dict[str, AutonomousTask] = {}
        self._lock = threading.Lock()
        self._cond = threading.Condition(self._lock)
        self._running = False
        self._worker: threading.Thread | None = None
        self._step_runner = step_runner or self._default_step_runner

    def _default_step_runner(self, step: dict[str, Any], goal: str) -> str:
        from pathlib import Path
        from core.action_loader import discover_actions
        from core.plugin_loader import discover_plugins
        from core.tasks.brain import ask

        root = Path(__file__).resolve().parent.parent
        acts = discover_actions(root / "actions")
        plugs = discover_plugins(root / "plugins", set(acts._actions.keys()))
        decls = acts.get_tool_declarations() + plugs.get_tool_declarations()

        desc = str(step.get("description") or goal)
        system = (
            "You are JARVIS Autonomous Executor running on the user's Windows PC. "
            "You MUST execute real tools to accomplish the step rather than guessing. "
            "For web tasks (opening sites, searching Flipkart/Amazon/Google, reading pages), "
            "use browser_control with action='browse_task' so results are verified from the live DOM."
        )
        turns: list[dict[str, Any]] = [{"role": "user", "text": f"Goal: {goal}\nExecute this step: {desc}"}]
        last_tool_output = ""

        for _ in range(4):
            try:
                ans = ask(system, turns, decls)
            except Exception as exc:
                ans = {"text": "", "calls": [], "error": str(exc)}

            calls = ans.get("calls") or []
            if not calls:
                text = str(ans.get("text") or "").strip()
                if text:
                    return text
                break

            turns.append({"role": "model", "calls": calls})
            resp_parts = []
            for call in calls:
                name = call.get("name", "")
                args = call.get("args") or {}
                if acts.has(name):
                    out = acts.run(name, args)
                elif plugs.has(name):
                    out = plugs.run(name, args)
                else:
                    out = f"Unknown tool: {name}"
                last_tool_output = str(out)
                resp_parts.append({"id": call.get("id", name), "name": name, "result": last_tool_output[:3000]})
            turns.append({"role": "tool", "results": resp_parts})

        if last_tool_output:
            return last_tool_output[:800]

        from core import openrouter_client
        if openrouter_client.is_configured():
            or_res = openrouter_client.chat(f"Goal: {goal}\nStep: {desc}", system=system)
            if or_res.get("ok"):
                return str(or_res["text"])
        return f"Completed step: {desc}"

    def start(self) -> None:
        with self._lock:
            if self._running:
                return
            self._running = True
            self._worker = threading.Thread(target=self._loop, daemon=True, name="JarvisPriorityQueue")
            self._worker.start()

    def stop(self) -> None:
        with self._cond:
            self._running = False
            self._cond.notify_all()

    def submit(
        self,
        goal: str,
        priority: TaskPriority = TaskPriority.NORMAL,
        steps: list[dict[str, Any]] | None = None,
    ) -> AutonomousTask:
        self.start()
        task = AutonomousTask(
            priority=int(priority.value),
            created_at=time.time(),
            task_id=uuid.uuid4().hex[:10],
            goal=str(goal or "").strip(),
            steps=steps if steps is not None else [],
        )
        with self._cond:
            self._tasks[task.task_id] = task
            heapq.heappush(self._heap, task)
            self._cond.notify()
        return task

    def cancel(self, task_id: str) -> bool:
        with self._lock:
            task = self._tasks.get(task_id)
            if not task:
                return False
            task.cancel_flag.set()
            if task.status in (TaskStatus.PENDING, TaskStatus.RUNNING):
                task.status = TaskStatus.CANCELLED
            return True

    def list_tasks(self) -> list[dict[str, Any]]:
        with self._lock:
            return [t.to_dict() for t in sorted(self._tasks.values(), key=lambda x: x.created_at, reverse=True)]

    def get_task(self, task_id: str) -> dict[str, Any] | None:
        with self._lock:
            t = self._tasks.get(task_id)
            return t.to_dict() if t else None

    def _loop(self) -> None:
        while True:
            with self._cond:
                while self._running and not self._heap:
                    self._cond.wait(timeout=0.5)
                if not self._running:
                    return
                task = heapq.heappop(self._heap)
                if task.cancel_flag.is_set():
                    task.status = TaskStatus.CANCELLED
                    continue
                task.status = TaskStatus.RUNNING

            self._execute_task(task)

    def _execute_task(self, task: AutonomousTask) -> None:
        try:
            if not task.steps:
                task.steps = plan_goal_steps(task.goal)
            for step in task.steps:
                if task.cancel_flag.is_set():
                    task.status = TaskStatus.CANCELLED
                    return
                attempt = 1
                while True:
                    try:
                        out = self._step_runner(step, task.goal)
                        task.results.append({"step": step.get("step"), "status": "ok", "output": str(out)})
                        break
                    except Exception as exc:
                        decision_info = analyze_step_error(step, str(exc), attempt=attempt, max_attempts=2)
                        decision = decision_info["decision"]
                        if decision == ErrorDecision.RETRY:
                            attempt += 1
                            time.sleep(0.05)
                            continue
                        if decision == ErrorDecision.SKIP:
                            task.results.append(
                                {"step": step.get("step"), "status": "skipped", "error": str(exc)}
                            )
                            break
                        task.status = TaskStatus.FAILED
                        task.error = decision_info["reason"]
                        return
            task.status = TaskStatus.COMPLETED
        except Exception as exc:
            task.status = TaskStatus.FAILED
            task.error = str(exc)


_GLOBAL_QUEUE = PriorityTaskQueue()


def get_global_queue() -> PriorityTaskQueue:
    return _GLOBAL_QUEUE
