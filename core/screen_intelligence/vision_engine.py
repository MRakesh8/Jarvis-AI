"""
core/screen_intelligence/vision_engine.py — Multimodal Visual Intelligence.

Uses JARVIS's core.gemini ladder (without hardcoding a single model or
touching API keys) to interpret UI layout, icons, selection highlights,
expanded/collapsed indicators, loading/running states, and errors.
"""
from __future__ import annotations

from typing import Any, Callable, Dict, Optional

from core import gemini
from core.screen_intelligence.contracts import PerceptionSnapshot


_VISION_PROMPT = """You are a precise Desktop UI Visual Analyzer.
Analyze the screenshot and return ONLY valid JSON with these keys:
{
  "application": "name of foreground app or empty string",
  "layout_regions": ["sidebar", "project_tree", "editor", "terminal", "toolbar", "dialog", "tabs"],
  "visible_project": "project/workspace name if clearly visible, else empty string",
  "project_state_clues": ["e.g. 'highlighted in sidebar', 'files open in editor', 'only listed in recent'"],
  "ui_elements": [
    {
      "label": "text or icon meaning",
      "role": "button|tab|menu|folder|file|icon|input|terminal|status|dialog",
      "rect": [x, y, w, h],
      "state": "VISIBLE|SELECTED|OPENED|ACTIVE|EXPANDED|COLLAPSED|RUNNING|LOADING|COMPLETED|FAILED"
    }
  ],
  "errors_visible": ["exact error text visible on screen"],
  "running_indicators": ["e.g. 'spinner in terminal', 'progress bar at 40%'"],
  "summary": "concise factual description of what is directly visible"
}
Rules:
- Only report what is visually present.
- Do NOT invent files, projects, or running processes.
- Return ONLY JSON.
"""


class VisionEngine:
    """Multimodal vision analyzer using core.gemini or an injected vision_fn."""

    def __init__(self, vision_fn: Optional[Callable[[bytes, str], Optional[dict]]] = None):
        self._vision_fn = vision_fn

    def analyze(self, snapshot: PerceptionSnapshot, question: str = "") -> Dict[str, Any]:
        if not snapshot.screenshot_bytes:
            return {"available": False, "error": "No screenshot bytes provided."}

        prompt = _VISION_PROMPT
        if question:
            prompt += f"\nUSER QUESTION CONTEXT: {question}\n"
        if snapshot.cursor_x is not None and snapshot.cursor_y is not None:
            prompt += f"\nCURSOR POSITION: ({snapshot.cursor_x}, {snapshot.cursor_y})\n"
        if snapshot.active_window_title:
            prompt += f"\nACTIVE WINDOW TITLE: {snapshot.active_window_title}\n"

        if self._vision_fn is not None:
            try:
                data = self._vision_fn(snapshot.screenshot_bytes, prompt)
                if isinstance(data, dict):
                    data.setdefault("available", True)
                    return data
                return {"available": False, "error": "Vision provider returned empty result."}
            except Exception as exc:
                return {"available": False, "error": f"Vision error: {exc}"}

        try:
            from google.genai import types

            part = types.Part.from_bytes(
                data=snapshot.screenshot_bytes,
                mime_type=snapshot.screenshot_mime or "image/jpeg",
            )
            data = gemini.as_json([prompt, part], tier=gemini.FAST, timeout_ms=25_000)
            if isinstance(data, dict):
                data.setdefault("available", True)
                return data
            return {"available": False, "error": "Multimodal model returned no structured JSON."}
        except Exception as exc:
            return {"available": False, "error": f"Vision call failed: {exc}"}
