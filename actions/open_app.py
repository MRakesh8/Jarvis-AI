"""
actions/open_app.py — Open an installed application, verify it opened, and never
fall back to a web search.

On Windows, discovers installed applications via Start Menu shortcuts, Desktop
shortcuts, PATH, URI schemes, Registry App Paths, Uninstall metadata,
%LOCALAPPDATA%\\Programs, and StartApps — never guessing with shell=True or
blindly typing into Start Menu search when a verified target exists.
"""
import os
import platform
import shutil
import subprocess
import threading
import time

from core import appidentity, outcome, win_apps
from core.lazyimport import LazyModule, installed

_PYAUTOGUI = installed("pyautogui")
pyautogui = LazyModule("pyautogui")

_SYSTEM = platform.system()          # "Windows" | "Darwin" | "Linux"
_LAUNCH_TIMEOUT = 6.0
_SEARCH_SETTLE = 0.8


# ─────────────────────────────────────────────────────────────────────────────
#  Non-Windows & last-resort helpers
# ─────────────────────────────────────────────────────────────────────────────
def _desktop_search(app_name: str) -> bool:
    """Last-resort Spotlight/launcher fallback for non-Windows OSes."""
    if not _PYAUTOGUI:
        return False
    try:
        if _SYSTEM == "Darwin":
            pyautogui.hotkey("command", "space")
        else:
            pyautogui.press("win")
        time.sleep(_SEARCH_SETTLE)
        pyautogui.write(app_name, interval=0.05)
        time.sleep(_SEARCH_SETTLE)
        pyautogui.press("enter")
        return True
    except Exception as exc:
        print(f"[open_app] desktop search failed: {exc}")
        return False


def _launch_macos(app_name: str) -> bool:
    for candidate in (app_name, f"{app_name}.app"):
        try:
            result = subprocess.run(
                ["open", "-a", candidate], capture_output=True, timeout=8
            )
            if result.returncode == 0:
                return True
        except Exception:
            pass

    binary = shutil.which(app_name) or shutil.which(app_name.lower())
    if binary:
        try:
            subprocess.Popen([binary])
            return True
        except Exception:
            pass

    return _desktop_search(app_name)


_LINUX_TERMINALS = [
    "x-terminal-emulator", "gnome-terminal", "konsole", "xfce4-terminal",
    "xterm", "lxterminal", "mate-terminal", "tilix", "alacritty", "kitty",
]


def _launch_linux(app_name: str) -> bool:
    if app_name in ("x-terminal-emulator", "gnome-terminal", "terminal"):
        for term in _LINUX_TERMINALS:
            path = shutil.which(term)
            if not path:
                continue
            try:
                subprocess.Popen([path])
                return True
            except Exception:
                continue

    binary = (
        shutil.which(app_name)
        or shutil.which(app_name.lower())
        or shutil.which(app_name.lower().replace(" ", "-"))
        or shutil.which(app_name.lower().replace(" ", "_"))
    )
    if binary:
        try:
            subprocess.Popen([binary])
            return True
        except Exception:
            pass

    for name in (
        app_name.lower(),
        app_name.lower().replace(" ", "-"),
        app_name.lower().replace(" ", ""),
    ):
        try:
            result = subprocess.run(
                ["gtk-launch", name], capture_output=True, timeout=5
            )
            if result.returncode == 0:
                return True
        except FileNotFoundError:
            break
        except Exception:
            pass

    try:
        result = subprocess.run(
            ["xdg-open", app_name], capture_output=True, timeout=5
        )
        if result.returncode == 0:
            return True
    except Exception:
        pass

    return _desktop_search(app_name)


_NON_WINDOWS_LAUNCHERS = {
    "Darwin": _launch_macos,
    "Linux": _launch_linux,
}


def _log(player, message: str) -> None:
    if player:
        try:
            player.write_log(message)
        except Exception:
            pass


def _say(player, instruction: str) -> None:
    if player and hasattr(player, "request_say"):
        try:
            player.request_say(instruction)
        except Exception:
            pass


