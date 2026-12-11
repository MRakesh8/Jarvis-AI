"""
plugins/tutor.py — Personal Teacher, Student Guide & Interactive Quiz plugin.

Uses thread-safe JarvisUI methods (`show_content`, `show_quiz`, `show_review`,
`write_log`) and routes all LLM calls through `core.gemini` with fallbacks.
"""
from __future__ import annotations

import json
import sys
import threading
from datetime import datetime
from pathlib import Path
from typing import Any

from core import gemini

PLUGIN = {
    "name": "tutor",
    "description": (
        "Personal teacher and student mentor. Use when the user wants to learn a topic, "
        "asks for step-by-step guidance or a study roadmap, wants an interactive quiz on screen, "
        "wants their work/code/answer reviewed, or checks their learning progress."
    ),
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "action": {
                "type": "STRING",
                "enum": ["teach", "quiz", "roadmap", "review", "progress", "watch_and_coach"],
                "description": (
                    "teach = explain a concept step-by-step; quiz = show an interactive quiz on screen; "
                    "roadmap = build a structured learning plan; review = review user work/answer; "
                    "progress = show saved learning topics and next steps; "
                    "watch_and_coach = look at the user's current screen and give step-by-step mentor hints."
                ),
            },
            "topic": {
                "type": "STRING",
                "description": "Subject or concept to teach, quiz, or build a roadmap for.",
            },
            "level": {
                "type": "STRING",
                "enum": ["beginner", "intermediate", "advanced"],
                "description": "Learner level (default: beginner).",
            },
            "work_text": {
                "type": "STRING",
                "description": "For review: the student's code, answer, or draft to evaluate.",
            },
            "num_questions": {
                "type": "INTEGER",
                "description": "For quiz: number of questions (3-6, default 4).",
            },
        },
        "required": ["action"],
    },
}

_LOCK = threading.Lock()


def _data_path() -> Path:
    base = Path(sys.executable).parent if getattr(sys, "frozen", False) else Path(__file__).resolve().parent.parent
    p = base / "memory" / "learning_progress.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    return p


def _load_progress() -> dict[str, Any]:
    path = _data_path()
    with _LOCK:
        if not path.exists():
            return {"topics": {}, "updated": ""}
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, dict) and isinstance(data.get("topics"), dict):
                return data
        except Exception:
            pass
        return {"topics": {}, "updated": ""}


def _save_progress(data: dict[str, Any]) -> None:
    path = _data_path()
    with _LOCK:
        data["updated"] = datetime.now().isoformat(timespec="seconds")
        path.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")


def _record_topic(topic: str, level: str, kind: str, summary: str = "") -> None:
    if not topic:
        return
    data = _load_progress()
    key = topic.strip().lower()
    entry = data["topics"].get(key, {
        "topic": topic.strip(),
        "level": level,
        "sessions": 0,
        "last_mode": kind,
        "notes": "",
    })
    entry["level"] = level
    entry["sessions"] = int(entry.get("sessions", 0)) + 1
    entry["last_mode"] = kind
    entry["last_studied"] = datetime.now().strftime("%Y-%m-%d %H:%M")
    if summary:
        entry["notes"] = summary[:400]
    data["topics"][key] = entry
    _save_progress(data)


def _log(player, text: str) -> None:
    if player is not None:
        try:
            player.write_log(f"JARVIS [Tutor]: {text}")
        except Exception:
            pass


def _show(player, title: str, body: str) -> None:
    if player is not None:
        try:
            player.show_content(title, body)
        except Exception:
            pass


