"""
actions/screen_intelligence.py — Auto-discovered action for Screen Intelligence Engine.

Allows JARVIS to answer natural-language questions about the screen, cursor
target, UI states, errors, and visible projects using evidence-based analysis.
"""
from __future__ import annotations

from typing import Optional

from core.screen_intelligence import PerceptionSnapshot, ScreenIntelligenceEngine


def _build_live_snapshot(question: str = "") -> PerceptionSnapshot:
    """Gather a PerceptionSnapshot from Phase 7A DesktopPerceptionEngine + screenview accessibility."""
    elements = []
    try:
        from core import screenview

        view = screenview.look(allow_ocr=False)
        elements = [
            {
                "role": el.role,
                "name": el.name,
                "value": el.value,
                "rect": el.rect,
                "enabled": el.enabled,
                "focused": el.focused,
            }
            for el in (view.elements or [])[:120]
        ]
    except Exception:
        pass

    try:
        from core.perception import DesktopPerceptionEngine

        route = ScreenIntelligenceEngine.classify_question(question)
        need_capture = not route.get("app_only", False)
        obs = DesktopPerceptionEngine().observe(
            capture_screen=need_capture,
            include_rois=need_capture,
        )
        return PerceptionSnapshot.from_observation(obs, accessibility_elements=elements)
    except Exception as exc:
        return PerceptionSnapshot(
            extra={"perception_errors": [f"DesktopPerceptionEngine unavailable: {exc}"]},
            accessibility_elements=elements,
        )


def screen_intelligence(parameters: dict, player=None, session_memory=None) -> str:
    """Analyze the screen and answer a contextual question without raising."""
    try:
        if not isinstance(parameters, dict):
            parameters = {}
        question = str(parameters.get("question") or "What is on my screen?").strip()
        raw_snap = parameters.get("perception")
        if isinstance(raw_snap, dict):
            snapshot = PerceptionSnapshot.from_dict(raw_snap)
        else:
            snapshot = _build_live_snapshot(question)

        engine = ScreenIntelligenceEngine()
        result = engine.analyze(snapshot, question=question)

        if player is not None:
            try:
                player.show_content("Screen Intelligence", result.answer)
                player.write_log(f"JARVIS: {result.answer}")
            except Exception:
                pass
        return result.answer
    except Exception as exc:
        return f"Sir, screen intelligence encountered an error: {exc}"


TOOL = {
    "name": "screen_intelligence",
    "description": (
        "Understand what is on the screen, what the mouse cursor is pointing at, UI element states "
        "(visible, selected, opened, active, expanded, running, failed), visible errors, and "
        "which project is open with filesystem verification. Use for questions like "
        "'What is on my screen?', 'What is my mouse pointing at?', 'What error do you see?', or 'What is this project?'."
    ),
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "question": {
                "type": "STRING",
                "description": "The user's natural-language question about the screen.",
            },
        },
        "required": ["question"],
    },
    "handler": screen_intelligence,
}
