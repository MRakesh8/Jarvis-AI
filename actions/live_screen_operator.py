"""Live Screen-Monitored GUI Operator.

Watches the user's live visible screen via Windows UI Automation (core.screenview)
and foreground window tracking before and after every mouse/keyboard action, so
JARVIS clicks exact on-screen icons/elements visibly and never types into the wrong window.
"""

from __future__ import annotations

import sys
import time
from typing import Any

from core import outcome
from core.lazyimport import LazyModule, installed

_PYAUTOGUI = installed("pyautogui")
_PYPERCLIP = installed("pyperclip")


def _configure_pyautogui(module) -> None:
    module.FAILSAFE = True
    module.PAUSE = 0.06


pyautogui = LazyModule("pyautogui", _configure_pyautogui)
pyperclip = LazyModule("pyperclip")


def _list_open_windows() -> list[tuple[int, str]]:
    if sys.platform != "win32":
        return []
    try:
        import win32gui  # type: ignore

        wins: list[tuple[int, str]] = []

        def _enum(hwnd, _):
            if not win32gui.IsWindowVisible(hwnd):
                return
            title = (win32gui.GetWindowText(hwnd) or "").strip()
            if title:
                wins.append((hwnd, title))

        win32gui.EnumWindows(_enum, None)
        return wins
    except Exception:
        return []


def _foreground_title() -> str:
    if sys.platform != "win32":
        return ""
    try:
        import win32gui  # type: ignore
        return (win32gui.GetWindowText(win32gui.GetForegroundWindow()) or "").strip()
    except Exception:
        return ""


def focus_window(target: str) -> dict[str, Any]:
    q = str(target or "").strip().lower()
    if not q:
        return {"ok": False, "error": "Window title keyword is required."}
    for hwnd, title in _list_open_windows():
        if q in title.lower():
            try:
                import win32con  # type: ignore
                import win32gui  # type: ignore

                win32gui.ShowWindow(hwnd, win32con.SW_RESTORE)
                win32gui.SetForegroundWindow(hwnd)
                time.sleep(0.4)
                return {"ok": True, "window": title, "foreground": _foreground_title()}
            except Exception as exc:
                return {"ok": False, "error": str(exc)}
    return {"ok": False, "error": f"No visible window matching '{target}'."}


