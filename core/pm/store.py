"""
core/pm/store.py — Persistent project-management storage.

Every project lives as a directory under PM_ROOT:

    ~/JarvisProjects/<slug>/
        project.json        — spec, roadmap, status
        bugs.json           — bug tracker
        lessons.json        — lessons learned
        tasks.json          — execution log
        reports/            — phase reports (phase_{id}.md)
        prompts/            — generated Antigravity prompts (task_{id}.txt)

The store uses a file-level RLock so multiple threads (action handler,
background timer) can read/write without corrupting JSON.

Nothing here touches Qt, main.py, or the network.
"""
from __future__ import annotations

import json
import os
import re
import sys
import threading
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Dict, List, Optional


def _base() -> Path:
    if getattr(sys, "frozen", False):
        return Path(sys.executable).parent
    return Path(__file__).resolve().parent.parent.parent


# Projects are stored beside the JARVIS app, NOT on the Desktop
PM_ROOT = _base() / "pm_projects"

_lock = threading.RLock()


# ── Helpers ───────────────────────────────────────────────────────────────────

def _now() -> str:
    return datetime.now().isoformat(timespec="seconds")


def _slug(name: str) -> str:
    s = re.sub(r"[^\w\-]+", "-", name.lower(), flags=re.UNICODE).strip("-")
    return s[:40].strip("-") or "project"


