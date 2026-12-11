"""
core/screen_intelligence/project_bridge.py — Screen-to-Project Intelligence.

When an IDE, editor, or coding assistant is visible on screen:
  - Identifies application and visible project name
  - Verifies against actual filesystem paths / PMStore (read-only)
  - Never invents files, projects, or completion status
  - Never silently switches workspaces
"""
from __future__ import annotations

import re
from pathlib import Path
from typing import Any, Dict, List, Optional

from core.pm.store import PMStore
from core.screen_intelligence.contracts import OCRBox, PerceptionSnapshot

_IDE_KEYWORDS = ("antigravity", "code", "vscode", "cursor", "pycharm", "intellij", "windsurf", "terminal", "powershell")


class ScreenProjectBridge:
    """Links visible screen project clues to verified filesystem / PMStore evidence."""

    def __init__(self, search_roots: Optional[List[Path]] = None):
        if search_roots is not None:
            self.search_roots = [Path(r) for r in search_roots]
        else:
            self.search_roots = [
                Path(__file__).resolve().parent.parent.parent,
                Path(__file__).resolve().parent.parent.parent.parent,
            ]

    @staticmethod
    def is_ide_or_dev_app(snapshot: PerceptionSnapshot, vision_data: Dict[str, Any]) -> bool:
        hay = " ".join([
            snapshot.active_process or "",
            snapshot.active_window_title or "",
            str(vision_data.get("application") or ""),
        ]).lower()
        return any(k in hay for k in _IDE_KEYWORDS)

    @staticmethod
    def extract_project_name(
        snapshot: PerceptionSnapshot,
        ocr_boxes: List[OCRBox],
        vision_data: Dict[str, Any],
    ) -> str:
        vis_proj = str(vision_data.get("visible_project") or "").strip()
        if vis_proj:
            return vis_proj

        # Check window title patterns like "file.py - ProjectName - Visual Studio Code"
        title = (snapshot.active_window_title or "").strip()
        if " - " in title:
            parts = [p.strip() for p in title.split(" - ") if p.strip()]
            if len(parts) >= 2:
                # Middle or first non-app segment
                for p in reversed(parts[:-1]):
                    if len(p) <= 60 and not p.endswith(".py"):
                        return p

        # Check OCR path hints
        for box in ocr_boxes:
            if box.role_hint == "path":
                m = re.search(r"[\\/]([\w\-\s]+)[\\/]?$", box.text)
                if m:
                    return m.group(1).strip()
        return ""

    def inspect_project(
        self,
        snapshot: PerceptionSnapshot,
        ocr_boxes: List[OCRBox],
        vision_data: Dict[str, Any],
        requested_project: str = "",
    ) -> Dict[str, Any]:
        """Inspect filesystem and PMStore for a visible or requested project (read-only)."""
        project_name = requested_project.strip() or self.extract_project_name(snapshot, ocr_boxes, vision_data)
        result: Dict[str, Any] = {
            "is_dev_environment": self.is_ide_or_dev_app(snapshot, vision_data),
            "detected_project_name": project_name,
            "workspace_verified": False,
            "workspace_path": "",
            "top_level_files": [],
            "pm_project": None,
            "verification_notes": [],
        }

        if not project_name:
            result["verification_notes"].append("No project name could be extracted from screen.")
            return result

        # 1. Check PMStore (read-only)
        pm_store = PMStore.find_project(project_name)
        if pm_store is not None:
            proj_data = pm_store.load_project()
            tasks = pm_store.load_tasks()
            bugs = pm_store.load_bugs()
            result["pm_project"] = {
                "id": pm_store.project_id,
                "name": proj_data.get("name"),
                "status": proj_data.get("status"),
                "current_phase": proj_data.get("current_phase"),
                "tasks_total": len(tasks),
                "tasks_completed": sum(1 for t in tasks if t.get("status") == "COMPLETED"),
                "open_bugs": sum(1 for b in bugs if b.get("status") not in ("FIXED", "VERIFIED", "WONT_FIX")),
            }
            result["verification_notes"].append(f"Matched PMStore project '{pm_store.project_id}'.")

        # 2. Check filesystem roots (read-only, never switches workspace)
        target_low = project_name.lower()
        for root in self.search_roots:
            if not root.exists() or not root.is_dir():
                continue
            if root.name.lower() == target_low:
                matched = root
            else:
                matched = None
                try:
                    for child in root.iterdir():
                        if child.is_dir() and child.name.lower() == target_low:
                            matched = child
                            break
                except OSError:
                    continue
            if matched is not None:
                try:
                    entries = sorted(p.name for p in matched.iterdir())[:30]
                except OSError:
                    entries = []
                result["workspace_verified"] = True
                result["workspace_path"] = str(matched)
                result["top_level_files"] = entries
                result["verification_notes"].append(f"Verified workspace directory at {matched}.")
                break

        if not result["workspace_verified"]:
            result["verification_notes"].append(
                f"Could not verify a filesystem directory matching '{project_name}' under known roots."
            )

        return result
