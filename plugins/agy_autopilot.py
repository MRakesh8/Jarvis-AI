"""
plugins/agy_autopilot.py — Autonomous Antigravity Project Builder & Feature-to-GitHub Pipeline.

Lets the user (via laptop voice/text OR mobile remote) say:
  - "Add <feature> to my current project using Antigravity and push to GitHub"
  - "Build a new <project> from scratch"

Pipeline:
  1. Resolve & sandbox-validate target workspace (active IDE/context or new folder in JarvisProjects)
  2. Execute via `AgyCliExecutor` (agy CLI) with automatic fallback to `DevAgentExecutor`
  3. Run lightweight verification if tests exist
  4. Secret-scan changed files (refusing .env, api_keys.json, *.key, *.pem, certs) and push to GitHub
"""
from __future__ import annotations

import json
import os
import re
import secrets
import subprocess
import sys
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Callable, Optional

from core import gemini
from core.pm.executor_adapter import AgyCliExecutor, DevAgentExecutor

PLUGIN = {
    "name": "agy_autopilot",
    "description": (
        "Use Antigravity (AGY) to autonomously build a new project or add features to an existing "
        "project, verify it, and optionally push the changes to GitHub. Ideal when the user says "
        "'add this feature to my project and push to GitHub' or 'build this project for me'."
    ),
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "action": {
                "type": "STRING",
                "enum": ["add_feature", "build_project", "status"],
                "description": (
                    "add_feature = implement requested feature(s) in an existing/active project; "
                    "build_project = create and build a new project from scratch; "
                    "status = check status of a running or recent Antigravity autopilot job."
                ),
            },
            "instruction": {
                "type": "STRING",
                "description": "What feature to add or what project to build.",
            },
            "project_path": {
                "type": "STRING",
                "description": "Optional local project folder path. Auto-detected if omitted.",
            },
            "project_name": {
                "type": "STRING",
                "description": "Optional folder name for build_project.",
            },
            "push_to_github": {
                "type": "BOOLEAN",
                "description": "If true, commit and push changes to GitHub after building.",
            },
            "confirm": {
                "type": "BOOLEAN",
                "description": "Explicit user confirmation required to push to GitHub.",
            },
            "job_id": {
                "type": "STRING",
                "description": "Job ID for status checks.",
            },
        },
        "required": ["action"],
    },
}

_LOCK = threading.Lock()
_JOBS: dict[str, dict[str, Any]] = {}
_PROJECTS_ROOT = Path.home() / "Desktop" / "JarvisProjects"
_BLOCKED_SYSTEM_PARTS = {"windows", "system32", "syswow64", "program files", "program files (x86)", "certs", ".ssh", ".gnupg"}
_SECRET_FILENAMES = {".env", "api_keys.json", "remote_pin.json", "id_rsa", "id_ed25519", "jarvis.key"}
_SECRET_EXTS = {".key", ".pem", ".p12", ".pfx"}


def _jobs_store_path() -> Path:
    base = Path(sys.executable).parent if getattr(sys, "frozen", False) else Path(__file__).resolve().parent.parent
    p = base / "memory" / "agy_jobs.json"
    p.parent.mkdir(parents=True, exist_ok=True)
    return p


def _load_persisted_jobs() -> None:
    p = _jobs_store_path()
    if not p.exists():
        return
    try:
        data = json.loads(p.read_text(encoding="utf-8"))
        if isinstance(data, dict):
            for k, v in data.items():
                if isinstance(v, dict):
                    _JOBS.setdefault(k, v)
    except Exception:
        pass


def _persist_jobs() -> None:
    try:
        p = _jobs_store_path()
        # Keep most recent 40 jobs
        items = list(_JOBS.items())[-40:]
        p.write_text(json.dumps(dict(items), indent=2, ensure_ascii=False), encoding="utf-8")
    except Exception:
        pass


_load_persisted_jobs()


def is_safe_workspace(path: Path) -> bool:
    """Ensure target workspace is not a protected OS, credential, or cert directory."""
    try:
        resolved = path.resolve()
    except Exception:
        return False
    parts_lower = {p.lower() for p in resolved.parts}
    if parts_lower & _BLOCKED_SYSTEM_PARTS:
        return False
    if resolved == resolved.anchor or str(resolved) == str(Path.home().resolve()):
        return False
    return True


def _detect_active_project() -> Optional[Path]:
    """Try to infer the active project folder from DesktopContextEngine or cwd."""
    try:
        from core.context import DesktopContextEngine
        eng = DesktopContextEngine()
        eng.refresh_project_and_tasks()
        proj_path = getattr(eng.ctx, "project_path", "") or getattr(eng.ctx, "workspace", "")
        if proj_path:
            p = Path(proj_path)
            if p.exists() and p.is_dir() and is_safe_workspace(p):
                return p
    except Exception:
        pass
    return None


