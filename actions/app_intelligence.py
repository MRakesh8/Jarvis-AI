"""
actions/app_intelligence.py — Unfamiliar Application Intelligence (Part 9).

When JARVIS encounters an application it doesn't know how to operate, it must:
  1. Identify the app name + version from window title / accessibility.
  2. Inspect the visible UI via screenview.
  3. If still uncertain, search online for official docs / workflow guide.
  4. Summarise a step-by-step plan.
  5. Return the plan — NOT auto-execute it; the model decides to proceed.

Follows all AGENTS.md rules:
- No Qt widgets created here.
- run() returns a short string.
- Slow work is done synchronously (this is a research function, seconds OK).
- Uses core.gemini for model calls.
- player.show_content() used if player is available.
"""
from __future__ import annotations

import platform
import re

from core import gemini


def run(parameters: dict, player=None, session_memory=None) -> str:  # noqa: C901
    """Research an unfamiliar application and return a step-by-step operation plan."""
    task       = str(parameters.get("task", "")).strip()
    app_hint   = str(parameters.get("app_name", "")).strip()
    do_search  = bool(parameters.get("search_online", True))

    if not task:
        return "Please describe what you want to accomplish in the application."

    # ── Step 1: Identify active application ──────────────────────────────────
    app_name = app_hint or ""
    win_title = ""
    version_str = ""

    try:
        from core.context_monitor import get_monitor
        snap = get_monitor().current()
        if not app_name:
            app_name = snap.process or ""
        win_title = snap.title or ""
    except Exception:
        pass

    if not app_name and platform.system() == "Windows":
        try:
            from core.perception.win32_probe import get_active_window
            win = get_active_window()
            if win:
                win_title = str(getattr(win, "title", "") or "")
                if not app_name and win_title:
                    app_name = win_title.split("—")[0].split("-")[0].strip()
        except Exception:
            pass

    # Extract version from title if present
    _ver = re.search(r"v?(\d+[\.\d]{1,10})", win_title or "")
    if _ver:
        version_str = _ver.group(0)

    app_label = app_name or win_title or "Unknown Application"
    ver_label  = f" {version_str}" if version_str else ""

    _log(player, f"[AppIntel] Identifying: {app_label}{ver_label} | Task: {task}")

    # ── Step 2: Inspect visible UI via accessibility ──────────────────────────
    ui_elements: list[str] = []
    ui_summary = ""
    try:
        from core import screenview
        view = screenview.look(allow_ocr=True)
        ui_elements = [
            str(getattr(el, "name", "") or "").strip()
            for el in (view.elements or [])[:100]
            if str(getattr(el, "name", "") or "").strip()
        ][:40]
    except Exception:
        pass

    if ui_elements:
        ui_summary = "Visible UI elements: " + ", ".join(ui_elements[:20])
    else:
        ui_summary = "UI elements: not accessible (accessibility tree unavailable)."

    # ── Step 3: Web search for documentation if needed ───────────────────────
    doc_context = ""
    if do_search and app_label and app_label != "Unknown Application":
        try:
            from actions.web_search import run as web_search_run
            query = f"{app_label}{ver_label} how to {task} UI guide official"
            raw = web_search_run({"query": query, "num_results": 3}, player=None)
            doc_context = str(raw or "")[:1500]
        except Exception as e:
            doc_context = f"(web search unavailable: {e})"

    # ── Step 4: Ask model to produce an operation plan ───────────────────────
    prompt = f"""You are a desktop automation planner for JARVIS.

Application: {app_label}{ver_label}
Window title: {win_title or '(unknown)'}
Task requested by user: {task}

{ui_summary}

{('Documentation / web context:\n' + doc_context) if doc_context else ''}

Based on the above, produce a STEP-BY-STEP PLAN to accomplish the task.
Each step should specify:
  - Action type (click / type / press / scroll / etc.)
  - Target UI element label (use the exact visible text or accessibility name)
  - Expected result after the step

If the UI context is insufficient to plan safely, say so and ask what additional
context would be needed. Keep your plan concise — it will be read by JARVIS.
"""

    plan = gemini.text(prompt, tier=gemini.SMART) or (
        "Could not generate a plan — model returned no response. "
        "Please describe the UI structure manually."
    )

    # ── Step 5: Return / display ──────────────────────────────────────────────
    summary = (
        f"App: {app_label}{ver_label} | Task: {task}\n\n"
        + plan.strip()
    )

    if player:
        try:
            player.show_content(
                f"Operation Plan — {app_label}",
                summary,
            )
        except Exception:
            pass

    _log(player, f"[AppIntel] Plan ready for: {app_label}")
    return f"Operation plan for '{task}' in {app_label}: {plan[:300].strip()}…"


def _log(player, msg: str) -> None:
    if player:
        try:
            player.write_log(msg)
        except Exception:
            pass
    else:
        print(msg)


# ── Tool declaration — handler MUST be a callable, not a string ──────────────
TOOL = {
    "name": "app_intelligence",
    "description": (
        "Identify, analyse, and plan how to operate an unfamiliar application. "
        "Call this BEFORE blindly clicking when you are not certain about the "
        "interface of the current or target application. It inspects the visible "
        "UI, looks up documentation if needed, and returns a structured operation "
        "plan. It does NOT execute the plan — it only returns it. "
        "Use it when: (a) the user asks JARVIS to operate software it has never "
        "seen, (b) an earlier desktop_interaction attempt failed with an "
        "unexpected UI state, or (c) you need to know the correct UI workflow "
        "before choosing selectors / targets."
    ),
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "task": {
                "type": "STRING",
                "description": (
                    "What the user wants to accomplish in the application. "
                    "Example: 'click New Chat', 'save a file', 'open settings'."
                ),
            },
            "app_name": {
                "type": "STRING",
                "description": (
                    "Name of the target application, if known. Leave blank to "
                    "auto-detect from the foreground window."
                ),
            },
            "search_online": {
                "type": "BOOLEAN",
                "description": (
                    "Whether to search the web for app documentation if the "
                    "visible UI is not self-explanatory. Default: true."
                ),
            },
        },
        "required": ["task"],
    },
    "handler": run,   # direct callable — required by action_loader.py
}
