"""
core/win_apps.py — Read-only Windows application discovery, safe launch, and verification.

Discovers installed Windows applications without full-disk scans:
  - Executables on PATH
  - Registered URI schemes (e.g. ms-settings:)
  - User & All-Users Start Menu shortcuts (.lnk)
  - User & Public Desktop shortcuts (.lnk)
  - Windows Registry App Paths (HKCU / HKLM)
  - Windows Registry Uninstall metadata (DisplayName / InstallLocation / DisplayIcon)
  - Per-user %LOCALAPPDATA%\\Programs executables (bounded depth)
  - Microsoft Store / UWP StartApps (fallback when desktop sources find nothing)

Never executes raw user strings in a shell. Resolves targets to verified paths
before launching, detects ambiguity, and verifies process + window state after launch.
"""
from __future__ import annotations

from dataclasses import dataclass, field
import os
from pathlib import Path
import platform
import re
import shlex
import shutil
import subprocess
import time
from typing import Callable, Iterable, Optional

from core import appidentity

_OS = platform.system()

# Explicit lifecycle statuses for application launching
APPLICATION_FOUND = "APPLICATION_FOUND"
APPLICATION_LAUNCH_REQUESTED = "APPLICATION_LAUNCH_REQUESTED"
APPLICATION_LAUNCHED = "APPLICATION_LAUNCHED"
APPLICATION_ALREADY_RUNNING = "APPLICATION_ALREADY_RUNNING"
APPLICATION_VERIFIED_OPEN = "APPLICATION_VERIFIED_OPEN"
APPLICATION_NOT_FOUND = "APPLICATION_NOT_FOUND"
APPLICATION_LAUNCH_FAILED = "APPLICATION_LAUNCH_FAILED"
APPLICATION_AMBIGUOUS = "APPLICATION_AMBIGUOUS"
APPLICATION_VERIFICATION_UNAVAILABLE = "APPLICATION_VERIFICATION_UNAVAILABLE"

_LEADING_ACTION_RE = re.compile(
    r"^(?:please\s+)?(?:open|launch|start|run|switch\s+to|focus|activate)\s+(?:the\s+)?",
    re.IGNORECASE,
)
_TRAILING_FILLER_RE = re.compile(
    r"\s+(?:app|application|program|software|please)(?:[\s.!?]*)$",
    re.IGNORECASE,
)
_SKIP_EXE_STEMS = (
    "unins",
    "uninstall",
    "setup",
    "installer",
    "update",
    "updater",
    "squirrel",
    "crashpad",
    "crashreporter",
    "elevate",
    "helper",
)


@dataclass
class InstalledApp:
    """A discovered Windows application or shortcut."""

    name: str
    target: str
    launch_kind: str  # exe | shortcut | uri | uwp | path
    source: str
    exe_path: str = ""
    working_dir: str = ""
    arguments: str = ""
    score: int = 0

    @property
    def verify_hint(self) -> str:
        """Best process/app name hint for post-launch verification."""
        if self.exe_path:
            return os.path.splitext(os.path.basename(self.exe_path))[0]
        if self.target.lower().endswith(".exe"):
            return os.path.splitext(os.path.basename(self.target))[0]
        return self.name


@dataclass
class AppLaunchResult:
    """Structured outcome of an application launch attempt."""

    status: str
    requested_name: str
    matched_app: Optional[InstalledApp] = None
    candidates: list[InstalledApp] = field(default_factory=list)
    pid: Optional[int] = None
    window_titles: list[str] = field(default_factory=list)
    foreground_title: str = ""
    reason: str = ""
    verified: bool = False


def normalize_app_query(spoken: str) -> str:
    """Strip conversational wrappers like 'Open Antigravity app.' -> 'Antigravity'."""
    text = (spoken or "").strip().strip(".!?\"'")
    if not text:
        return ""
    stripped = _LEADING_ACTION_RE.sub("", text).strip()
    if stripped:
        text = stripped
    stripped = _TRAILING_FILLER_RE.sub("", text).strip().strip(".!?\"'")
    if stripped:
        text = stripped
    return text