def _run_teach(topic: str, level: str, player) -> None:
    prompt = (
        f"You are a patient, world-class personal teacher guiding a {level} student.\n"
        f"Topic: {topic}\n\n"
        "Structure the lesson clearly with:\n"
        "1. Core Intuition (simple real-world analogy)\n"
        "2. Key Concepts (bullet points, crisp)\n"
        "3. Concrete Example (code or worked example)\n"
        "4. Common Mistake to Avoid\n"
        "5. Practice Exercise (one small task for the student)\n"
    )
    lesson = gemini.text(prompt, tier=gemini.SMART, timeout_ms=45_000)
    if not lesson:
        lesson = (
            f"Lesson: {topic} ({level})\n\n"
            "1. Core Idea: Break the topic into small building blocks and master one before moving on.\n"
            "2. Next Step: Try explaining the main concept in your own words, then ask me for a quiz."
        )
    _record_topic(topic, level, "teach", lesson[:250])
    _show(player, f"TUTOR: {topic.upper()} ({level})", lesson)
    _log(player, f"Lesson ready for '{topic}'.")


def _run_roadmap(topic: str, level: str, player) -> None:
    prompt = (
        f"Create a practical, step-by-step learning roadmap for '{topic}' starting at {level} level.\n"
        "Include 4-6 progressive milestones, what to build/practice at each milestone, and how to verify mastery."
    )
    plan = gemini.text(prompt, tier=gemini.SMART, timeout_ms=45_000)
    if not plan:
        plan = (
            f"Learning Roadmap: {topic} ({level})\n"
            "Phase 1: Fundamentals & terminology\n"
            "Phase 2: Guided examples\n"
            "Phase 3: Mini project\n"
            "Phase 4: Review & quiz"
        )
    _record_topic(topic, level, "roadmap", plan[:250])
    _show(player, f"STUDY ROADMAP: {topic.upper()}", plan)
    _log(player, f"Study roadmap ready for '{topic}'.")


def _run_quiz(topic: str, level: str, num_q: int, player) -> None:
    prompt = (
        f"Generate {num_q} {level}-level quiz questions about '{topic}'.\n"
        "Return JSON ONLY as a list of objects, each with:\n"
        '{"question": str, "options": [4 short strings or [] for typed answer], '
        '"answer": str (exact matching option or short expected answer), "note": str (1-sentence explanation)}.'
    )
    raw = gemini.as_json(prompt, tier=gemini.SMART, timeout_ms=45_000)
    questions = []
    if isinstance(raw, list):
        for item in raw[:num_q]:
            if isinstance(item, dict) and item.get("question") and item.get("answer"):
                opts = item.get("options") if isinstance(item.get("options"), list) else []
                questions.append({
                    "question": str(item["question"]),
                    "options": [str(o) for o in opts],
                    "answer": str(item["answer"]),
                    "note": str(item.get("note") or ""),
                })
    if not questions:
        questions = [{
            "question": f"In your own words, what is the main purpose of {topic}?",
            "options": [],
            "answer": topic,
            "note": "Explaining a concept simply is the fastest way to verify understanding.",
        }]
    _record_topic(topic, level, "quiz", f"{len(questions)} questions")
    if player is not None:
        try:
            player.show_quiz(f"{topic} ({level})", questions)
        except Exception:
            _show(player, f"QUIZ: {topic}", json.dumps(questions, indent=2))
    _log(player, f"Quiz ready for '{topic}' ({len(questions)} questions).")


def _run_review(topic: str, work_text: str, player) -> None:
    prompt = (
        f"Review this student's work on '{topic or 'general'}' like a supportive, sharp mentor.\n"
        f"Work:\n{work_text[:6000]}\n\n"
        "Return JSON ONLY with keys:\n"
        '{"summary": str (2 sentences), "findings": [list of 2-5 concise strings: strengths, bugs, improvements]}'
    )
    data = gemini.as_json(prompt, tier=gemini.SMART, timeout_ms=45_000)
    if isinstance(data, dict) and data.get("summary"):
        summary = str(data["summary"])
        findings = [str(f) for f in (data.get("findings") or [])]
    else:
        summary = "Reviewed your submission. Focus on clarity, edge cases, and step-by-step verification."
        findings = ["Check edge cases and input validation.", "Test with a small example before scaling up."]
    if player is not None:
        try:
            player.show_review(f"MENTOR REVIEW: {topic or 'Work'}", summary, findings)
        except Exception:
            _show(player, f"MENTOR REVIEW: {topic or 'Work'}", summary + "\n\n" + "\n".join(f"- {f}" for f in findings))
    _log(player, "Work review displayed on screen.")