def _write(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    tmp = path.with_suffix(path.suffix + ".tmp")
    tmp.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")
    for attempt in range(20):
        try:
            os.replace(tmp, path)
            return
        except PermissionError:
            if attempt == 19:
                raise
            time.sleep(0.05)


_SAFE_ID_RE = re.compile(r"^[a-zA-Z0-9_\-]+$")


def _validate_id(value: str, label: str = "id") -> str:
    val = str(value or "").strip()
    if not val or not _SAFE_ID_RE.match(val):
        raise ValueError(f"Invalid {label}: {value!r}")
    return val


def _read(path: Path, default: Any) -> Any:
    if not path.exists():
        return default
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        # Preserve corrupted file instead of silently overwriting user data
        try:
            broken = path.with_name(f"{path.name}.broken-{int(time.time())}")
            os.replace(path, broken)
        except Exception:
            pass
        return default


# ── PMStore ───────────────────────────────────────────────────────────────────

class PMStore:
    """Low-level persistence layer for one project."""

    def __init__(self, project_id: str):
        self.project_id = _validate_id(project_id, "project_id")
        base_resolved = PM_ROOT.resolve()
        candidate = (PM_ROOT / self.project_id).resolve()
        if base_resolved not in candidate.parents:
            raise ValueError(f"Unsafe project path: {project_id!r}")
        self.root = candidate
        self.root.mkdir(parents=True, exist_ok=True)
        (self.root / "reports").mkdir(exist_ok=True)
        (self.root / "prompts").mkdir(exist_ok=True)

    # ── Core project file ────────────────────────────────────────────────────

    def _project_path(self) -> Path:
        return self.root / "project.json"

    def load_project(self) -> dict:
        with _lock:
            return _read(self._project_path(), {})

    def save_project(self, data: dict) -> None:
        with _lock:
            _write(self._project_path(), data)

    def update_project(self, **kwargs) -> dict:
        with _lock:
            data = _read(self._project_path(), {})
            data.update(kwargs)
            data["updated_at"] = _now()
            _write(self._project_path(), data)
            return data

    # ── Bugs ─────────────────────────────────────────────────────────────────

    def _bugs_path(self) -> Path:
        return self.root / "bugs.json"

    def load_bugs(self) -> list:
        with _lock:
            return _read(self._bugs_path(), [])

    def save_bugs(self, bugs: list) -> None:
        with _lock:
            _write(self._bugs_path(), bugs)

    def add_bug(self, bug: dict) -> dict:
        with _lock:
            bugs = _read(self._bugs_path(), [])
            bug["id"] = f"BUG-{len(bugs) + 1:04d}"
            bug["created_at"] = _now()
            bug["updated_at"] = _now()
            bug.setdefault("status", "OPEN")
            bugs.append(bug)
            _write(self._bugs_path(), bugs)
            return bug

    def update_bug(self, bug_id: str, **kwargs) -> Optional[dict]:
        with _lock:
            bugs = _read(self._bugs_path(), [])
            for b in bugs:
                if b.get("id") == bug_id:
                    b.update(kwargs)
                    b["updated_at"] = _now()
                    _write(self._bugs_path(), bugs)
                    return b
            return None

    # ── Tasks / execution log ─────────────────────────────────────────────────

    def _tasks_path(self) -> Path:
        return self.root / "tasks.json"

    def load_tasks(self) -> list:
        with _lock:
            return _read(self._tasks_path(), [])

    def add_task(self, task: dict) -> dict:
        with _lock:
            tasks = _read(self._tasks_path(), [])
            task["id"] = f"TASK-{len(tasks) + 1:04d}"
            task["created_at"] = _now()
            task["updated_at"] = _now()
            task.setdefault("status", "PENDING")
            tasks.append(task)
            _write(self._tasks_path(), tasks)
            return task

    def update_task(self, task_id: str, **kwargs) -> Optional[dict]:
        with _lock:
            tasks = _read(self._tasks_path(), [])
            for t in tasks:
                if t.get("id") == task_id:
                    t.update(kwargs)
                    t["updated_at"] = _now()
                    _write(self._tasks_path(), tasks)
                    return t
            return None

    # ── Lessons ───────────────────────────────────────────────────────────────

    def _lessons_path(self) -> Path:
        return self.root / "lessons.json"

    def load_lessons(self) -> list:
        with _lock:
            return _read(self._lessons_path(), [])

    def add_lesson(self, lesson: dict) -> dict:
        with _lock:
            lessons = _read(self._lessons_path(), [])
            lesson["id"] = f"LESSON-{len(lessons) + 1:04d}"
            lesson["created_at"] = _now()
            lesson.setdefault("confidence", "MEDIUM")
            lessons.append(lesson)
            _write(self._lessons_path(), lessons)
            return lesson

    def save_lessons(self, lessons: list) -> None:
        with _lock:
            _write(self._lessons_path(), lessons)

    # ── Reports ───────────────────────────────────────────────────────────────

    def save_report(self, phase_id: str, content: str) -> Path:
        safe_id = _validate_id(phase_id, "phase_id")
        path = self.root / "reports" / f"phase_{safe_id}.md"
        path.write_text(content, encoding="utf-8")
        return path

    def load_report(self, phase_id: str) -> str:
        safe_id = _validate_id(phase_id, "phase_id")
        path = self.root / "reports" / f"phase_{safe_id}.md"
        return path.read_text(encoding="utf-8") if path.exists() else ""

    # ── Prompts ───────────────────────────────────────────────────────────────

    def save_prompt(self, task_id: str, prompt: str) -> Path:
        safe_id = _validate_id(task_id, "task_id")
        path = self.root / "prompts" / f"task_{safe_id}.txt"
        path.write_text(prompt, encoding="utf-8")
        return path

    def load_prompt(self, task_id: str) -> str:
        safe_id = _validate_id(task_id, "task_id")
        path = self.root / "prompts" / f"task_{safe_id}.txt"
        return path.read_text(encoding="utf-8") if path.exists() else ""

    # ── Class-level registry ──────────────────────────────────────────────────

    @staticmethod
    def list_projects() -> List[dict]:
        """Return summary dicts for all projects on disk."""
        projects = []
        if not PM_ROOT.exists():
            return projects
        for d in sorted(PM_ROOT.iterdir()):
            if d.is_dir():
                p = _read(d / "project.json", {})
                if p.get("name"):
                    projects.append({
                        "id":         d.name,
                        "name":       p.get("name", d.name),
                        "status":     p.get("status", "UNKNOWN"),
                        "phase":      p.get("current_phase", ""),
                        "updated_at": p.get("updated_at", ""),
                    })
        return projects

    @staticmethod
    def create_project(name: str, goal: str) -> "PMStore":
        project_id = _slug(name) + "-" + datetime.now().strftime("%Y%m%d%H%M%S")
        store = PMStore(project_id)
        store.save_project({
            "id":             project_id,
            "name":           name,
            "goal":           goal,
            "status":         "REQUIREMENTS",
            "current_phase":  "PHASE_0",
            "phases":         [],
            "requirements":   {},
            "specification":  {},
            "architecture":   {},
            "environment":    {},
            "created_at":     _now(),
            "updated_at":     _now(),
            "progress_pct":   0,
            "open_bugs":      0,
            "decisions":      [],
        })
        return store

    @staticmethod
    def find_project(name_or_id: str) -> Optional["PMStore"]:
        """Find a project by name (case-insensitive) or exact ID."""
        if not PM_ROOT.exists():
            return None
        for d in PM_ROOT.iterdir():
            if d.is_dir():
                if d.name == name_or_id:
                    return PMStore(d.name)
                p = _read(d / "project.json", {})
                if p.get("name", "").lower() == name_or_id.lower():
                    return PMStore(d.name)
        return None
