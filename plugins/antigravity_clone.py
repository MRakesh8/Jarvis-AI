"""Antigravity Clone plugin: multi-step Plan -> Execute -> Verify -> Fix inside JARVIS."""

from __future__ import annotations

from core import agentic_brain

PLUGIN = {
    "name": "antigravity_clone",
    "description": (
        "Antigravity-grade autonomous agent for complex multi-step tasks: "
        "deep web/shopping+review verification, codebase reading/searching, command execution, "
        "and self-verified multi-step execution (action: run_task | run_background | status)."
    ),
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "action": {
                "type": "STRING",
                "description": "run_task (wait for verified answer), run_background, or status.",
            },
            "goal": {"type": "STRING", "description": "Detailed multi-step goal to accomplish and verify."},
        },
        "required": ["action"],
    },
}


def run(parameters: dict, player=None, session_memory=None) -> str:
    try:
        params = parameters or {}
        action = str(params.get("action") or "run_task").strip().lower()

        if action == "status":
            runs = agentic_brain.list_agentic_runs()
            if not runs:
                return "No Antigravity agentic tasks have run yet."
            latest = runs[0]
            return f"Latest run [{latest['run_id']}] ({latest['status']}): {latest['goal'][:100]}"

        goal = str(params.get("goal") or "").strip()
        if not goal:
            return "Please provide a goal for antigravity_clone."

        if action == "run_background":
            info = agentic_brain.launch_agentic_background(goal, player=player)
            return f"Started Antigravity background task {info['run_id']} for: {goal}"

        res = agentic_brain.run_agentic_task(goal, player=player)
        return str(res.get("reply") or "Completed.")[:600]
    except Exception as exc:
        return f"Antigravity clone error: {exc}"