def _run_watch_and_coach(topic: str, player) -> None:
    try:
        from actions.screen_intelligence import screen_intelligence
        q = f"What is the user working on, and are there any errors or code/UI details related to {topic or 'their task'}?"
        screen_ctx = screen_intelligence({"question": q}, player=None)
    except Exception as exc:
        screen_ctx = f"(screen unavailable: {exc})"

    prompt = (
        "You are a patient personal mentor watching the student's laptop screen.\n"
        f"Student question/topic: {topic or 'Help me with what is on my screen'}\n"
        f"Screen observation:\n{screen_ctx[:4000]}\n\n"
        "Give step-by-step coaching:\n"
        "1. What I see you're working on\n"
        "2. The exact next hint or concept to check (without dumping the entire solution unless asked)\n"
        "3. One quick verification step to test your understanding."
    )
    coaching = gemini.text(prompt, tier=gemini.SMART, timeout_ms=45_000) or screen_ctx
    _show(player, "LIVE SCREEN COACH", coaching)
    _log(player, "Screen coaching guidance displayed.")


def run(parameters: dict, player=None, session_memory=None) -> str:
    """Run tutor actions safely without blocking the voice loop."""
    try:
        p = dict(parameters or {})
        action = str(p.get("action") or "teach").strip().lower()
        topic = str(p.get("topic") or "").strip()
        level = str(p.get("level") or "beginner").strip().lower()
        if level not in ("beginner", "intermediate", "advanced"):
            level = "beginner"

        if action == "progress":
            data = _load_progress()
            topics = data.get("topics", {})
            if not topics:
                return "You have not started any tracked lessons yet. Ask me to teach any topic or build a study roadmap."
            lines = [
                f"- {v['topic']} [{v.get('level', 'beginner')}] · {v.get('sessions', 1)} session(s) · last: {v.get('last_mode', 'teach')}"
                for v in topics.values()
            ]
            body = "Tracked Learning Topics:\n" + "\n".join(lines)
            _show(player, "LEARNING PROGRESS", body)
            return f"You are tracking {len(topics)} learning topic(s). I put the full progress list on your screen."

        if action == "review":
            work_text = str(p.get("work_text") or "").strip()
            if not work_text:
                return "Please share or paste the work, code, or answer you want me to review."
            threading.Thread(target=_run_review, args=(topic, work_text, player), daemon=True).start()
            return "Reviewing your work now; I will put my feedback on your screen in a moment."

        if action == "watch_and_coach":
            threading.Thread(target=_run_watch_and_coach, args=(topic, player), daemon=True).start()
            return "Looking at your screen now to coach you step by step."

        if not topic:
            return "Tell me which topic you want to learn, quiz on, or plan."

        if action == "teach":
            threading.Thread(target=_run_teach, args=(topic, level, player), daemon=True).start()
            return f"Preparing a {level} lesson on {topic}; it will appear on your screen shortly."

        if action == "roadmap":
            threading.Thread(target=_run_roadmap, args=(topic, level, player), daemon=True).start()
            return f"Building a step-by-step study roadmap for {topic}."

        if action == "quiz":
            num_q = max(1, min(6, int(p.get("num_questions") or 4)))
            threading.Thread(target=_run_quiz, args=(topic, level, num_q, player), daemon=True).start()
            return f"Generating an interactive {num_q}-question quiz on {topic} for your screen."

        return f"Unknown tutor action '{action}'. Use teach, quiz, roadmap, review, or progress."
    except Exception as exc:
        return f"Tutor plugin hit an error: {exc}"
