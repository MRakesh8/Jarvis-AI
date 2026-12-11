"""
plugins/work_manager.py — Personal Work Manager, Daily Planner & Idea Partner.

Tracks personal tasks, goals, and brainstormed ideas in memory/work_manager.json
and renders daily plans / idea boards via JarvisUI.show_content().
"""
from __future__ import annotations

import json
import secrets
import sys
import threading
from datetime import datetime
from pathlib import Path
from typing import Any

from core import gemini

PLUGIN = {
    "name": "work_manager",
    "description": (
        "Personal work manager, daily planner, goal tracker, and idea partner. Use when the user "
        "wants to add/complete/list personal tasks or goals, get a daily priority plan, or "
        "brainstorm project/study/career ideas."
    ),
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "action": {
                "type": "STRING",
                "enum": ["add_task", "complete_task", "list", "daily_plan", "add_goal", "brainstorm"],
                "description": "Action to perform on personal tasks, goals, daily plan, or idea generation.",
            },
            "title": {
                "type": "STRING",
                "description": "Task or goal title, or topic for brainstorming.",
            },
            "priority": {
                "type": "STRING",
                "enum": ["high", "medium", "low"],
                "description": "Task priority (default: medium).",
            },
            "due": {
                "type": "STRING",
                "description": "Optional due date or timeframe (e.g. 'today', '2026-12-15').",
            },
            "task_id": {
                "type": "STRING",
                "description": "Task ID (or matching title) for complete_task.",
            },
        },
        "required": ["action"],
    },
}

_LOCK = threading.Lock()


def _store_path() -> Path:
    base = Path(sys.executable).parent if getattr(sys, "frozen", False) else Path(__file__).resolve().parent.parent
    p = base / "memory" / "work_manager.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    return p


def _load() -> dict[str, Any]:
    path = _store_path()
    with _LOCK:
        if not path.exists():
            return {"tasks": [], "goals": [], "ideas": []}
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
            if isinstance(data, dict):
                data.setdefault("tasks", [])
                data.setdefault("goals", [])
                data.setdefault("ideas", [])
                return data
        except Exception:
            pass
        return {"tasks": [], "goals": [], "ideas": []}


def _save(data: dict[str, Any]) -> None:
    path = _store_path()
    with _LOCK:
        path.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")


def _show(player, title: str, text: str) -> None:
    if player is not None:
        try:
            player.show_content(title, text)
        except Exception:
            pass


def _log(player, text: str) -> None:
    if player is not None:
        try:
            player.write_log(f"JARVIS [Work]: {text}")
        except Exception:
            pass


def _format_board(data: dict[str, Any]) -> str:
    pending = [t for t in data["tasks"] if not t.get("done")]
    done = [t for t in data["tasks"] if t.get("done")][-5:]
    lines = ["=== PENDING TASKS ==="]
    if not pending:
        lines.append("(none)")
    else:
        order = {"high": 0, "medium": 1, "low": 2}
        for t in sorted(pending, key=lambda x: order.get(x.get("priority", "medium"), 1)):
            due = f" · due {t['due']}" if t.get("due") else ""
            lines.append(f"[{t['id']}] ({t.get('priority', 'medium').upper()}) {t['title']}{due}")

    lines.append("\n=== ACTIVE GOALS ===")
    if not data["goals"]:
        lines.append("(none)")
    else:
        for g in data["goals"][-8:]:
            lines.append(f"- {g['title']}")

    if done:
        lines.append("\n=== RECENTLY COMPLETED ===")
        for t in done:
            lines.append(f"✓ {t['title']}")
    return "\n".join(lines)


def _run_daily_plan(data: dict[str, Any], player) -> None:
    board = _format_board(data)
    prompt = (
        "You are a sharp personal work manager. Build a focused, realistic daily action plan "
        "from these tasks and goals. Put the top 3 priorities first with concrete next actions.\n\n"
        f"{board}"
    )
    plan = gemini.text(prompt, tier=gemini.FAST, timeout_ms=30_000) or board
    _show(player, "TODAY'S WORK PLAN", plan)
    _log(player, "Daily work plan updated on screen.")