def _slugify(name: str) -> str:
    s = re.sub(r"[^a-zA-Z0-9_-]+", "-", (name or "").strip()).strip("-").lower()
    return s[:40] or f"project-{secrets.token_hex(2)}"


def _git(ws: Path, *args: str, timeout: int = 30) -> tuple[int, str, str]:
    res = subprocess.run(
        ["git", *args],
        cwd=str(ws),
        capture_output=True,
        text=True,
        timeout=timeout,
        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
    )
    return res.returncode, (res.stdout or "").strip(), (res.stderr or "").strip()


def _has_secret_files(ws: Path) -> list[str]:
    """Return any modified/untracked secret files that must never be pushed."""
    rc, out, _ = _git(ws, "status", "--porcelain")
    if rc != 0:
        return []
    flagged: list[str] = []
    for line in out.splitlines():
        rel = line[3:].strip().strip('"')
        name = Path(rel).name.lower()
        ext = Path(rel).suffix.lower()
        if name in _SECRET_FILENAMES or ext in _SECRET_EXTS or name.startswith(".env."):
            flagged.append(rel)
    return flagged


def _log(player, text: str, broadcast_fn: Optional[Callable[[dict], None]] = None) -> None:
    if player is not None:
        try:
            player.write_log(f"JARVIS [Autopilot]: {text}")
        except Exception:
            pass
    if broadcast_fn is not None:
        try:
            broadcast_fn({"type": "sys", "text": f"[Autopilot] {text}"})
        except Exception:
            pass


def _show(player, title: str, text: str) -> None:
    if player is not None:
        try:
            player.show_content(title, text)
        except Exception:
            pass


def start_autopilot_job(
    *,
    action: str,
    instruction: str,
    project_path: str = "",
    project_name: str = "",
    push_to_github: bool = False,
    confirm: bool = False,
    player=None,
    broadcast_fn: Optional[Callable[[dict], None]] = None,
) -> dict[str, Any]:
    """Validate inputs, register a job, and execute Antigravity + optional GitHub push."""
    if action == "build_project":
        slug = _slugify(project_name or instruction[:32])
        ws = Path(project_path).expanduser() if project_path.strip() else (_PROJECTS_ROOT / slug)
        ws.mkdir(parents=True, exist_ok=True)
    else:
        if project_path.strip():
            ws = Path(project_path).expanduser()
        else:
            ws = _detect_active_project() or Path.cwd()

    if not is_safe_workspace(ws):
        raise ValueError(f"Blocked unsafe workspace path: {ws}")
    if not ws.exists() or not ws.is_dir():
        raise ValueError(f"Workspace directory not found: {ws}")

    job_id = "agy-" + secrets.token_hex(3)
    job = {
        "job_id": job_id,
        "action": action,
        "instruction": instruction,
        "workspace": str(ws.resolve()),
        "push_to_github": bool(push_to_github),
        "confirm": bool(confirm),
        "status": "queued",
        "executor": "",
        "files_changed": [],
        "summary": "",
        "error": "",
        "created_at": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    }
    with _LOCK:
        _JOBS[job_id] = job
        _persist_jobs()

    def _worker():
        try:
            with _LOCK:
                job["status"] = "building"
            _log(player, f"Job {job_id}: starting in {ws.name}...", broadcast_fn)

            if action == "build_project" and not (ws / ".git").exists():
                _git(ws, "init")

            agy = AgyCliExecutor(mode="accept-edits")
            executor = agy if agy.is_available() else DevAgentExecutor()
            with _LOCK:
                job["executor"] = executor.name

            full_prompt = (
                f"Workspace: {ws}\n"
                f"Task ({action}): {instruction}\n\n"
                "Requirements:\n"
                "1. Implement the requested feature/project cleanly in this workspace.\n"
                "2. Add or update tests and run them to verify everything works.\n"
                "3. Do not leave secrets or API keys in source files.\n"
            )
            res = executor.execute(full_prompt, ws, task_id=job_id, timeout_sec=300)
            with _LOCK:
                job["files_changed"] = list(res.files_changed or [])

            if not res.success:
                with _LOCK:
                    job["status"] = "failed"
                    job["error"] = res.error or res.stderr or "Execution failed"
                _log(player, f"Job {job_id} failed: {job['error']}", broadcast_fn)
                _show(player, f"AUTOPILOT FAILED ({job_id})", job["error"])
                return

            push_note = "GitHub push not requested."
            if push_to_github:
                if not confirm:
                    push_note = "Skipped GitHub push (confirm=true required)."
                elif not (ws / ".git").exists():
                    push_note = "Skipped GitHub push (workspace is not a git repo)."
                else:
                    secrets_found = _has_secret_files(ws)
                    if secrets_found:
                        push_note = f"BLOCKED GitHub push — secret files detected: {', '.join(secrets_found)}"
                    else:
                        with _LOCK:
                            job["status"] = "pushing"
                        _log(player, f"Job {job_id}: committing & pushing to GitHub...", broadcast_fn)
                        _, st, _ = _git(ws, "status", "--porcelain")
                        if st:
                            cmsg = gemini.text(
                                f"Write a concise 1-line conventional commit message for:\n{instruction[:300]}",
                                tier=gemini.FAST,
                                timeout_ms=15_000,
                            ) or f"feat: {instruction[:50]}"
                            cmsg = cmsg.splitlines()[0].strip().strip('"`')[:72]
                            _git(ws, "add", "-A")
                            _git(ws, "commit", "-m", cmsg)
                        rc_p, out_p, err_p = _git(ws, "push", timeout=45)
                        if rc_p == 0:
                            push_note = "Pushed changes to GitHub successfully."
                        else:
                            push_note = f"GitHub push failed: {err_p or out_p}"

            summary = (
                f"Job ID: {job_id}\n"
                f"Executor: {executor.name}\n"
                f"Workspace: {ws}\n"
                f"Files Changed ({len(job['files_changed'])}): {', '.join(job['files_changed'][:15]) or 'none'}\n"
                f"GitHub: {push_note}\n\n"
                f"Output:\n{(res.stdout or '')[:2500]}"
            )
            with _LOCK:
                job["status"] = "done"
                job["summary"] = summary
                _persist_jobs()
            _log(player, f"Job {job_id} complete. {push_note}", broadcast_fn)
            _show(player, f"AUTOPILOT COMPLETE ({job_id})", summary)
        except Exception as exc:
            with _LOCK:
                job["status"] = "failed"
                job["error"] = str(exc)
                _persist_jobs()
            _log(player, f"Job {job_id} error: {exc}", broadcast_fn)

    threading.Thread(target=_worker, daemon=True).start()
    return job


