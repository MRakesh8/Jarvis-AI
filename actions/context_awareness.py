"""
actions/context_awareness.py — Session context & continuity tool for JARVIS.

Auto-discovered by core.action_loader via TOOL. Uses existing player.show_content()
to display concise context status without redesigning the main UI.
"""
from __future__ import annotations

from core.context import DesktopContextEngine

_ENGINE = DesktopContextEngine()


def context_awareness(parameters: dict, player=None) -> str:
    try:
        p = dict(parameters or {})
        action = str(p.get("action") or "status").strip().lower()
        question = str(p.get("question") or "").strip()
        project_hint = str(p.get("project") or "").strip()

        if action == "reset":
            _ENGINE.reset_context()
            if player is not None:
                try:
                    player.show_content("SESSION CONTEXT", "Session context cleared.")
                except Exception:
                    pass
            return "Sir, I've cleared the current session context."

        if action == "refresh":
            _ENGINE.refresh_desktop(capture_screen=bool(p.get("capture_screen", False)))
            _ENGINE.refresh_project_and_tasks(project_hint=project_hint)
            summary = _ENGINE.ctx.format_status_summary()
            if player is not None:
                try:
                    player.show_content("SESSION CONTEXT", summary)
                except Exception:
                    pass
            return summary

        if action in ("ask", "continue", "status"):
            q = question or (
                "Continue from where we stopped." if action == "continue" else "What am I currently doing?"
            )
            res = _ENGINE.answer_query(q, project_hint=project_hint)
            summary = _ENGINE.ctx.format_status_summary()
            if player is not None:
                try:
                    player.show_content("SESSION CONTEXT", summary)
                except Exception:
                    pass
            return res["answer"]

        return f"Sir, unknown context_awareness action '{action}'."
    except Exception as exc:
        return f"Sir, context_awareness encountered an error: {exc}"


TOOL = {
    "name": "context_awareness",
    "description": (
        "Understands current desktop activity, active application, linked project, "
        "and task continuity across the session. Supports 'status', 'ask', 'continue', "
        "'refresh', and 'reset'."
    ),
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "action": {"type": "STRING", "enum": ["status", "ask", "continue", "refresh", "reset"]},
            "question": {"type": "STRING", "description": "Context or continuity question"},
            "project": {"type": "STRING", "description": "Optional project name or ID"},
            "capture_screen": {"type": "BOOLEAN", "description": "Capture screen on demand during refresh"},
        },
        "required": ["action"],
    },
    "handler": context_awareness,
}
