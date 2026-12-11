"""
core/pm/workspace_isolator.py — Safe isolated workspaces for parallel workers
and conflict-checked integration into the target workspace.
"""
from __future__ import annotations

import shutil
import tempfile
from pathlib import Path
from typing import Any, Dict, List, Optional, Tuple


def _copy_workspace(src: Path, dst: Path) -> None:
    """Copy `src` into `dst`, skipping VCS/cache/dependency directories."""
    ignore = shutil.ignore_patterns(".git", "__pycache__", "node_modules", ".venv", "*.pyc")
    if dst.exists():
        shutil.rmtree(dst, ignore_errors=True)
    if src.is_dir():
        shutil.copytree(src, dst, ignore=ignore, dirs_exist_ok=True)
    else:
        dst.mkdir(parents=True, exist_ok=True)


class WorkspaceIsolator:
    """Provisions isolated worker directories and integrates changes safely."""

    def __init__(self, base_workdir: str | Path):
        self.base_workdir = Path(base_workdir).resolve()
        self.base_workdir.mkdir(parents=True, exist_ok=True)
        self._temp_dir = Path(tempfile.mkdtemp(prefix="jarvis_parallel_ws_"))

    def provision(self, worker_id: str) -> Path:
        """Create a fresh isolated copy of `base_workdir` for `worker_id`."""
        worker_ws = self._temp_dir / worker_id
        _copy_workspace(self.base_workdir, worker_ws)
        return worker_ws

    def cleanup(self) -> None:
        """Remove temporary isolated worker directories."""
        shutil.rmtree(self._temp_dir, ignore_errors=True)

    def detect_conflicts(
        self,
        worker_outputs: List[Dict[str, Any]],
    ) -> Tuple[List[str], Dict[str, Tuple[str, Path]]]:
        """Validate changed files across workers and detect overlaps or ownership violations.

        Returns `(conflicts, file_source_map)` where `file_source_map` maps
        `rel_path -> (worker_id, worker_workspace_path)`.
        """
        conflicts: List[str] = []
        seen: Dict[str, Tuple[str, Path]] = {}

        for wo in worker_outputs:
            wid = str(wo.get("worker_id") or "")
            ws = Path(wo["workspace"])
            owned = set(wo.get("owned_files") or [])
            changed = list(wo.get("files_changed") or [])

            for raw_rel in changed:
                rel = str(raw_rel).replace("\\", "/").lstrip("./")
                if owned and rel not in owned:
                    conflicts.append(
                        f"Ownership violation: '{wid}' modified '{rel}' outside owned_files {sorted(owned)}."
                    )
                    continue
                if rel in seen:
                    prev_wid, _ = seen[rel]
                    if prev_wid != wid:
                        conflicts.append(
                            f"Integration conflict: '{rel}' modified by both '{prev_wid}' and '{wid}'."
                        )
                        continue
                seen[rel] = (wid, ws)

        return conflicts, seen

    def integrate(self, worker_outputs: List[Dict[str, Any]]) -> Dict[str, Any]:
        """Integrate conflict-free worker changes into `base_workdir`."""
        conflicts, file_map = self.detect_conflicts(worker_outputs)
        if conflicts:
            return {
                "ok": False,
                "conflicts": conflicts,
                "integrated_files": [],
            }

        integrated: List[str] = []
        for rel, (_, worker_ws) in sorted(file_map.items()):
            src = worker_ws / rel
            dst = self.base_workdir / rel
            # Prevent path traversal outside base_workdir
            dst_resolved = dst.resolve()
            if self.base_workdir not in dst_resolved.parents and dst_resolved != self.base_workdir:
                conflicts.append(f"Unsafe target path rejected during integration: {rel}")
                return {"ok": False, "conflicts": conflicts, "integrated_files": []}
            if src.exists() and src.is_file():
                dst.parent.mkdir(parents=True, exist_ok=True)
                shutil.copy2(src, dst)
                integrated.append(rel)

        return {
            "ok": True,
            "conflicts": [],
            "integrated_files": integrated,
        }