def list_jobs(limit: int = 20) -> list[dict[str, Any]]:
    with _LOCK:
        vals = [dict(v) for v in _JOBS.values()]
    return list(reversed(vals[-limit:]))


def update_job(
    job_id: str,
    *,
    instruction: Optional[str] = None,
    project_path: Optional[str] = None,
    push_to_github: Optional[bool] = None,
    rerun: bool = False,
    player=None,
    broadcast_fn: Optional[Callable[[dict], None]] = None,
) -> dict[str, Any]:
    """Edit an existing Antigravity job's details and optionally re-run it."""
    with _LOCK:
        existing = _JOBS.get(job_id)
        if not existing:
            raise ValueError(f"Job '{job_id}' not found")
        if instruction is not None and instruction.strip():
            existing["instruction"] = instruction.strip()
        if project_path is not None and project_path.strip():
            ws = Path(project_path).expanduser()
            if not is_safe_workspace(ws):
                raise ValueError(f"Blocked unsafe workspace path: {ws}")
            existing["workspace"] = str(ws)
        if push_to_github is not None:
            existing["push_to_github"] = bool(push_to_github)
        existing["updated_at"] = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        _persist_jobs()
        snapshot = dict(existing)

    if rerun:
        return start_autopilot_job(
            action=snapshot.get("action") or "add_feature",
            instruction=snapshot["instruction"],
            project_path=snapshot["workspace"],
            push_to_github=bool(snapshot.get("push_to_github", False)),
            confirm=True,
            player=player,
            broadcast_fn=broadcast_fn,
        )
    return snapshot


def get_job(job_id: str = "") -> Optional[dict[str, Any]]:
    with _LOCK:
        if job_id:
            return dict(_JOBS[job_id]) if job_id in _JOBS else None
        if not _JOBS:
            return None
        latest_key = list(_JOBS.keys())[-1]
        return dict(_JOBS[latest_key])


def run(parameters: dict, player=None, session_memory=None) -> str:
    try:
        p = dict(parameters or {})
        action = str(p.get("action") or "add_feature").strip().lower()

        if action == "status":
            job = get_job(str(p.get("job_id") or "").strip())
            if not job:
                return "No Antigravity autopilot jobs have run yet."
            if job.get("summary"):
                _show(player, f"AUTOPILOT STATUS ({job['job_id']})", job["summary"])
            return f"Job {job['job_id']} is {job['status']} ({job['executor']}) in {job['workspace']}."

        instruction = str(p.get("instruction") or "").strip()
        if not instruction:
            return "Tell me what feature to add or what project to build."

        job = start_autopilot_job(
            action=action,
            instruction=instruction,
            project_path=str(p.get("project_path") or ""),
            project_name=str(p.get("project_name") or ""),
            push_to_github=bool(p.get("push_to_github", False)),
            confirm=bool(p.get("confirm", False)),
            player=player,
        )
        return (
            f"Started Antigravity autopilot job {job['job_id']} in {Path(job['workspace']).name}. "
            "I will notify you when it finishes."
        )
    except Exception as exc:
        return f"Antigravity autopilot error: {exc}"
