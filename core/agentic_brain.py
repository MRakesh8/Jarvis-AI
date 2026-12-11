"""Antigravity-Grade Agentic Engine for JARVIS.

Provides Plan -> Execute -> Verify -> Fix multi-turn execution across all
JARVIS actions, plugins, and workspace/command tools.
"""

from __future__ import annotations

import subprocess
import threading
import time
import uuid
from pathlib import Path
from typing import Any

ROOT_DIR = Path(__file__).resolve().parent.parent

_RUNS_LOCK = threading.Lock()
_RUNS: dict[str, dict[str, Any]] = {}

_BUILTIN_DECLS: list[dict[str, Any]] = [
    {
        "name": "ag_read_file",
        "description": "Read lines from a file inside the JARVIS workspace.",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "path": {"type": "STRING", "description": "Relative or absolute path inside workspace."},
                "start_line": {"type": "INTEGER", "description": "1-based start line (default 1)."},
                "end_line": {"type": "INTEGER", "description": "1-based end line (default 120)."},
            },
            "required": ["path"],
        },
    },
    {
        "name": "ag_search_code",
        "description": "Search for a text pattern across files in a workspace directory.",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "pattern": {"type": "STRING", "description": "Substring or regex to search for."},
                "directory": {"type": "STRING", "description": "Subdirectory (default '.')."},
            },
            "required": ["pattern"],
        },
    },
    {
        "name": "ag_run_command",
        "description": "Run a shell/PowerShell command in the workspace and return exit code + output.",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "command": {"type": "STRING", "description": "Command to execute."},
                "timeout_s": {"type": "INTEGER", "description": "Timeout seconds (default 20)."},
            },
            "required": ["command"],
        },
    },
    {
        "name": "ag_list_dir",
        "description": "List files and folders inside a workspace directory.",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "directory": {"type": "STRING", "description": "Relative path (default '.')."},
            },
        },
    },
    {
        "name": "ag_write_file",
        "description": "Create or overwrite a file inside the workspace.",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "path": {"type": "STRING", "description": "Relative path inside workspace."},
                "content": {"type": "STRING", "description": "Full file content."},
            },
            "required": ["path", "content"],
        },
    },
    {
        "name": "ag_edit_file",
        "description": "Replace an exact target snippet in a workspace file.",
        "parameters": {
            "type": "OBJECT",
            "properties": {
                "path": {"type": "STRING", "description": "Relative path inside workspace."},
                "target": {"type": "STRING", "description": "Exact existing text to replace."},
                "replacement": {"type": "STRING", "description": "New replacement text."},
            },
            "required": ["path", "target", "replacement"],
        },
    },
]


def _safe_resolve(path_str: str, workspace: Path) -> Path:
    p = Path(path_str)
    if not p.is_absolute():
        p = workspace / p
    resolved = p.resolve()
    ws_resolved = workspace.resolve()
    if resolved != ws_resolved and ws_resolved not in resolved.parents:
        raise ValueError("Path escapes workspace boundary.")
    return resolved


def _run_builtin(name: str, args: dict[str, Any], workspace: Path) -> str:
    if name == "ag_read_file":
        target = _safe_resolve(str(args.get("path") or ""), workspace)
        if not target.exists():
            return f"File not found: {target}"
        lines = target.read_text(encoding="utf-8", errors="ignore").splitlines()
        s = max(1, int(args.get("start_line") or 1))
        e = max(s, min(len(lines), int(args.get("end_line") or (s + 119))))
        numbered = [f"{i}: {lines[i - 1]}" for i in range(s, e + 1)]
        return "\n".join(numbered)[:4000]

    if name == "ag_search_code":
        pat = str(args.get("pattern") or "").strip().lower()
        sub = _safe_resolve(str(args.get("directory") or "."), workspace)
        hits: list[str] = []
        for f in sub.rglob("*.py"):
            if ".venv" in f.parts or "__pycache__" in f.parts:
                continue
            try:
                for idx, line in enumerate(f.read_text(encoding="utf-8", errors="ignore").splitlines(), start=1):
                    if pat in line.lower():
                        hits.append(f"{f.relative_to(workspace)}:{idx}: {line.strip()[:120]}")
                        if len(hits) >= 25:
                            return "\n".join(hits)
            except Exception:
                continue
        return "\n".join(hits) if hits else f"No matches for '{pat}'."

    if name == "ag_run_command":
        cmd = str(args.get("command") or "").strip()
        if not cmd:
            return "Empty command."
        timeout = max(2, min(60, int(args.get("timeout_s") or 20)))
        proc = subprocess.run(
            ["powershell", "-NoProfile", "-Command", cmd],
            cwd=str(workspace),
            capture_output=True,
            text=True,
            timeout=timeout,
        )
        out = (proc.stdout or "") + ("\n" + proc.stderr if proc.stderr else "")
        return f"exit={proc.returncode}\n{out.strip()[:3000]}"

    if name == "ag_list_dir":
        sub = _safe_resolve(str(args.get("directory") or "."), workspace)
        if not sub.exists():
            return f"Directory not found: {sub}"
        items = []
        for entry in sorted(sub.iterdir()):
            if entry.name in (".venv", "__pycache__", ".git"):
                continue
            tag = "[DIR]" if entry.is_dir() else f"[{entry.stat().st_size}B]"
            items.append(f"{tag} {entry.name}")
            if len(items) >= 60:
                break
        return "\n".join(items) if items else "(empty directory)"

    if name == "ag_write_file":
        target = _safe_resolve(str(args.get("path") or ""), workspace)
        target.parent.mkdir(parents=True, exist_ok=True)
        content = str(args.get("content") or "")
        target.write_text(content, encoding="utf-8")
        return f"Wrote {len(content)} chars to {target.relative_to(workspace)}"

    if name == "ag_edit_file":
        target = _safe_resolve(str(args.get("path") or ""), workspace)
        if not target.exists():
            return f"File not found: {target}"
        src = target.read_text(encoding="utf-8")
        old = str(args.get("target") or "")
        new = str(args.get("replacement") or "")
        if not old or old not in src:
            return f"Target text not found in {target.relative_to(workspace)}"
        updated = src.replace(old, new, 1)
        target.write_text(updated, encoding="utf-8")
        return f"Edited {target.relative_to(workspace)} successfully."

    return f"Unknown builtin tool: {name}"


