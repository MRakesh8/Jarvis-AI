"""
core/pm/control_center.py — Backend service for the JARVIS Project Control Center.

Bridges UI controls (both PyQt6 overlay and tests) to the real Phase 1–5
project-management backend without duplicating runners, task boards, or stores.
All statuses and feeds are derived strictly from actual persisted/runtime state.
"""
from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List, Optional

import actions.project_manager as pm_action
from core.pm.bug_tracker import BugTracker
from core.pm.checkpoint_manager import CheckpointManager
from core.pm.execution import ExecutionTracker
from core.pm.project_auditor import ProjectAuditor
from core.pm.session import PMSession
from core.pm.store import PMStore

_FRIENDLY_WORKER_STATES = {
    "AVAILABLE": "Idle",
    "IDLE": "Idle",
    "ASSIGNED": "Assigned",
    "CLAIMED": "Assigned",
    "RUNNING": "Working",
    "VERIFYING": "Testing",
    "COMPLETED": "Completed",
    "FAILED": "Failed",
    "BLOCKED": "Blocked",
    "PAUSED": "Paused",
    "CANCELLED": "Cancelled",
}

_FRIENDLY_TASK_STATES = {
    "PENDING": "Pending",
    "READY": "Ready",
    "ASSIGNED": "In Progress",
    "RUNNING": "In Progress",
    "IN_PROGRESS": "In Progress",
    "VERIFYING": "Testing",
    "COMPLETED": "Completed",
    "FAILED": "Failed",
    "BLOCKED": "Blocked",
    "PAUSED": "Paused",
    "CANCELLED": "Cancelled",
}