# ─────────────────────────────────────────────────────────────────────────────
#  Windows launch + verification pipeline
# ─────────────────────────────────────────────────────────────────────────────
def launch_windows_application(
    spoken: str,
    *,
    timeout: float = _LAUNCH_TIMEOUT,
    discover_fn=None,
    launch_fn=None,
    verify_fn=None,
) -> win_apps.AppLaunchResult:
    """Discover, launch, and verify a Windows application."""
    normalized = win_apps.normalize_app_query(spoken) or spoken.strip()

    # 1. Check already-running applications first
    existing = appidentity.running(normalized, include_self=True)
    if existing:
        for candidate in existing[:8]:
            if appidentity.focus(candidate):
                return win_apps.AppLaunchResult(
                    status=win_apps.APPLICATION_ALREADY_RUNNING,
                    requested_name=spoken,
                    pid=candidate.pid,
                    window_titles=list(candidate.titles),
                    foreground_title=win_apps.get_foreground_window_title(),
                    verified=True,
                )

    # 2. Discover installed applications (read-only)
    res_status, candidates = win_apps.resolve_windows_app(
        normalized, discover_fn=discover_fn
    )
    if res_status == win_apps.APPLICATION_NOT_FOUND:
        return win_apps.AppLaunchResult(
            status=win_apps.APPLICATION_NOT_FOUND,
            requested_name=spoken,
            reason=f"No installed Windows application or shortcut matched '{normalized}'.",
        )
    if res_status == win_apps.APPLICATION_AMBIGUOUS:
        return win_apps.AppLaunchResult(
            status=win_apps.APPLICATION_AMBIGUOUS,
            requested_name=spoken,
            candidates=candidates,
            reason=f"Multiple applications matched '{normalized}': {', '.join(c.name for c in candidates)}.",
        )

    app = candidates[0]
    before_pids = appidentity.snapshot()

    # 3. Launch safely (no shell=True)
    launcher = launch_fn or win_apps.launch_installed_app
    started_ok, pid, err = launcher(app)
    if not started_ok:
        return win_apps.AppLaunchResult(
            status=win_apps.APPLICATION_LAUNCH_FAILED,
            requested_name=spoken,
            matched_app=app,
            reason=err or f"Failed to start '{app.name}' from {app.target}.",
        )

    # 4. Verify process + window creation
    verifier = verify_fn or win_apps.verify_app_open
    v_status, v_pid, titles, fg = verifier(
        app, before_pids, launched_pid=pid, timeout=timeout
    )
    return win_apps.AppLaunchResult(
        status=v_status,
        requested_name=spoken,
        matched_app=app,
        pid=v_pid or pid,
        window_titles=titles,
        foreground_title=fg,
        verified=(v_status == win_apps.APPLICATION_VERIFIED_OPEN),
        reason="" if v_status == win_apps.APPLICATION_VERIFIED_OPEN else (
            f"Launch requested for '{app.name}' ({app.target}), status={v_status}."
        ),
    )


def _launch_and_verify_non_windows(player, spoken: str, launcher_name: str,
                                   before: set[int]) -> None:
    try:
        launcher = _NON_WINDOWS_LAUNCHERS[_SYSTEM]
        requested = launcher(launcher_name)
        if not requested and launcher_name.lower() != spoken.lower():
            requested = launcher(spoken)

        appeared = appidentity.wait_for_launch(
            spoken, before, timeout=_LAUNCH_TIMEOUT
        )
        if appeared is not None:
            _log(player, f"JARVIS: {appeared.label} is open.")
            return

        if not requested:
            trouble = (f"{spoken} could not be started - nothing on this system "
                       f"answers to that name, so it may not be installed")
        else:
            trouble = (f"{spoken} was asked to start but no new application "
                       f"appeared within {int(_LAUNCH_TIMEOUT)} seconds, so it "
                       f"is NOT confirmed open")

        _log(player, f"JARVIS: {trouble}")
        _say(player, "Tell the user, in one short sentence in their own "
                     f"language: {trouble}")
    except Exception as exc:
        print(f"[open_app] {type(exc).__name__}: {exc}")
        _say(player, "Tell the user, in one short sentence in their own "
                     f"language: opening {spoken} failed - {exc}")