def run_agentic_task(
    goal: str,
    workspace: Path | None = None,
    max_turns: int = 10,
    player: Any = None,
) -> dict[str, Any]:
    """Execute a multi-step Plan -> Execute -> Verify -> Fix task like Antigravity."""
    from core.action_loader import discover_actions
    from core.autonomous_agent import plan_goal_steps
    from core.plugin_loader import discover_plugins
    from core.tasks.brain import ask

    ws = workspace or ROOT_DIR
    run_id = uuid.uuid4().hex[:10]
    steps = plan_goal_steps(goal)

    record: dict[str, Any] = {
        "run_id": run_id,
        "goal": goal,
        "status": "running",
        "steps": steps,
        "tools_used": [],
        "reply": "",
        "started_at": time.time(),
    }
    with _RUNS_LOCK:
        _RUNS[run_id] = record

    acts = discover_actions(ROOT_DIR / "actions")
    plugs = discover_plugins(ROOT_DIR / "plugins", set(acts._actions.keys()))
    decls = acts.get_tool_declarations() + plugs.get_tool_declarations() + _BUILTIN_DECLS

    plan_text = "\n".join(f"- Step {s['step']}: {s['description']}" for s in steps)
    system = (
        "You are JARVIS Antigravity Mode — an autonomous multi-step engineer & browser operator.\n"
        "Follow Plan -> Execute -> Verify -> Fix:\n"
        "1. BROWSER & SHOPPING: Never guess selectors or stop at 'cannot confirm'.\n"
        "   - Use browser_control(action='browse_task', url=..., query=...) to open & search.\n"
        "   - Use browser_control(action='dom_snapshot') to see numbered clickable [N] elements, "
        "then click_id(element_id=N) or type_id(element_id=N, text=...) to interact accurately.\n"
        "   - Use browser_control(action='extract_reviews', description='<product>') to open a product, "
        "switch to its new tab, scroll to Ratings & Reviews, and read customer reviews.\n"
        "   - If stuck or visual layout is unclear, use browser_control(action='inspect_screen').\n"
        "2. CODING & WORKSPACE: Use ag_list_dir, ag_search_code, ag_read_file, ag_edit_file, ag_write_file, "
        "and ag_run_command (run tests/checks after edits).\n"
        "3. Never claim success without verifying the actual tool output.\n\n"
        f"Plan:\n{plan_text}"
    )

    turns: list[dict[str, Any]] = [{"role": "user", "text": goal}]

    try:
        for _ in range(max(2, min(max_turns, 14))):
            ans = ask(system, turns, decls)
            calls = ans.get("calls") or []
            if not calls:
                reply = str(ans.get("text") or "").strip() or "Completed."
                record["status"] = "completed"
                record["reply"] = reply
                if player is not None:
                    try:
                        player.show_content("JARVIS Agentic Result", reply)
                    except Exception:
                        pass
                return record

            turns.append({"role": "model", "calls": calls})
            results = []
            for call in calls:
                cname = call.get("name", "")
                cargs = call.get("args") or {}
                record["tools_used"].append(cname)
                if player is not None:
                    try:
                        player.write_log(f"[Agentic] Running {cname}...")
                    except Exception:
                        pass
                try:
                    if cname in ("ag_read_file", "ag_search_code", "ag_run_command", "ag_list_dir", "ag_write_file", "ag_edit_file"):
                        out = _run_builtin(cname, cargs, ws)
                    elif acts.has(cname):
                        out = acts.run(cname, cargs)
                    elif plugs.has(cname):
                        out = plugs.run(cname, cargs)
                    else:
                        out = f"Unknown tool '{cname}'"
                except Exception as exc:
                    out = f"Tool '{cname}' error: {exc}"
                results.append({"id": call.get("id", cname), "name": cname, "result": str(out)[:3500]})
            turns.append({"role": "tool", "results": results})

        final = ask(system, turns, None)
        record["status"] = "completed"
        record["reply"] = str(final.get("text") or "Completed.").strip()
    except Exception as exc:
        record["status"] = "failed"
        record["reply"] = f"Agentic execution failed: {exc}"
    return record


def launch_agentic_background(goal: str, player: Any = None) -> dict[str, Any]:
    run_id = uuid.uuid4().hex[:10]
    with _RUNS_LOCK:
        _RUNS[run_id] = {
            "run_id": run_id,
            "goal": goal,
            "status": "running",
            "tools_used": [],
            "reply": "",
            "started_at": time.time(),
        }

    def _worker() -> None:
        res = run_agentic_task(goal, player=player)
        with _RUNS_LOCK:
            _RUNS[run_id] = res

    t = threading.Thread(target=_worker, daemon=True, name=f"Agentic-{run_id}")
    t.start()
    return {"ok": True, "run_id": run_id, "status": "running"}


def list_agentic_runs() -> list[dict[str, Any]]:
    with _RUNS_LOCK:
        return sorted(_RUNS.values(), key=lambda x: x.get("started_at", 0), reverse=True)