class ProjectControlCenterService:
    """Thread-safe facade over Phase 1–5 PM capabilities for UI & controls."""

    @staticmethod
    def list_projects() -> List[Dict[str, Any]]:
        return PMStore.list_projects()

    @staticmethod
    def create_project(name: str, goal: str = "", workspace: str = "") -> Dict[str, Any]:
        clean_name = str(name or "").strip()
        if not clean_name:
            raise ValueError("Project name is required.")
        clean_goal = str(goal or "").strip() or f"Build {clean_name}"
        res = pm_action.project_manager({
            "action": "create",
            "name": clean_name,
            "goal": clean_goal,
        })
        store = PMStore.find_project(clean_name)
        if store is not None and workspace:
            ws = Path(workspace).resolve()
            if not ws.exists() or not ws.is_dir():
                raise ValueError(f"Workspace does not exist: {workspace}")
            store.update_project(workspace=str(ws))
        return {
            "ok": store is not None,
            "project_id": store.project_id if store else "",
            "message": res,
        }

    @staticmethod
    def set_workspace(project_id: str, workspace: str) -> Dict[str, Any]:
        """Validate and persist the selected workspace path for `project_id`."""
        store = PMStore.find_project(project_id)
        if store is None:
            raise ValueError(f"Project not found: {project_id}")
        raw = str(workspace or "").strip()
        if not raw:
            raise ValueError("Workspace path cannot be empty.")
        ws = Path(raw).resolve()
        if not ws.exists() or not ws.is_dir():
            raise ValueError(f"Workspace does not exist or is not a directory: {raw}")
        store.update_project(workspace=str(ws))
        CheckpointManager(store).save(workspace=str(ws))
        return {"ok": True, "project_id": store.project_id, "workspace": str(ws)}

    @staticmethod
    def analyze_workspace(project_id: str) -> Dict[str, Any]:
        """Read-only inspection of the project's selected existing workspace."""
        store = PMStore.find_project(project_id)
        if store is None:
            raise ValueError(f"Project not found: {project_id}")
        proj = store.load_project()
        ws_raw = str(proj.get("workspace") or "").strip()
        if not ws_raw:
            raise ValueError("No workspace selected for this project.")
        ws = Path(ws_raw).resolve()
        if not ws.exists() or not ws.is_dir():
            raise ValueError(f"Selected workspace does not exist: {ws_raw}")

        readme_preview = ""
        src_files: List[str] = []
        test_files: List[str] = []
        other_files: List[str] = []

        for p in sorted(ws.rglob("*")):
            if not p.is_file():
                continue
            rel = str(p.relative_to(ws)).replace("\\", "/")
            if any(part.startswith(".") or part == "__pycache__" or part == "node_modules" for part in p.relative_to(ws).parts):
                continue
            low = rel.lower()
            if low.startswith("readme"):
                if not readme_preview:
                    try:
                        readme_preview = p.read_text(encoding="utf-8", errors="replace")[:1000]
                    except Exception:
                        pass
                other_files.append(rel)
            elif "test" in low and p.suffix == ".py":
                test_files.append(rel)
            elif p.suffix in (".py", ".js", ".ts", ".jsx", ".tsx", ".json", ".toml", ".yaml", ".yml"):
                src_files.append(rel)
            else:
                other_files.append(rel)

        return {
            "workspace": str(ws),
            "readme_preview": readme_preview,
            "source_files": src_files,
            "test_files": test_files,
            "other_files": other_files,
            "total_files": len(src_files) + len(test_files) + len(other_files),
        }

    @staticmethod
    def _active_parallel(project_id: str):
        with pm_action._RUNNER_LOCK:
            return pm_action._PARALLEL_RUNNERS.get(project_id)

    @staticmethod
    def _active_seq(project_id: str):
        with pm_action._RUNNER_LOCK:
            return pm_action._RUNNERS.get(project_id)

    def _derive_orchestrator_state(self, cp: dict, parallel_runner) -> str:
        status = str(cp.get("status") or "IDLE").upper()
        if parallel_runner is not None:
            integ = parallel_runner.view_integration_progress().get("status", "IDLE")
            if integ == "INTEGRATING":
                return "Integrating results"
            if parallel_runner.is_running():
                return "Monitoring workers"
        if status == "RUNNING":
            ts = str(cp.get("task_status") or "").upper()
            if ts == "VERIFYING":
                return "Testing"
            return "Assigning tasks" if not cp.get("current_task") else "Monitoring workers"
        if status == "PAUSED":
            return "Paused"
        if status == "BLOCKED":
            return "Blocked"
        if status == "NEEDS_APPROVAL":
            return "Waiting for approval"
        if status == "CANCELLED":
            return "Cancelled"
        if status == "COMPLETED":
            return "Completed"
        if status == "FAILED":
            return "Failed"
        return "Idle"

    def _build_task_board(self, store: PMStore, cp: dict, parallel_runner) -> List[Dict[str, Any]]:
        if parallel_runner is not None:
            board = parallel_runner.view_task_board()
            if board:
                out = []
                for e in board:
                    st = str(e.get("status") or "PENDING").upper()
                    out.append({
                        "task_key": e.get("task_key", ""),
                        "phase_id": e.get("phase_id", ""),
                        "title": e.get("title", ""),
                        "description": e.get("description", ""),
                        "status": _FRIENDLY_TASK_STATES.get(st, st.title()),
                        "raw_status": st,
                        "dependencies": list(e.get("dependencies") or []),
                        "assigned_worker": e.get("owner_agent") or "Unassigned",
                        "owned_files": list(e.get("owned_files") or []),
                        "attempt": int(e.get("attempt") or 0),
                        "error": e.get("error", ""),
                    })
                return out

        project = store.load_project()
        phases = project.get("phases") or []
        completed = set(cp.get("completed_tasks") or [])
        blocked = set(cp.get("blocked_tasks") or [])
        failed = set(cp.get("failed_tasks") or [])
        in_prog = set(cp.get("in_progress_tasks") or [])

        board_out: List[Dict[str, Any]] = []
        completed_ids = set(completed)
        for p in phases:
            pid = p.get("id", "")
            for idx, rt in enumerate(p.get("tasks") or [p.get("objective") or f"Execute {pid}"]):
                key = f"{pid}:{idx}"
                tid = rt.get("id", key) if isinstance(rt, dict) else key
                if key in completed:
                    completed_ids.add(tid)

        for p in phases:
            pid = p.get("id", "")
            raw_tasks = p.get("tasks") or [p.get("objective") or f"Execute {pid}"]
            for idx, rt in enumerate(raw_tasks):
                key = f"{pid}:{idx}"
                if isinstance(rt, dict):
                    title = str(rt.get("name") or f"Task {idx + 1}")
                    desc = str(rt.get("description") or title)
                    deps = list(rt.get("depends_on") or rt.get("dependencies") or [])
                    owned = list(rt.get("owned_files") or rt.get("files_to_create") or [])
                else:
                    title = str(rt)
                    desc = str(rt)
                    deps = []
                    owned = []

                if key in completed:
                    st = "Completed"
                elif key in blocked:
                    st = "Blocked"
                elif key in failed:
                    st = "Failed"
                elif key in in_prog:
                    st = "In Progress"
                elif all(d in completed_ids for d in deps):
                    st = "Ready"
                else:
                    st = "Pending"

                board_out.append({
                    "task_key": key,
                    "phase_id": pid,
                    "title": title,
                    "description": desc,
                    "status": st,
                    "raw_status": st.upper().replace(" ", "_"),
                    "dependencies": deps,
                    "assigned_worker": "Master" if key in in_prog else "Unassigned",
                    "owned_files": owned,
                    "attempt": 0,
                    "error": "",
                })
        return board_out

    def _build_activity_feed(self, store: PMStore, cp: dict) -> List[str]:
        feed: List[str] = []
        proj = store.load_project()
        if proj.get("created_at"):
            feed.append(f"[{proj['created_at']}] Project '{proj.get('name', store.project_id)}' created.")
        if proj.get("specification"):
            feed.append("Project specification generated.")
        if proj.get("phases"):
            feed.append(f"Roadmap ready with {len(proj['phases'])} phase(s).")

        for t in store.load_tasks():
            name = t.get("name") or t.get("id")
            st = t.get("status", "PENDING")
            if t.get("start_time"):
                feed.append(f"[{t['start_time']}] Started work on '{name}'.")
            if t.get("files_changed"):
                feed.append(f"Changed files for '{name}': {', '.join(t['files_changed'])}.")
            if st == "COMPLETED" and t.get("completion_time"):
                feed.append(f"[{t['completion_time']}] Completed '{name}' ({t.get('verification_evidence') or 'verified'}).")
            elif st in ("FAILED", "BLOCKED"):
                feed.append(f"Problem on '{name}': {t.get('result') or st}.")

        for b in store.load_bugs():
            feed.append(f"Problem logged ({b.get('id')}): {b.get('title')} [{b.get('status')}].")

        for r in cp.get("recovery_log") or []:
            feed.append(f"[{r.get('timestamp', '')}] Recovered interrupted run safely.")

        if cp.get("last_checkpoint"):
            feed.append(f"[{cp['last_checkpoint']}] Checkpoint saved ({cp.get('status', 'IDLE')}).")

        return feed[-50:]

    def get_snapshot(self, project_id: str) -> Dict[str, Any]:
        """Return a complete UI-ready snapshot from actual backend state."""
        store = PMStore.find_project(project_id)
        if store is None:
            raise ValueError(f"Project not found: {project_id}")

        session = PMSession(store)
        summary = session.project_summary()
        cp_mgr = CheckpointManager(store)
        cp = cp_mgr.load()
        bugs = store.load_bugs()
        bug_sum = BugTracker(store).summary()
        tasks = store.load_tasks()
        par = self._active_parallel(store.project_id)

        # Workers
        workers: Dict[str, Dict[str, Any]] = {}
        if par is not None:
            for wid in ("worker-a", "worker-b"):
                w = par.view_worker(wid) or {}
                raw_st = str(w.get("state") or "AVAILABLE").upper()
                workers[wid] = {
                    "worker_id": wid,
                    "status": _FRIENDLY_WORKER_STATES.get(raw_st, raw_st.title()),
                    "raw_state": raw_st,
                    "current_task": w.get("current_task") or "None",
                    "attempt": int(w.get("attempt") or 0),
                    "files": list(w.get("owned_files") or []),
                    "latest_result": w.get("latest_output") or "",
                    "latest_error": w.get("latest_error") or "",
                }
        else:
            p_workers = (cp.get("parallel_state") or {}).get("workers") or {}
            for wid in ("worker-a", "worker-b"):
                w = p_workers.get(wid) or {}
                raw_st = str(w.get("state") or "AVAILABLE").upper()
                workers[wid] = {
                    "worker_id": wid,
                    "status": _FRIENDLY_WORKER_STATES.get(raw_st, raw_st.title()),
                    "raw_state": raw_st,
                    "current_task": w.get("current_task") or "None",
                    "attempt": int(w.get("attempt") or 0),
                    "files": list(w.get("owned_files") or []),
                    "latest_result": w.get("latest_output") or "",
                    "latest_error": w.get("latest_error") or "",
                }

        board = self._build_task_board(store, cp, par)
        total_tasks = len(board)
        done_tasks = sum(1 for t in board if t["status"] == "Completed")
        pct = int((done_tasks / total_tasks) * 100) if total_tasks > 0 else summary.get("progress_pct", 0)

        changed_files = list(cp.get("changed_files") or [])
        if not changed_files:
            for t in tasks:
                changed_files.extend(t.get("files_changed") or [])
            changed_files = sorted(set(changed_files))

        final_report_path = store.root / "reports" / "phase_FINAL.md"
        final_report = final_report_path.read_text(encoding="utf-8") if final_report_path.exists() else ""

        proj_data = store.load_project()
        ws_path = str(proj_data.get("workspace") or cp.get("workspace") or "").strip()
        if not ws_path:
            ws_status = "Not selected"
            ws_valid = False
        elif Path(ws_path).is_dir():
            ws_status = "Valid"
            ws_valid = True
            ws_path = str(Path(ws_path).resolve())
        else:
            ws_status = "Missing"
            ws_valid = False

        return {
            "project": {
                "id": store.project_id,
                "name": summary.get("name", store.project_id),
                "goal": summary.get("goal", ""),
                "status": summary.get("status", "IDEA"),
                "current_phase": cp.get("current_phase") or summary.get("current_phase", ""),
                "progress_pct": pct,
                "completed_count": done_tasks,
                "total_count": total_tasks,
            },
            "workspace": {
                "path": ws_path,
                "valid": ws_valid,
                "status": ws_status,
            },
            "orchestrator_state": self._derive_orchestrator_state(cp, par),
            "workers": workers,
            "task_board": board,
            "activity_feed": self._build_activity_feed(store, cp),
            "changed_files": changed_files,
            "verification_result": cp.get("verification_result") or {},
            "bugs": bugs,
            "bug_summary": bug_sum,
            "final_report": final_report,
            "pending_approval": cp.get("pending_approval"),
            "advanced_details": {
                "run_id": cp.get("run_id", ""),
                "runner_status": cp.get("status", "IDLE"),
                "executor_name": cp.get("executor_name", ""),
                "retry_count": int(cp.get("retry_count") or 0),
                "last_checkpoint": cp.get("last_checkpoint", ""),
                "conflicts": (par.view_conflicts() if par else (cp.get("parallel_state") or {}).get("conflicts", [])),
                "integration": (par.view_integration_progress() if par else (cp.get("parallel_state") or {}).get("integration_status", {})),
                "checkpoint": cp,
            },
        }

    # ── Controls ──────────────────────────────────────────────────────────────

    def start_work(
        self,
        project_id: str,
        *,
        workdir: Optional[str] = None,
        parallel: bool = True,
        use_live_executor: bool = False,
        executor_name: str = "",
        verify_cmd: Optional[list] = None,
        approval_granted: bool = False,
        sync: bool = False,
        player=None,
    ) -> str:
        store = PMStore.find_project(project_id)
        if store is None:
            return f"Sir, project '{project_id}' was not found."
        effective_ws = str(workdir or store.load_project().get("workspace") or "").strip()
        if workdir is not None:
            if not effective_ws:
                return "Sir, workspace path cannot be empty."
            ws_path = Path(effective_ws).resolve()
            if not ws_path.exists() or not ws_path.is_dir():
                return f"Sir, workspace does not exist: {effective_ws}"
            store.update_project(workspace=str(ws_path))
            effective_ws = str(ws_path)

        params: Dict[str, Any] = {
            "action": "run_parallel" if (parallel and effective_ws) else "run_project",
            "project": project_id,
            "approval_granted": approval_granted,
            "sync": sync,
        }
        if effective_ws:
            params["workdir"] = effective_ws
        if use_live_executor:
            params["use_live_executor"] = True
        if executor_name:
            params["executor_name"] = executor_name
        if verify_cmd:
            params["verify_cmd"] = verify_cmd
        return pm_action.project_manager(params, player=player)

    def pause(self, project_id: str, *, player=None) -> str:
        par = self._active_parallel(project_id)
        if par is not None:
            st = par.pause()
            return f"Paused parallel execution for {project_id} ({st.get('status')})."
        return pm_action.project_manager({"action": "pause_run", "project": project_id}, player=player)

    def resume(self, project_id: str, *, player=None) -> str:
        par = self._active_parallel(project_id)
        if par is not None:
            st = par.resume()
            return f"Resumed parallel execution for {project_id} ({st.get('status')})."
        return pm_action.project_manager({"action": "resume_run", "project": project_id}, player=player)

    def stop_after_current_task(self, project_id: str, *, player=None) -> str:
        par = self._active_parallel(project_id)
        if par is not None:
            par.stop_after_current_task()
            return f"Scheduled clean stop after current task for {project_id}."
        return pm_action.project_manager({"action": "stop_after_task", "project": project_id}, player=player)

    def cancel(self, project_id: str, *, player=None) -> str:
        par = self._active_parallel(project_id)
        if par is not None:
            st = par.cancel()
            return f"Cancelled parallel execution for {project_id} ({st.get('status')})."
        return pm_action.project_manager({"action": "cancel_run", "project": project_id}, player=player)

    def recover(self, project_id: str, *, player=None) -> str:
        par = self._active_parallel(project_id)
        if par is not None:
            st = par.recover()
            return f"Recovered parallel checkpoint for {project_id} ({st.get('status')})."
        return pm_action.project_manager({"action": "recover_run", "project": project_id}, player=player)

    def run_audit(self, project_id: str, *, workdir: Optional[str] = None, player=None) -> str:
        params: Dict[str, Any] = {"action": "audit_project", "project": project_id}
        if workdir:
            params["workdir"] = workdir
        return pm_action.project_manager(params, player=player)
