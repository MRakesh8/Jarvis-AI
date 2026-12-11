"""
core/pm/lessons.py — Evidence-based lessons learned system.

Records verified mistakes, root causes, corrections, and reusable lessons.
Every lesson must have:
  - A concrete failure
  - A verified root cause
  - A correction that was tested
  - A reusable lesson (what to do differently next time)

Confidence levels: LOW / MEDIUM / HIGH
"""
from __future__ import annotations

from datetime import datetime
from typing import List, Optional

from core.pm.store import PMStore


CONFIDENCE_LEVELS = ("LOW", "MEDIUM", "HIGH")


class LessonsDB:
    """Manages lessons learned from project failures and mistakes."""

    def __init__(self, store: PMStore):
        self.store = store

    def record(
        self,
        failure:          str,
        root_cause:       str,
        corrective_action: str,
        verification:     str,
        reusable_lesson:  str,
        confidence:       str = "MEDIUM",
        project_phase:    str = "",
    ) -> dict:
        """Record a new lesson. Only call this after the correction is verified."""
        confidence = confidence.upper()
        if confidence not in CONFIDENCE_LEVELS:
            confidence = "MEDIUM"
        return self.store.add_lesson({
            "failure":           failure,
            "root_cause":        root_cause,
            "corrective_action": corrective_action,
            "verification":      verification,
            "reusable_lesson":   reusable_lesson,
            "confidence":        confidence,
            "project_phase":     project_phase,
            "applied_to_future": False,
        })

    def mark_applied(self, lesson_id: str) -> None:
        """Mark a lesson as having been applied to future work."""
        lessons = self.store.load_lessons()
        for l in lessons:
            if l.get("id") == lesson_id:
                l["applied_to_future"] = True
                l["applied_at"] = datetime.now().isoformat(timespec="seconds")
                self.store.save_lessons(lessons)
                return

    def high_confidence_lessons(self) -> List[dict]:
        return [l for l in self.store.load_lessons() if l.get("confidence") == "HIGH"]

    def format_lessons(self) -> str:
        lessons = self.store.load_lessons()
        if not lessons:
            return "No lessons recorded yet."
        lines = []
        for l in lessons:
            lines.append(
                f"### {l.get('id','?')} [{l.get('confidence','?')}] — {l.get('failure','?')[:60]}\n"
                f"**Root Cause:** {l.get('root_cause','')}\n"
                f"**Lesson:** {l.get('reusable_lesson','')}\n"
            )
        return "\n".join(lines)

    def lessons_for_prompt_injection(self) -> str:
        """Return a compact lesson summary suitable for injecting into prompts."""
        high = self.high_confidence_lessons()
        if not high:
            return ""
        lines = ["## LESSONS FROM PREVIOUS EXPERIENCE"]
        for l in high[:5]:  # top 5 high-confidence
            lines.append(f"- {l.get('reusable_lesson','')}")
        return "\n".join(lines)