def _is_skipped_exe(path_or_name: str) -> bool:
    stem = os.path.splitext(os.path.basename(path_or_name or ""))[0].lower()
    if not stem:
        return True
    return any(tok in stem for tok in _SKIP_EXE_STEMS)


def _score_candidate(queries: list[str], name: str, exe_path: str = "") -> int:
    """Score a discovered app against folded query variants."""
    stems: list[str] = []
    for raw in (name, os.path.splitext(os.path.basename(exe_path or ""))[0]):
        f = appidentity.fold(raw)
        if f and f not in stems:
            stems.append(f)

    best = 0
    for q in queries:
        if not q:
            continue
        for stem in stems:
            if stem == q:
                best = max(best, 100)
            elif len(q) >= appidentity._MIN_PARTIAL:
                if stem.startswith(q) or q.startswith(stem):
                    best = max(best, 60)
                elif q in stem:
                    best = max(best, 30)
    return best


def _resolve_lnk(lnk_path: Path) -> Optional[tuple[str, str, str]]:
    """Resolve a Windows .lnk shortcut to (target_path, arguments, working_dir)."""
    if _OS != "Windows":
        return None
    pythoncom = None
    coinit = False
    try:
        import pythoncom as _pythoncom
        import win32com.client

        pythoncom = _pythoncom
        try:
            pythoncom.CoInitialize()
            coinit = True
        except Exception:
            coinit = False

        shell = win32com.client.Dispatch("WScript.Shell")
        shortcut = shell.CreateShortcut(str(lnk_path))
        target = str(getattr(shortcut, "TargetPath", "") or "").strip()
        args = str(getattr(shortcut, "Arguments", "") or "").strip()
        workdir = str(getattr(shortcut, "WorkingDirectory", "") or "").strip()
        if not target:
            return None
        return target, args, workdir
    except Exception:
        return None
    finally:
        if coinit and pythoncom is not None:
            try:
                pythoncom.CoUninitialize()
            except Exception:
                pass


def _iter_shortcut_dirs() -> list[tuple[str, Path]]:
    dirs: list[tuple[str, Path]] = []
    appdata = os.environ.get("APPDATA")
    if appdata:
        dirs.append(("start_menu_user", Path(appdata) / "Microsoft" / "Windows" / "Start Menu" / "Programs"))
    progdata = os.environ.get("ProgramData")
    if progdata:
        dirs.append(("start_menu_common", Path(progdata) / "Microsoft" / "Windows" / "Start Menu" / "Programs"))
    userprofile = os.environ.get("USERPROFILE")
    if userprofile:
        dirs.append(("desktop_user", Path(userprofile) / "Desktop"))
    public = os.environ.get("PUBLIC")
    if public:
        dirs.append(("desktop_public", Path(public) / "Desktop"))
    return [(src, p) for src, p in dirs if p.exists() and p.is_dir()]


def _scan_shortcuts(queries: list[str]) -> list[InstalledApp]:
    found: list[InstalledApp] = []
    for source, root in _iter_shortcut_dirs():
        try:
            for lnk in root.rglob("*.lnk"):
                name = lnk.stem.strip()
                if not name or _is_skipped_exe(name):
                    continue
                # Quick pre-filter on shortcut name before COM resolution
                quick = _score_candidate(queries, name)
                if quick <= 0:
                    continue
                resolved = _resolve_lnk(lnk)
                if not resolved:
                    continue
                target, args, workdir = resolved
                if not os.path.exists(target) or _is_skipped_exe(target):
                    continue
                score = _score_candidate(queries, name, target)
                if score <= 0:
                    continue
                exe_path = target if target.lower().endswith(".exe") else ""
                found.append(
                    InstalledApp(
                        name=name,
                        target=str(lnk),
                        launch_kind="shortcut",
                        source=source,
                        exe_path=exe_path,
                        working_dir=workdir,
                        arguments=args,
                        score=score,
                    )
                )
        except Exception:
            continue
    return found