def _run_brainstorm(topic: str, data: dict[str, Any], player) -> None:
    goals_txt = ", ".join(g["title"] for g in data["goals"][-5:]) or "general productivity & growth"
    prompt = (
        f"Brainstorm 5 high-impact, practical ideas around: '{topic or goals_txt}'.\n"
        f"User's current goals: {goals_txt}.\n"
        "For each idea give: 1) Name, 2) Why it matters, 3) First 30-minute step to start today."
    )
    ideas = gemini.text(prompt, tier=gemini.SMART, timeout_ms=45_000)
    if not ideas:
        ideas = (
            f"Ideas for {topic or 'your goals'}:\n"
            "1. Pick one small end-to-end project you can ship in 48 hours.\n"
            "2. Automate one repetitive daily task on your laptop.\n"
            "3. Schedule a 25-minute daily study block with a quiz check."
        )
    data["ideas"].append({
        "topic": topic or goals_txt,
        "created": datetime.now().strftime("%Y-%m-%d %H:%M"),
        "text": ideas[:1500],
    })
    data["ideas"] = data["ideas"][-20:]
    _save(data)
    _show(player, f"IDEAS: {(topic or 'BRAINSTORM').upper()}", ideas)
    _log(player, "Brainstormed ideas displayed on screen.")


def run(parameters: dict, player=None, session_memory=None) -> str:
    try:
        p = dict(parameters or {})
        action = str(p.get("action") or "list").strip().lower()
        title = str(p.get("title") or "").strip()
        priority = str(p.get("priority") or "medium").strip().lower()
        if priority not in ("high", "medium", "low"):
            priority = "medium"
        due = str(p.get("due") or "").strip()
        data = _load()

        if action == "add_task":
            if not title:
                return "Tell me the task title to add."
            tid = "w" + secrets.token_hex(2)
            data["tasks"].append({
                "id": tid,
                "title": title,
                "priority": priority,
                "due": due,
                "done": False,
                "created": datetime.now().strftime("%Y-%m-%d %H:%M"),
            })
            _save(data)
            _show(player, "WORK BOARD", _format_board(data))
            return f"Added {priority}-priority task '{title}' with ID {tid}."

        if action == "complete_task":
            ref = str(p.get("task_id") or title).strip().lower()
            if not ref:
                return "Specify the task ID or title to mark complete."
            matched = None
            for t in data["tasks"]:
                if not t.get("done") and (t["id"].lower() == ref or ref in t["title"].lower()):
                    t["done"] = True
                    t["completed"] = datetime.now().strftime("%Y-%m-%d %H:%M")
                    matched = t
                    break
            if not matched:
                return f"Could not find an open task matching '{ref}'."
            _save(data)
            _show(player, "WORK BOARD", _format_board(data))
            return f"Marked '{matched['title']}' as completed."

        if action == "add_goal":
            if not title:
                return "Tell me the goal you want to add."
            data["goals"].append({
                "title": title,
                "created": datetime.now().strftime("%Y-%m-%d"),
            })
            _save(data)
            _show(player, "WORK BOARD", _format_board(data))
            return f"Saved goal: {title}."

        if action == "list":
            board = _format_board(data)
            _show(player, "WORK BOARD", board)
            pending_count = sum(1 for t in data["tasks"] if not t.get("done"))
            return f"You have {pending_count} pending task(s) and {len(data['goals'])} active goal(s). Displayed on screen."

        if action == "daily_plan":
            threading.Thread(target=_run_daily_plan, args=(data, player), daemon=True).start()
            return "Putting together your prioritized daily work plan now."

        if action == "brainstorm":
            threading.Thread(target=_run_brainstorm, args=(title, data, player), daemon=True).start()
            return "Generating practical ideas tailored to your goals; they will appear on screen shortly."

        return f"Unknown work_manager action '{action}'."
    except Exception as exc:
        return f"Work manager hit an error: {exc}"