# ─────────────────────────────────────────────────────────────────────────────
#  Entry point
# ─────────────────────────────────────────────────────────────────────────────
def open_app(parameters=None, response=None, player=None,
             session_memory=None) -> str:
    spoken = ((parameters or {}).get("app_name") or "").strip()
    if not spoken:
        return outcome.failed(
            "open_app",
            "no application name was given",
            app_status=win_apps.APPLICATION_NOT_FOUND,
        )

    if _SYSTEM == "Windows":
        try:
            _log(player, f"JARVIS: Opening {spoken}…")
            res = launch_windows_application(spoken)

            if res.status == win_apps.APPLICATION_ALREADY_RUNNING:
                _log(player, f"JARVIS: {spoken} brought to the front.")
                return outcome.done(
                    "open_app",
                    app=spoken,
                    app_status=res.status,
                    pid=res.pid,
                    already_running=True,
                    focused=True,
                    verified=True,
                )

            if res.status == win_apps.APPLICATION_VERIFIED_OPEN:
                app_label = res.matched_app.name if res.matched_app else spoken
                _log(player, f"JARVIS: {app_label} is open.")
                return outcome.done(
                    "open_app",
                    app=spoken,
                    matched=app_label,
                    target=res.matched_app.target if res.matched_app else "",
                    app_status=res.status,
                    pid=res.pid,
                    verified=True,
                )

            if res.status == win_apps.APPLICATION_AMBIGUOUS:
                names = ", ".join(c.name for c in res.candidates)
                _log(player, f"JARVIS: Multiple matches for {spoken}: {names}")
                return outcome.ask(
                    "open_app",
                    f"Multiple applications match '{spoken}': {names}. Which one should I open?",
                    app=spoken,
                    app_status=res.status,
                    matches=names,
                )

            if res.status == win_apps.APPLICATION_NOT_FOUND:
                _log(player, f"JARVIS: Could not find installed app '{spoken}'.")
                return outcome.failed(
                    "open_app",
                    res.reason or f"No installed application matched '{spoken}'. Do NOT run a web search.",
                    app=spoken,
                    app_status=res.status,
                )

            if res.status == win_apps.APPLICATION_LAUNCH_FAILED:
                _log(player, f"JARVIS: Failed to launch {spoken}: {res.reason}")
                return outcome.failed(
                    "open_app",
                    res.reason or f"Failed to launch '{spoken}'.",
                    app=spoken,
                    target=res.matched_app.target if res.matched_app else "",
                    app_status=res.status,
                )

            # APPLICATION_LAUNCHED / APPLICATION_VERIFICATION_UNAVAILABLE
            _log(player, f"JARVIS: {spoken} launch status: {res.status}")
            return outcome.unverified(
                "open_app",
                res.reason or f"Launch was requested ({res.status}), but a visible window could not be confirmed yet.",
                app=spoken,
                matched=res.matched_app.name if res.matched_app else spoken,
                app_status=res.status,
                pid=res.pid,
            )
        except Exception as exc:
            print(f"[open_app] {type(exc).__name__}: {exc}")
            return outcome.failed(
                "open_app",
                f"opening {spoken} failed: {exc}",
                app=spoken,
                app_status=win_apps.APPLICATION_LAUNCH_FAILED,
            )

    if _SYSTEM not in _NON_WINDOWS_LAUNCHERS:
        return outcome.failed(
            "open_app",
            f"this operating system ({_SYSTEM}) is not supported",
            app=spoken,
            app_status=win_apps.APPLICATION_LAUNCH_FAILED,
        )

    existing = appidentity.running(spoken, include_self=True)
    if existing:
        for candidate in existing[:8]:
            if appidentity.focus(candidate):
                _log(player, f"JARVIS: {candidate.label} brought to the front.")
                return outcome.done(
                    "open_app",
                    app=spoken,
                    matched=candidate.label,
                    app_status=win_apps.APPLICATION_ALREADY_RUNNING,
                    already_running=True,
                    focused=True,
                    verified=True,
                )

    launcher_name = appidentity.launcher_name(spoken)
    before = appidentity.snapshot()
    _log(player, f"JARVIS: Opening {spoken}…")
    threading.Thread(
        target=_launch_and_verify_non_windows,
        args=(player, spoken, launcher_name, before),
        daemon=True,
        name=f"open-app-{spoken[:20]}",
    ).start()
    return outcome.started(
        "open_app",
        app=spoken,
        app_status=win_apps.APPLICATION_LAUNCH_REQUESTED,
    )


# ── Tool declaration (auto-discovered by core/action_loader.py) ──────────────
TOOL = {
    "name": "open_app",
    "description": (
        "Opens an installed desktop application on this computer. ALWAYS use this "
        "tool whenever the user asks to open, launch, start, or run any application "
        "or program (for example: 'Open Antigravity', 'Open Antigravity app', "
        "'Launch VS Code', 'Open Settings', 'Start Notepad'). "
        "NEVER call web_search for an application-launch request, even if the app "
        "is unfamiliar or not found — if open_app reports APPLICATION_NOT_FOUND or "
        "APPLICATION_AMBIGUOUS, relay that directly to the user instead of searching the web. "
        "To CLOSE an application use computer_control with action='close_app'. "
        "DO NOT use this tool to reach a WEB PAGE ('open YouTube', 'search the web' "
        "belong to browser_control or web_search)."
    ),
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "app_name": {
                "type": "STRING",
                "description": (
                    "The application's name (e.g. 'Antigravity', 'Visual Studio Code', "
                    "'WhatsApp', 'Settings', 'Notepad'). Expand shorthand like 'vs code' "
                    "to 'Visual Studio Code' or 'wp' to 'WhatsApp'."
                ),
            }
        },
        "required": ["app_name"],
    },
    "handler": open_app,
}