def _scan_registry_app_paths(queries: list[str]) -> list[InstalledApp]:
    if _OS != "Windows":
        return []
    found: list[InstalledApp] = []
    try:
        import winreg
    except ImportError:
        return []

    subkey = r"SOFTWARE\Microsoft\Windows\CurrentVersion\App Paths"
    for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        try:
            with winreg.OpenKey(hive, subkey, 0, winreg.KEY_READ) as root:
                count = winreg.QueryInfoKey(root)[0]
                for i in range(count):
                    try:
                        app_key_name = winreg.EnumKey(root, i)
                        stem = os.path.splitext(app_key_name)[0]
                        with winreg.OpenKey(root, app_key_name, 0, winreg.KEY_READ) as k:
                            val, _ = winreg.QueryValueEx(k, "")
                        exe = str(val or "").strip().strip('"')
                        if not exe or not os.path.isfile(exe) or _is_skipped_exe(exe):
                            continue
                        score = _score_candidate(queries, stem, exe)
                        if score > 0:
                            found.append(
                                InstalledApp(
                                    name=stem,
                                    target=exe,
                                    launch_kind="exe",
                                    source="registry_app_paths",
                                    exe_path=exe,
                                    working_dir=os.path.dirname(exe),
                                    score=score,
                                )
                            )
                    except OSError:
                        continue
        except OSError:
            continue
    return found


def _extract_exe_from_icon(icon_val: str) -> str:
    raw = (icon_val or "").strip()
    if not raw:
        return ""
    if raw.startswith('"'):
        parts = raw.split('"', 2)
        cand = parts[1] if len(parts) > 1 else raw
    else:
        cand = raw.split(",", 1)[0].strip()
    if cand.lower().endswith(".exe") and os.path.isfile(cand) and not _is_skipped_exe(cand):
        return cand
    return ""