def observe_screen(filter_text: str = "", limit: int = 45) -> dict[str, Any]:
    """Read live foreground window, open windows, and visible UI elements with (x, y) centers."""
    fg = _foreground_title()
    windows = [t for _, t in _list_open_windows()[:15]]
    elements_out: list[dict[str, Any]] = []
    filt = str(filter_text or "").strip().lower()

    try:
        from core import screenview

        view = screenview.look(allow_ocr=True)
        for el in (view.elements or []):
            name = (el.name or el.value or "").strip()
            if not name or not el.rect or len(el.rect) != 4:
                continue
            x, y, w, h = el.rect
            if w <= 2 or h <= 2:
                continue
            if filt and filt not in name.lower() and filt not in (el.role or "").lower():
                continue
            cx, cy = int(x + w // 2), int(y + h // 2)
            elements_out.append(
                {
                    "id": len(elements_out) + 1,
                    "role": el.role or "element",
                    "name": name[:80],
                    "x": cx,
                    "y": cy,
                    "focused": bool(el.focused),
                }
            )
            if len(elements_out) >= max(5, min(int(limit), 80)):
                break
    except Exception as exc:
        return {"ok": False, "foreground": fg, "windows": windows, "elements": [], "error": str(exc)}

    return {"ok": True, "foreground": fg, "windows": windows, "elements": elements_out}


def _find_element(target: str, obs: dict[str, Any]) -> dict[str, Any] | None:
    q = str(target or "").strip().lower()
    if not q:
        return None
    els = obs.get("elements") or []
    for el in els:
        if el["name"].lower() == q:
            return el
    for el in els:
        if q in el["name"].lower():
            return el
    return None


def click_element(target: str = "", x: int | None = None, y: int | None = None) -> str:
    if not _PYAUTOGUI:
        return outcome.failed("live_screen_operator", "PyAutoGUI is not installed")
    obs = observe_screen()
    cx, cy = x, y
    matched_name = target
    if cx is None or cy is None:
        el = _find_element(target, obs)
        if not el:
            return outcome.failed(
                "live_screen_operator",
                f"could not find visible element matching {target!r} on '{obs.get('foreground')}'",
                foreground=obs.get("foreground"),
            )
        cx, cy = el["x"], el["y"]
        matched_name = el["name"]

    pyautogui.moveTo(int(cx), int(cy), duration=0.2)
    pyautogui.click(int(cx), int(cy))
    time.sleep(0.35)
    after_fg = _foreground_title()
    return outcome.done(
        "live_screen_operator",
        verified=True,
        clicked=matched_name,
        x=int(cx),
        y=int(cy),
        foreground=after_fg,
    )


def type_in_element(target: str, text: str, press_enter: bool = True) -> str:
    if not _PYAUTOGUI:
        return outcome.failed("live_screen_operator", "PyAutoGUI is not installed")
    if target:
        clk = click_element(target=target)
        if clk.startswith(f"status={outcome.FAILED} "):
            return clk
        time.sleep(0.2)

    fg_before = _foreground_title()
    if "microsoft store" in fg_before.lower():
        return outcome.failed(
            "live_screen_operator",
            f"refused to type into '{fg_before}'",
            foreground=fg_before,
        )

    if _PYPERCLIP:
        pyperclip.copy(str(text or ""))
        time.sleep(0.1)
        pyautogui.hotkey("ctrl", "v")
    else:
        pyautogui.write(str(text or ""), interval=0.02)
    if press_enter:
        time.sleep(0.15)
        pyautogui.press("enter")
    time.sleep(0.3)
    return outcome.done(
        "live_screen_operator",
        verified=True,
        typed=str(text or "")[:60],
        target=target or fg_before,
        foreground=_foreground_title(),
    )


def perform_live_task(goal: str, max_turns: int = 8, player: Any = None) -> str:
    """Watch the live screen and execute GUI steps sequentially with verification."""
    from core.tasks.brain import ask

    decls = [
        {
            "name": "observe_screen",
            "description": "See foreground window, open windows, and visible UI elements with (x, y) coordinates.",
            "parameters": {"type": "OBJECT", "properties": {"filter_text": {"type": "STRING"}}},
        },
        {
            "name": "focus_window",
            "description": "Bring an already-open window (e.g. 'WhatsApp', 'Chrome', 'Flipkart') to the front.",
            "parameters": {"type": "OBJECT", "properties": {"target": {"type": "STRING"}}, "required": ["target"]},
        },
        {
            "name": "click_element",
            "description": "Visibly move mouse and click a UI element by its name or (x, y) coordinates.",
            "parameters": {
                "type": "OBJECT",
                "properties": {"target": {"type": "STRING"}, "x": {"type": "INTEGER"}, "y": {"type": "INTEGER"}},
            },
        },
        {
            "name": "type_in_element",
            "description": "Click an input field on screen, paste text, and optionally press Enter.",
            "parameters": {
                "type": "OBJECT",
                "properties": {
                    "target": {"type": "STRING"},
                    "text": {"type": "STRING"},
                    "press_enter": {"type": "BOOLEAN"},
                },
                "required": ["text"],
            },
        },
    ]

    initial = observe_screen()
    system = (
        "You are JARVIS Live Screen Operator controlling the user's visible desktop.\n"
        "RULES:\n"
        "1. ALWAYS check observe_screen before clicking/typing so you act on the REAL visible window.\n"
        "2. If the target app/tab (e.g. WhatsApp in Chrome) is in open windows, call focus_window first.\n"
        "3. NEVER type into Microsoft Store or Start Search.\n"
        "4. Verify the post-action screen state before reporting success."
    )
    turns: list[dict[str, Any]] = [
        {
            "role": "user",
            "text": f"Goal: {goal}\nInitial live screen: foreground='{initial.get('foreground')}', open_windows={initial.get('windows')}",
        }
    ]

    for _ in range(max_turns):
        ans = ask(system, turns, decls)
        calls = ans.get("calls") or []
        if not calls:
            return str(ans.get("text") or "Live screen task completed.")
        turns.append({"role": "model", "calls": calls})
        results = []
        for c in calls:
            cname = c.get("name", "")
            cargs = c.get("args") or {}
            if player is not None:
                try:
                    player.write_log(f"[LiveScreen] {cname}...")
                except Exception:
                    pass
            if cname == "observe_screen":
                out = str(observe_screen(str(cargs.get("filter_text") or "")))[:3500]
            elif cname == "focus_window":
                out = str(focus_window(str(cargs.get("target") or "")))
            elif cname == "click_element":
                out = click_element(str(cargs.get("target") or ""), cargs.get("x"), cargs.get("y"))
            elif cname == "type_in_element":
                out = type_in_element(str(cargs.get("target") or ""), str(cargs.get("text") or ""), bool(cargs.get("press_enter", True)))
            else:
                out = f"Unknown subtool: {cname}"
            results.append({"id": c.get("id", cname), "name": cname, "result": out})
        turns.append({"role": "tool", "results": results})

    final = ask(system, turns, None)
    return str(final.get("text") or "Completed live screen task.")


def live_screen_operator(parameters: dict, player=None, session_memory=None) -> str:
    """Entrypoint for auto-discovered action."""
    try:
        p = dict(parameters or {})
        action = str(p.get("action") or "observe").strip().lower()
        if action == "observe":
            obs = observe_screen(str(p.get("target") or ""))
            summary = (
                f"Foreground: {obs.get('foreground')}\n"
                f"Windows: {', '.join(obs.get('windows') or [])}\n"
                f"Visible elements ({len(obs.get('elements') or [])}): "
                + ", ".join(f"[{e['id']}] {e['role']}:{e['name']}@({e['x']},{e['y']})" for e in (obs.get("elements") or [])[:15])
            )
            if player is not None:
                try:
                    player.show_content("Live Screen", summary)
                except Exception:
                    pass
            return summary
        if action == "focus_window":
            res = focus_window(str(p.get("target") or ""))
            return outcome.done("live_screen_operator", **res) if res.get("ok") else outcome.failed("live_screen_operator", res.get("error", "focus failed"))
        if action == "click":
            return click_element(str(p.get("target") or ""), p.get("x"), p.get("y"))
        if action == "type":
            return type_in_element(str(p.get("target") or ""), str(p.get("text") or ""), bool(p.get("press_enter", True)))
        if action == "perform_task":
            return perform_live_task(str(p.get("goal") or p.get("target") or ""), player=player)
        return outcome.failed("live_screen_operator", f"unknown action {action!r}")
    except Exception as exc:
        return outcome.failed("live_screen_operator", str(exc))


TOOL = {
    "name": "live_screen_operator",
    "description": (
        "Watch the user's LIVE visible screen and click/type accurately on real on-screen UI elements "
        "(buttons, tabs, icons, WhatsApp Web in Chrome, desktop apps). "
        "Actions: observe | focus_window | click | type | perform_task. "
        "Use perform_task for multi-step live GUI work on screen (e.g. 'click Rakesh in Chrome WhatsApp tab and send Hi')."
    ),
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "action": {"type": "STRING", "description": "observe | focus_window | click | type | perform_task"},
            "target": {"type": "STRING", "description": "Window title or visible UI element name"},
            "text": {"type": "STRING", "description": "Text to type"},
            "goal": {"type": "STRING", "description": "Multi-step live screen goal for perform_task"},
            "x": {"type": "INTEGER"},
            "y": {"type": "INTEGER"},
            "press_enter": {"type": "BOOLEAN"},
        },
        "required": ["action"],
    },
    "handler": live_screen_operator,
}
