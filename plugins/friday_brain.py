"""
plugins/friday_brain.py — JARVIS Cognitive Intelligence Plugin (Friday Mark 2).

Exposes self-critique lessons, natural-language event/conflict detection,
and 45-day temporal memory decay to JARVIS voice and mobile chat.
"""
from __future__ import annotations

from core.friday_intelligence import (
    apply_memory_decay,
    extract_and_save_events,
    get_relevant_lessons,
    get_upcoming_itinerary,
    record_lesson,
    upsert_semantic_fact,
)

PLUGIN = {
    "name": "friday_brain",
    "description": (
        "Manage JARVIS schedule/itinerary with automatic conflict detection, "
        "self-learned behavioral lessons, and semantic memory facts."
    ),
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "action": {
                "type": "STRING",
                "description": "itinerary | add_event | lessons | learn | remember | decay",
            },
            "text": {
                "type": "STRING",
                "description": "Event description, lesson fix, or fact to remember",
            },
            "trigger": {
                "type": "STRING",
                "description": "Optional trigger condition when recording a lesson",
            },
        },
        "required": ["action"],
    },
}


def run(parameters: dict, player=None, session_memory=None) -> str:
    try:
        act = str(parameters.get("action") or "itinerary").strip().lower()
        text = str(parameters.get("text") or "").strip()
        trig = str(parameters.get("trigger") or "user_feedback").strip()

        if act == "itinerary":
            evs = get_upcoming_itinerary(hours=72)
            if not evs:
                return "No upcoming events in the next 72 hours."
            return "Upcoming schedule: " + "; ".join(f"{e['start']} {e['title']}" for e in evs[:5])

        if act == "add_event":
            if not text:
                return "Please provide the event description and time."
            res = extract_and_save_events(text)
            if not res:
                return "Could not find a date/time in that event. Try 'meeting tomorrow at 3pm'."
            conflicts = res.get("conflicts") or []
            if conflicts:
                c_txt = "; ".join(f"{c['title']} ({c['start']})" for c in conflicts)
                return f"Scheduled for {res['start']}, WARNING — conflicts with: {c_txt}"
            return f"Scheduled {res['title']} at {res['start']} with no conflicts."

        if act == "lessons":
            ls = get_relevant_lessons(limit=5)
            if not ls:
                return "No self-learned lessons recorded yet."
            return "Learned lessons: " + "; ".join(f"{l['trigger']} -> {l['fix']}" for l in ls)

        if act == "learn":
            if not text:
                return "Please provide the lesson text."
            record_lesson(trigger=trig, fix=text, source="explicit")
            return f"Saved behavioral lesson for '{trig}'."

        if act == "remember":
            if not text:
                return "Please provide the fact to remember."
            upsert_semantic_fact(text, stated=True)
            return "Stored fact permanently in semantic memory."

        if act == "decay":
            res = apply_memory_decay()
            return f"Memory decay sweep complete: {res['decayed']} decayed, {res['active_facts']} active."

        return f"Unknown friday_brain action '{act}'."
    except Exception as exc:
        return f"Friday brain error: {exc}"
