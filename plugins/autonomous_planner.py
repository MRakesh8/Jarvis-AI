"""Autonomous Goal Planner & OpenRouter Fallback plugin (adapted from FatihMakes/Mark-XXXIX-OR)."""

from __future__ import annotations

from typing import Any

from core import autonomous_agent, openrouter_client

PLUGIN = {
    "name": "autonomous_planner",
    "description": (
        "Queue multi-step autonomous goals with priority & error recovery (submit_goal, list_goals, "
        "cancel_goal), or query OpenRouter free multi-model fallback (openrouter_chat)."
    ),
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "action": {
                "type": "STRING",
                "description": "Action: submit_goal, list_goals, cancel_goal, or openrouter_chat.",
            },
            "goal": {"type": "STRING", "description": "Goal or prompt text."},
            "priority": {"type": "STRING", "description": "Priority: high, normal, or low."},
            "task_id": {"type": "STRING", "description": "Task ID for cancel_goal."},
        },
        "required": ["action"],
    },
}


def _priority_from_str(val: str) -> autonomous_agent.TaskPriority:
    v = str(val or "normal").strip().lower()
    if v == "high":
        return autonomous_agent.TaskPriority.HIGH
    if v == "low":
        return autonomous_agent.TaskPriority.LOW
    return autonomous_agent.TaskPriority.NORMAL


def run(parameters: dict, player=None, session_memory=None) -> str:
    try:
        params = parameters or {}
        action = str(params.get("action") or "").strip().lower()
        queue = autonomous_agent.get_global_queue()

        if action == "submit_goal":
            goal = str(params.get("goal") or "").strip()
            if not goal:
                return "Please provide a goal to queue."
            prio = _priority_from_str(str(params.get("priority") or "normal"))
            task = queue.submit(goal, priority=prio)
            if player is not None:
                try:
                    player.write_log(f"Autonomous goal queued [{task.task_id}]: {goal}")
                except Exception:
                    pass
            return f"Queued goal '{goal}' with ID {task.task_id}."

        if action == "list_goals":
            tasks = queue.list_tasks()
            if not tasks:
                return "No autonomous goals queued."
            lines = [f"{t['task_id']} [{t['status']}] {t['goal']}" for t in tasks[:6]]
            if player is not None:
                try:
                    player.show_content("Autonomous Goals", "\n".join(lines))
                except Exception:
                    pass
            return f"{len(tasks)} goal(s) in queue. Latest: {tasks[0]['goal']} ({tasks[0]['status']})."

        if action == "cancel_goal":
            tid = str(params.get("task_id") or "").strip()
            ok = queue.cancel(tid)
            return f"Cancelled goal {tid}." if ok else f"Goal '{tid}' not found."

        if action == "openrouter_chat":
            prompt = str(params.get("goal") or "").strip()
            if not prompt:
                return "Please provide a prompt for OpenRouter."
            res = openrouter_client.chat(prompt)
            if res.get("ok"):
                if player is not None:
                    try:
                        player.show_content(f"OpenRouter ({res['model']})", res["text"])
                    except Exception:
                        pass
                return res["text"][:400]
            return f"OpenRouter unavailable: {res.get('error')}"

        return "Unknown action. Use submit_goal, list_goals, cancel_goal, or openrouter_chat."
    except Exception as exc:
        return f"Autonomous planner error: {exc}"