def _scan_registry_uninstall(queries: list[str]) -> list[InstalledApp]:
    if _OS != "Windows":
        return []
    found: list[InstalledApp] = []
    try:
        import winreg
    except ImportError:
        return []

    keys = [
        (winreg.HKEY_CURRENT_USER, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"),
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\Microsoft\Windows\CurrentVersion\Uninstall"),
        (winreg.HKEY_LOCAL_MACHINE, r"SOFTWARE\WOW6432Node\Microsoft\Windows\CurrentVersion\Uninstall"),
    ]
    for hive, subkey in keys:
        try:
            with winreg.OpenKey(hive, subkey, 0, winreg.KEY_READ) as root:
                count = winreg.QueryInfoKey(root)[0]
                for i in range(count):
                    try:
                        name_key = winreg.EnumKey(root, i)
                        with winreg.OpenKey(root, name_key, 0, winreg.KEY_READ) as item:
                            try:
                                display_name, _ = winreg.QueryValueEx(item, "DisplayName")
                            except OSError:
                                continue
                            display_name = str(display_name or "").strip()
                            if not display_name:
                                continue
                            quick = _score_candidate(queries, display_name)
                            if quick <= 0:
                                continue

                            exe = ""
                            try:
                                icon_val, _ = winreg.QueryValueEx(item, "DisplayIcon")
                                exe = _extract_exe_from_icon(str(icon_val or ""))
                            except OSError:
                                pass

                            if not exe:
                                try:
                                    loc, _ = winreg.QueryValueEx(item, "InstallLocation")
                                    loc_path = Path(str(loc or "").strip().strip('"'))
                                    if loc_path.is_dir():
                                        for cand in loc_path.glob("*.exe"):
                                            if not _is_skipped_exe(cand.name) and _score_candidate(queries, cand.stem, str(cand)) > 0:
                                                exe = str(cand)
                                                break
                                except OSError:
                                    pass

                            if exe and os.path.isfile(exe):
                                score = _score_candidate(queries, display_name, exe)
                                found.append(
                                    InstalledApp(
                                        name=display_name,
                                        target=exe,
                                        launch_kind="exe",
                                        source="registry_uninstall",
                                        exe_path=exe,
                                        working_dir=os.path.dirname(exe),
                                        score=score,
                                    )
                                )
                    except OSError:
                        continue
        except OSError:
            continue
    return found


def _scan_local_programs(queries: list[str]) -> list[InstalledApp]:
    if _OS != "Windows":
        return []
    local = os.environ.get("LOCALAPPDATA")
    if not local:
        return []
    root = Path(local) / "Programs"
    if not root.is_dir():
        return []

    found: list[InstalledApp] = []
    try:
        for entry in root.iterdir():
            if not entry.is_dir():
                continue
            for exe in entry.glob("*.exe"):
                if _is_skipped_exe(exe.name):
                    continue
                score = _score_candidate(queries, exe.stem, str(exe))
                if score > 0:
                    found.append(
                        InstalledApp(
                            name=exe.stem,
                            target=str(exe),
                            launch_kind="exe",
                            source="local_programs",
                            exe_path=str(exe),
                            working_dir=str(exe.parent),
                            score=score,
                        )
                    )
    except Exception:
        pass
    return found


def _scan_start_apps(queries: list[str]) -> list[InstalledApp]:
    """Read-only Microsoft Store / StartApps lookup via PowerShell Get-StartApps."""
    if _OS != "Windows":
        return []
    try:
        import json

        res = subprocess.run(
            [
                "powershell",
                "-NoProfile",
                "-NonInteractive",
                "-Command",
                "Get-StartApps | Select-Object Name, AppID | ConvertTo-Json -Compress",
            ],
            capture_output=True,
            text=True,
            timeout=5,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        if res.returncode != 0 or not res.stdout.strip():
            return []
        data = json.loads(res.stdout)
        if isinstance(data, dict):
            data = [data]
        found: list[InstalledApp] = []
        for item in data or []:
            name = str(item.get("Name") or "").strip()
            app_id = str(item.get("AppID") or "").strip()
            if not name or not app_id or _is_skipped_exe(name):
                continue
            score = _score_candidate(queries, name)
            if score > 0:
                found.append(
                    InstalledApp(
                        name=name,
                        target=f"shell:AppsFolder\\{app_id}",
                        launch_kind="uwp",
                        source="start_apps",
                        score=score,
                    )
                )
        return found
    except Exception:
        return []


_SOURCE_PRIORITY = {
    "uri": 0,
    "start_menu_user": 1,
    "start_menu_common": 2,
    "desktop_user": 3,
    "desktop_public": 4,
    "path": 5,
    "local_programs": 6,
    "registry_app_paths": 7,
    "registry_uninstall": 8,
    "start_apps": 9,
}


def _deduplicate_candidates(candidates: Iterable[InstalledApp]) -> list[InstalledApp]:
    """Collapse duplicates pointing to the same executable or same app identity."""
    # Pass 1: collapse identical target/exe_path (e.g. Start Menu .lnk and Uninstall entry for same .exe)
    by_path: dict[str, InstalledApp] = {}
    for app in candidates:
        path_key = os.path.normcase(app.exe_path or app.target)
        existing = by_path.get(path_key)
        app_rank = (app.score, -_SOURCE_PRIORITY.get(app.source, 99), -len(app.name))
        if existing is None:
            by_path[path_key] = app
        else:
            ext_rank = (existing.score, -_SOURCE_PRIORITY.get(existing.source, 99), -len(existing.name))
            if app_rank > ext_rank:
                by_path[path_key] = app

    # Pass 2: collapse system32 vs WindowsApps aliases sharing (folded_name, folded_exe_basename)
    by_identity: dict[str, InstalledApp] = {}
    for app in by_path.values():
        exe_base = appidentity.fold(os.path.splitext(os.path.basename(app.exe_path or app.target))[0])
        name_fold = appidentity.fold(app.name)
        id_key = f"{name_fold}|{exe_base}" if (app.exe_path and name_fold and exe_base) else os.path.normcase(app.target)
        existing = by_identity.get(id_key)
        if existing is None:
            by_identity[id_key] = app
        else:
            app_rank = (app.score, -_SOURCE_PRIORITY.get(app.source, 99), -len(app.name))
            ext_rank = (existing.score, -_SOURCE_PRIORITY.get(existing.source, 99), -len(existing.name))
            if app_rank > ext_rank:
                by_identity[id_key] = app

    out = list(by_identity.values())
    out.sort(key=lambda a: (-a.score, _SOURCE_PRIORITY.get(a.source, 99), len(a.name), a.name.lower()))
    return out


def discover_windows_apps(
    spoken: str,
    *,
    include_uwp: bool = False,
) -> list[InstalledApp]:
    """Discover installed Windows applications matching `spoken`, ranked best-first."""
    normalized = normalize_app_query(spoken)
    if not normalized:
        return []

    queries = appidentity.spelling_variants(normalized)
    if not queries:
        return []

    candidates: list[InstalledApp] = []

    # 1. URI schemes (e.g. ms-settings:)
    launcher_hint = appidentity.launcher_name(normalized)
    for raw_hint in (normalized, launcher_hint):
        scheme, _, rest = raw_hint.partition(":")
        if rest and scheme and scheme.isalnum() and len(scheme) > 1:
            candidates.append(
                InstalledApp(
                    name=normalized,
                    target=raw_hint,
                    launch_kind="uri",
                    source="uri",
                    score=100,
                )
            )

    # 2. Executables on PATH
    for raw_hint in (launcher_hint, normalized):
        resolved = shutil.which(raw_hint)
        if resolved and not _is_skipped_exe(resolved):
            candidates.append(
                InstalledApp(
                    name=os.path.splitext(os.path.basename(resolved))[0],
                    target=resolved,
                    launch_kind="path",
                    source="path",
                    exe_path=resolved,
                    working_dir=os.path.dirname(resolved),
                    score=max(60, _score_candidate(queries, normalized, resolved)),
                )
            )

    # 3. Start Menu & Desktop shortcuts, Registry, %LOCALAPPDATA%\Programs
    if _OS == "Windows":
        candidates.extend(_scan_shortcuts(queries))
        candidates.extend(_scan_registry_app_paths(queries))
        candidates.extend(_scan_registry_uninstall(queries))
        candidates.extend(_scan_local_programs(queries))

        deduped = _deduplicate_candidates(candidates)
        if not deduped and include_uwp:
            candidates.extend(_scan_start_apps(queries))
            deduped = _deduplicate_candidates(candidates)
        return deduped

    return _deduplicate_candidates(candidates)


def resolve_windows_app(
    spoken: str,
    *,
    discover_fn: Optional[Callable[[str], list[InstalledApp]]] = None,
) -> tuple[str, list[InstalledApp]]:
    """Resolve `spoken` to a single unambiguous InstalledApp or report not found / ambiguous."""
    if discover_fn is not None:
        matches = discover_fn(spoken)
    else:
        matches = discover_windows_apps(spoken, include_uwp=True)

    if not matches:
        return APPLICATION_NOT_FOUND, []

    if len(matches) == 1:
        return APPLICATION_FOUND, matches

    top = matches[0]
    second = matches[1]
    if top.score > second.score:
        return APPLICATION_FOUND, [top]

    # Tied top score across multiple distinct targets -> ask the user
    tied = [m for m in matches if m.score == top.score]
    return APPLICATION_AMBIGUOUS, tied[:5]


def launch_installed_app(app: InstalledApp) -> tuple[bool, Optional[int], str]:
    """Safely launch a verified InstalledApp without invoking a shell.

    Returns (started_ok, pid_or_none, error_message).
    """
    try:
        if app.launch_kind == "uri":
            os.startfile(app.target)  # noqa: S606
            return True, None, ""

        if app.launch_kind == "uwp":
            proc = subprocess.Popen(["explorer.exe", app.target])
            return True, proc.pid, ""

        exe = app.exe_path if app.exe_path and os.path.isfile(app.exe_path) else ""
        if app.launch_kind == "shortcut" and not exe:
            if not os.path.isfile(app.target):
                return False, None, f"Shortcut does not exist: {app.target}"
            os.startfile(app.target)  # noqa: S606
            return True, None, ""

        target_exe = exe or app.target
        if not target_exe or not os.path.isfile(target_exe):
            return False, None, f"Executable does not exist: {target_exe}"

        argv = [target_exe]
        if app.arguments:
            try:
                argv.extend(shlex.split(app.arguments, posix=False))
            except ValueError:
                pass

        cwd = app.working_dir if app.working_dir and os.path.isdir(app.working_dir) else os.path.dirname(target_exe)
        flags = getattr(subprocess, "DETACHED_PROCESS", 0) | getattr(subprocess, "CREATE_NEW_PROCESS_GROUP", 0)
        proc = subprocess.Popen(argv, cwd=cwd or None, creationflags=flags)
        return True, proc.pid, ""
    except Exception as exc:
        return False, None, f"{type(exc).__name__}: {exc}"


def get_foreground_window_title() -> str:
    """Best-effort active foreground window title on Windows."""
    if _OS != "Windows":
        return ""
    try:
        import ctypes

        user32 = ctypes.WinDLL("user32", use_last_error=True)
        hwnd = user32.GetForegroundWindow()
        if not hwnd:
            return ""
        length = user32.GetWindowTextLengthW(hwnd)
        if length <= 0:
            return ""
        buf = ctypes.create_unicode_buffer(length + 1)
        user32.GetWindowTextW(hwnd, buf, length + 1)
        return buf.value
    except Exception:
        return ""


def verify_app_open(
    app: InstalledApp,
    before_pids: set[int],
    *,
    launched_pid: Optional[int] = None,
    timeout: float = 6.0,
    poll: float = 0.25,
) -> tuple[str, Optional[int], list[str], str]:
    """Verify that the launched application actually started and opened a window.

    Returns (status, pid, window_titles, foreground_title).
    """
    if not appidentity._PSUTIL:
        return APPLICATION_VERIFICATION_UNAVAILABLE, launched_pid, [], get_foreground_window_title()

    hint = app.verify_hint or app.name
    deadline = time.monotonic() + timeout
    seen_pid: Optional[int] = None
    seen_titles: list[str] = []

    while time.monotonic() < deadline:
        # 1. Check direct launched PID if available
        if launched_pid and appidentity.is_running(launched_pid):
            seen_pid = launched_pid
            titles = appidentity._windows_by_pid().get(launched_pid, [])
            if titles:
                return APPLICATION_VERIFIED_OPEN, launched_pid, titles, get_foreground_window_title()

        # 2. Check any new matching process (Electron/multi-process apps spawn children!)
        matches = appidentity.running(hint, include_self=True)
        own = appidentity._own_stem()
        for m in matches:
            if own and appidentity.fold(os.path.splitext(m.name)[0]) == own:
                continue
            if m.pid not in before_pids or (launched_pid and m.pid == launched_pid):
                seen_pid = seen_pid or m.pid
                if m.titles:
                    return APPLICATION_VERIFIED_OPEN, m.pid, list(m.titles), get_foreground_window_title()

        time.sleep(poll)

    fg = get_foreground_window_title()
    if seen_pid is not None:
        return APPLICATION_LAUNCHED, seen_pid, seen_titles, fg
    if app.launch_kind == "uri" and fg and appidentity.fold(app.name) in appidentity.fold(fg):
        return APPLICATION_VERIFIED_OPEN, None, [fg], fg
    return APPLICATION_LAUNCH_FAILED, None, [], fg
