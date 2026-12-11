"""
core/pm/parallel_runner.py — Phase 5 Safe Two-Worker Parallel Autonomous Execution.

Coordinates up to TWO independent worker agents (worker-a, worker-b):
  - Enforces max_workers <= 2
  - Dependency-aware parallel scheduling via SharedTaskBoard
  - Isolated per-worker workspaces via WorkspaceIsolator (never shares mutable workspace)
  - Strict file-ownership & conflict detection before integration
  - Falls back to sequential execution whenever independence/isolation cannot be proven
  - Rate-limit/quota detection without account rotation or policy bypass
  - Post-integration verification, regression testing, and final audit
"""
from __future__ import annotations

import threading
import time
import uuid
from concurrent.futures import ThreadPoolExecutor, as_completed
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from core.pm.autonomous_runner import TaskSelector
from core.pm.bug_fix_loop import BugFixLoop, _fingerprint_error
from core.pm.checkpoint_manager import CheckpointManager
from core.pm.execution import ExecutionTracker
from core.pm.multi_agent import SharedTaskBoard, TaskBoardEntry, WorkerStatus
from core.pm.progress_monitor import ProgressMonitor
from core.pm.project_auditor import ProjectAuditor
from core.pm.reporter import PhaseReporter
from core.pm.session import PMSession
from core.pm.store import PMStore, _now
from core.pm.task_executor import TaskExecutor, TaskPromptBuilder, check_human_approval
from core.pm.verification_engine import VerificationEngine
from core.pm.workspace_isolator import WorkspaceIsolator

MAX_WORKERS_CAP = 2
_RATE_LIMIT_MARKERS = ("429", "rate limit", "rate_limit", "quota", "resource_exhausted")


def _is_rate_limit_error(err: str) -> bool:
    low = (err or "").lower()
    return any(m in low for m in _RATE_LIMIT_MARKERS)


class ParallelOrchestrator:
    """Safe two-worker parallel autonomous project orchestrator."""

    def __init__(
        self,
        store: PMStore,
        *,
        workdir: str | Path,
        executor_fn: Optional[Callable[[str, dict], dict]] = None,
        verify_cmd: Optional[List[str]] = None,
        regression_cmd: Optional[List[str]] = None,
        use_dev_agent: bool = False,
        max_workers: int = 2,
        max_task_attempts: int = 3,
        max_fix_attempts: int = 3,
        task_timeout_sec: int = 120,
        continue_on_independent: bool = True,
        on_progress: Optional[Callable[[Dict[str, Any]], None]] = None,
        player=None,
    ):
        self.store = store
        self.base_workdir = Path(workdir).resolve()
        if not self.base_workdir.exists() or not self.base_workdir.is_dir():
            raise ValueError(f"Workspace does not exist or is not a directory: {self.base_workdir}")
        self.executor_fn = executor_fn
        self.use_dev_agent = use_dev_agent
        self.max_workers = max(1, min(MAX_WORKERS_CAP, int(max_workers)))
        self.max_task_attempts = max(1, int(max_task_attempts))
        self.max_fix_attempts = max(1, int(max_fix_attempts))
        self.task_timeout_sec = max(5, int(task_timeout_sec))
        self.continue_on_independent = bool(continue_on_independent)

        self.session = PMSession(store)
        self.tracker = ExecutionTracker(store)
        self.reporter = PhaseReporter(store)
        self.checkpoint = CheckpointManager(store)
        self.selector = TaskSelector(store, self.checkpoint)
        self.prompt_builder = TaskPromptBuilder(store)
        self.verifier = VerificationEngine(
            workdir=str(self.base_workdir),
            default_verify_cmd=verify_cmd,
            regression_cmd=regression_cmd,
            timeout_sec=self.task_timeout_sec,
        )
        self.monitor = ProgressMonitor(store, self.checkpoint, player=player, on_progress=on_progress)

        self.board = SharedTaskBoard()
        self._workers: Dict[str, WorkerStatus] = {
            "worker-a": WorkerStatus(worker_id="worker-a", state="AVAILABLE"),
            "worker-b": WorkerStatus(worker_id="worker-b", state="AVAILABLE"),
        }
        self._conflicts: List[str] = []
        self._integration_status: Dict[str, Any] = {"status": "IDLE", "integrated_files": [], "conflicts": []}

        self._lock = threading.RLock()
        self._pause_event = threading.Event()
        self._pause_event.set()
        self._cancel_event = threading.Event()
        self._stop_after_task_event = threading.Event()
        self._thread: Optional[threading.Thread] = None

    # ── Control & Inspection ──────────────────────────────────────────────────

    def pause(self) -> Dict[str, Any]:
        self._pause_event.clear()
        with self._lock:
            for w in self._workers.values():
                if w.state == "RUNNING":
                    w.state = "PAUSED"
        st = self._save_parallel_checkpoint(status="PAUSED")
        self.monitor.log("Parallel execution paused.")
        return st

    def resume(self) -> Dict[str, Any]:
        self._pause_event.set()
        with self._lock:
            for w in self._workers.values():
                if w.state == "PAUSED":
                    w.state = "AVAILABLE"
        st = self._save_parallel_checkpoint(status="RUNNING", pending_approval=None)
        self.monitor.log("Parallel execution resumed.")
        return st

    def cancel(self) -> Dict[str, Any]:
        self._cancel_event.set()
        self._pause_event.set()
        with self._lock:
            for w in self._workers.values():
                if w.state in ("ASSIGNED", "RUNNING", "VERIFYING", "PAUSED"):
                    w.state = "CANCELLED"
        st = self._save_parallel_checkpoint(status="CANCELLED", in_progress_tasks=[])
        self.monitor.log("Parallel execution cancelled safely.")
        return st

    def stop_after_current_task(self) -> Dict[str, Any]:
        self._stop_after_task_event.set()
        return self._save_parallel_checkpoint(stop_after_task=True)

    def recover(self) -> Dict[str, Any]:
        st = self.checkpoint.recover()
        with self._lock:
            for w in self._workers.values():
                if w.state in ("RUNNING", "ASSIGNED", "VERIFYING"):
                    w.state = "AVAILABLE"
        return st

    def view_worker(self, worker_id: str) -> Optional[Dict[str, Any]]:
        with self._lock:
            w = self._workers.get(worker_id)
            return w.to_dict() if w else None

    def view_task_board(self) -> List[Dict[str, Any]]:
        return self.board.snapshot()

    def view_conflicts(self) -> List[str]:
        with self._lock:
            return list(self._conflicts)

    def view_integration_progress(self) -> Dict[str, Any]:
        with self._lock:
            return dict(self._integration_status)

    def is_running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def _save_parallel_checkpoint(self, **updates: Any) -> Dict[str, Any]:
        with self._lock:
            parallel_meta = {
                "workers": {wid: w.to_dict() for wid, w in self._workers.items()},
                "task_board": self.board.snapshot(),
                "integration_status": dict(self._integration_status),
                "conflicts": list(self._conflicts),
            }
            updates["parallel_state"] = parallel_meta
            updates.setdefault("workspace", str(self.base_workdir))
            return self.checkpoint.save(**updates)

    def _wait_if_paused(self) -> bool:
        while not self._pause_event.is_set():
            if self._cancel_event.is_set():
                return True
            time.sleep(0.05)
        return self._cancel_event.is_set()

    # ── Task Graph Preparation ────────────────────────────────────────────────

    def _init_board(self) -> Dict[str, Dict[str, Any]]:
        """Populate SharedTaskBoard from project roadmap, honoring existing checkpoint."""
        self.board = SharedTaskBoard()
        project = self.store.load_project()
        phases = project.get("phases") or []
        cp = self.checkpoint.load()
        completed = set(cp.get("completed_tasks") or [])
        blocked = set(cp.get("blocked_tasks") or [])

        # Map task IDs & phase dependencies so task-level dependencies work across phases
        task_meta: Dict[str, Dict[str, Any]] = {}
        phase_last_keys: Dict[str, List[str]] = {}

        for p in phases:
            pid = p.get("id", "")
            p_deps = list(p.get("dependencies") or [])
            raw_tasks = p.get("tasks") or [p.get("objective") or f"Execute {pid}"]
            keys_in_phase: List[str] = []

            for idx, rt in enumerate(raw_tasks):
                norm = self.selector._normalize_task(pid, idx, rt)
                key = norm["key"]
                keys_in_phase.append(key)

                raw_dict = rt if isinstance(rt, dict) else {}
                owned = list(
                    raw_dict.get("owned_files")
                    or norm.get("files_to_create")
                    or norm.get("files_to_modify")
                    or []
                )
                owned = [str(f).replace("\\", "/").lstrip("./") for f in owned]

                deps: List[str] = []
                for d in norm["dependencies"]:
                    # Resolve either task ID or task key
                    deps.append(d)
                for pd in p_deps:
                    deps.extend(phase_last_keys.get(pd, []))

                norm["owned_files"] = owned
                norm["resolved_deps"] = list(dict.fromkeys(deps))
                task_meta[key] = norm

            phase_last_keys[pid] = keys_in_phase

        # Resolve any task ID dependencies to task keys
        id_to_key = {m["id"]: k for k, m in task_meta.items()}
        for key, norm in task_meta.items():
            resolved = [id_to_key.get(d, d) for d in norm["resolved_deps"]]
            status = "COMPLETED" if key in completed else ("BLOCKED" if key in blocked else "PENDING")
            self.board.register(
                TaskBoardEntry(
                    task_key=key,
                    phase_id=norm["phase_id"],
                    title=norm["name"],
                    project_id=self.store.project_id,
                    description=norm["description"],
                    dependencies=resolved,
                    owned_files=norm["owned_files"],
                    status=status,
                )
            )
        return task_meta

    # ── Worker Execution ──────────────────────────────────────────────────────

    def _run_worker(
        self,
        worker_id: str,
        entry: TaskBoardEntry,
        task_meta: Dict[str, Any],
        worker_ws: Path,
        *,
        approval_granted: bool,
    ) -> Dict[str, Any]:
        task_key = entry.task_key
        phase_id = entry.phase_id
        task_name = entry.title

        def _set_worker(state: str, **kw: Any) -> None:
            with self._lock:
                w = self._workers[worker_id]
                w.state = state
                w.current_task = task_key
                w.workspace_path = str(worker_ws)
                w.owned_files = list(entry.owned_files)
                for k, v in kw.items():
                    if hasattr(w, k):
                        setattr(w, k, v)

        if not approval_granted:
            reason = check_human_approval(task_meta["raw"])
            if reason:
                _set_worker("BLOCKED", latest_error=reason)
                self.board.update_entry(task_key, status="BLOCKED", error=reason)
                return {"status": "NEEDS_APPROVAL", "worker_id": worker_id, "task_key": task_key, "reason": reason}

        prompt = self.prompt_builder.build(
            phase_id,
            task_name,
            task_meta["description"],
            requirements=task_meta["requirements"],
            acceptance=task_meta["acceptance"],
            testing=task_meta["testing"],
            files_to_create=task_meta["files_to_create"],
            files_to_modify=task_meta["files_to_modify"],
        )
        task_rec = self.tracker.create_task(
            phase_id,
            task_meta["description"],
            name=task_name,
            prompt=prompt,
        )
        tid = task_rec["id"]
        self.tracker.start_task(tid)

        w_exec = TaskExecutor(
            self.store,
            executor_fn=self.executor_fn,
            workdir=str(worker_ws),
            use_dev_agent=self.use_dev_agent,
            timeout_sec=self.task_timeout_sec,
        )
        w_verify = VerificationEngine(
            workdir=str(worker_ws),
            default_verify_cmd=task_meta.get("verify_cmd") or self.verifier.default_verify_cmd,
            regression_cmd=self.verifier.regression_cmd,
            timeout_sec=self.task_timeout_sec,
        )
        w_bugs = BugFixLoop(
            self.store,
            w_exec,
            w_verify,
            max_fix_attempts=self.max_fix_attempts,
        )

        files_changed_all: List[str] = []
        bugs_all: List[str] = []
        lessons_all: List[str] = []
        last_error = ""
        last_err_fp = ""
        repeated_errs = 0
        last_verify: Dict[str, Any] = {"ran": False, "passed": False, "output": "Not run"}

        for attempt in range(1, self.max_task_attempts + 1):
            if self._wait_if_paused():
                _set_worker("CANCELLED")
                self.board.update_entry(task_key, status="CANCELLED", error="Cancelled by user")
                self.tracker.block_task(tid, "Cancelled by user")
                return {"status": "CANCELLED", "worker_id": worker_id, "task_key": task_key}

            _set_worker("RUNNING", attempt=attempt)
            self.board.update_entry(task_key, status="RUNNING", attempt=attempt, executor=worker_id)
            self.monitor.log(f"[{worker_id}] Running '{task_name}' (attempt {attempt}/{self.max_task_attempts})")

            exec_res = w_exec.execute(
                f"{worker_id}:{task_key}",
                prompt,
                {
                    "phase_id": phase_id,
                    "task_id": tid,
                    "task_key": task_key,
                    "task_name": task_name,
                    "worker_id": worker_id,
                    "workdir": str(worker_ws),
                    "attempt": attempt,
                    "command": task_meta.get("command"),
                    "player": self.monitor.player,
                },
            )
            files_changed_all = sorted(set(files_changed_all) | set(exec_res.get("files_changed") or []))

            if not exec_res.get("executed", False):
                last_error = exec_res.get("error") or "Executor did not run task."
                if _is_rate_limit_error(last_error):
                    _set_worker("PAUSED", latest_error=last_error)
                    self.board.update_entry(task_key, status="PAUSED", error=last_error)
                    return {"status": "RATE_LIMITED", "worker_id": worker_id, "task_key": task_key, "error": last_error}
                fp = _fingerprint_error(last_error)
                if fp == last_err_fp:
                    repeated_errs += 1
                    if repeated_errs >= 2:
                        last_error = f"Stuck worker task (repeated error): {last_error}"
                        break
                else:
                    last_err_fp = fp
                    repeated_errs = 0
                continue

            _set_worker("VERIFYING", latest_output=exec_res.get("output", "")[:400])
            self.board.update_entry(task_key, status="VERIFYING", output=exec_res.get("output", "")[:2000])

            last_verify = w_verify.verify_task(
                files_changed=files_changed_all,
                verify_cmd=task_meta.get("verify_cmd"),
                acceptance_criteria=task_meta.get("acceptance"),
            )

            if last_verify.get("passed"):
                _set_worker("COMPLETED", latest_error="")
                self.tracker.complete_task(
                    tid,
                    exec_res.get("summary") or "Completed",
                    files_changed=files_changed_all,
                    test_results=last_verify.get("output", ""),
                    bugs=bugs_all,
                    verification_evidence=f"Exit code {last_verify.get('returncode', 0)}",
                )
                self.board.update_entry(
                    task_key,
                    status="COMPLETED",
                    completed_at=_now(),
                    verification_result=last_verify,
                )
                return {
                    "status": "COMPLETED",
                    "worker_id": worker_id,
                    "task_key": task_key,
                    "task_id": tid,
                    "workspace": str(worker_ws),
                    "owned_files": list(entry.owned_files),
                    "files_changed": files_changed_all,
                    "output": exec_res.get("output", ""),
                    "verification": last_verify,
                    "bugs": bugs_all,
                    "lessons": lessons_all,
                }

            fix_outcome = w_bugs.run(
                phase_id=phase_id,
                task_key=f"{worker_id}:{task_key}",
                task_name=task_name,
                initial_verify=last_verify,
                files_changed=files_changed_all,
                verify_cmd=task_meta.get("verify_cmd"),
                acceptance_criteria=task_meta.get("acceptance"),
            )
            files_changed_all = sorted(set(files_changed_all) | set(fix_outcome.get("files_changed") or []))
            bugs_all.extend(fix_outcome.get("bugs") or [])
            lessons_all.extend(fix_outcome.get("lessons") or [])
            last_verify = fix_outcome.get("verification") or last_verify

            if fix_outcome.get("resolved"):
                _set_worker("COMPLETED", latest_error="")
                self.tracker.complete_task(
                    tid,
                    "Completed after bug fix",
                    files_changed=files_changed_all,
                    test_results=last_verify.get("output", ""),
                    bugs=bugs_all,
                    verification_evidence=f"Exit code {last_verify.get('returncode', 0)}",
                )
                self.board.update_entry(
                    task_key,
                    status="COMPLETED",
                    completed_at=_now(),
                    verification_result=last_verify,
                )
                return {
                    "status": "COMPLETED",
                    "worker_id": worker_id,
                    "task_key": task_key,
                    "task_id": tid,
                    "workspace": str(worker_ws),
                    "owned_files": list(entry.owned_files),
                    "files_changed": files_changed_all,
                    "output": exec_res.get("output", ""),
                    "verification": last_verify,
                    "bugs": bugs_all,
                    "lessons": lessons_all,
                }

            last_error = fix_outcome.get("error") or "Worker verification failed."
            if fix_outcome.get("blocked"):
                break

        _set_worker("BLOCKED", latest_error=last_error)
        self.tracker.block_task(tid, last_error)
        self.board.update_entry(task_key, status="BLOCKED", error=last_error, verification_result=last_verify)
        return {
            "status": "BLOCKED",
            "worker_id": worker_id,
            "task_key": task_key,
            "task_id": tid,
            "workspace": str(worker_ws),
            "owned_files": list(entry.owned_files),
            "files_changed": files_changed_all,
            "error": last_error,
            "bugs": bugs_all,
            "verification": last_verify,
        }

    # ── Main Orchestration Loop ───────────────────────────────────────────────

    def run_project(self, *, approval_granted: bool = False) -> Dict[str, Any]:
        """Run the project using up to TWO parallel workers when safe."""
        self._cancel_event.clear()
        self._stop_after_task_event.clear()

        dep_check = self.selector.validate_dependencies()
        if not dep_check["valid"]:
            err = "; ".join(dep_check["cycles"] + dep_check["invalid_refs"])
            self._save_parallel_checkpoint(status="BLOCKED", error=err)
            return {"status": "BLOCKED", "error": err, "dependency_check": dep_check}

        self.recover()
        run_id = uuid.uuid4().hex[:12]
        task_meta = self._init_board()
        self._save_parallel_checkpoint(run_id=run_id, status="RUNNING", stop_after_task=False, error="")

        while True:
            if self._wait_if_paused():
                return {"status": "CANCELLED", "run_id": run_id}

            batch = self.board.select_parallel_pair(max_workers=self.max_workers)
            if not batch:
                if self.selector.has_remaining_work():
                    err = "Dependency deadlock or blocked tasks prevent further progress."
                    self._save_parallel_checkpoint(status="BLOCKED", error=err)
                    return {"status": "BLOCKED", "run_id": run_id, "error": err}
                break

            isolator = WorkspaceIsolator(self.base_workdir)
            worker_ids = ["worker-a", "worker-b"][: len(batch)]
            worker_results: List[Dict[str, Any]] = []

            try:
                with ThreadPoolExecutor(max_workers=len(batch)) as pool:
                    futures = {}
                    for wid, entry in zip(worker_ids, batch):
                        ws = isolator.provision(wid)
                        if not self.board.claim(entry.task_key, wid, workspace_path=str(ws)):
                            continue
                        self.session.advance_phase(entry.phase_id, "IN_PROGRESS")
                        fut = pool.submit(
                            self._run_worker,
                            wid,
                            entry,
                            task_meta[entry.task_key],
                            ws,
                            approval_granted=approval_granted,
                        )
                        futures[fut] = (wid, entry)

                    for fut in as_completed(futures):
                        worker_results.append(fut.result())

                # Process worker outcomes independently
                completed_workers = [r for r in worker_results if r["status"] == "COMPLETED"]
                rate_limited = [r for r in worker_results if r["status"] == "RATE_LIMITED"]
                needs_approval = [r for r in worker_results if r["status"] == "NEEDS_APPROVAL"]
                blocked_workers = [r for r in worker_results if r["status"] == "BLOCKED"]

                # Integrate completed worker changes safely
                if completed_workers:
                    self._integration_status = {"status": "INTEGRATING", "integrated_files": [], "conflicts": []}
                    integ = isolator.integrate(completed_workers)
                    if not integ["ok"]:
                        with self._lock:
                            self._conflicts.extend(integ["conflicts"])
                            self._integration_status = {
                                "status": "CONFLICT",
                                "integrated_files": [],
                                "conflicts": list(integ["conflicts"]),
                            }
                        err = "; ".join(integ["conflicts"])
                        for r in completed_workers:
                            self.board.update_entry(r["task_key"], status="BLOCKED", error=err)
                            self.checkpoint.mark_task_failed(r["task_key"], err, blocked=True)
                        self._save_parallel_checkpoint(status="BLOCKED", error=err)
                        return {"status": "BLOCKED", "run_id": run_id, "conflicts": integ["conflicts"], "error": err}

                    # Run post-integration verification & regression on base_workdir
                    post_ver = self.verifier.verify_task(
                        files_changed=integ["integrated_files"],
                        run_regression=True,
                    )
                    if not post_ver.get("passed", False):
                        err = f"Post-integration verification failed: {post_ver.get('output', '')[:400]}"
                        self._integration_status = {
                            "status": "FAILED",
                            "integrated_files": integ["integrated_files"],
                            "conflicts": [],
                        }
                        for r in completed_workers:
                            self.board.update_entry(r["task_key"], status="BLOCKED", error=err)
                            self.checkpoint.mark_task_failed(
                                r["task_key"], err, blocked=True, verification_result=post_ver
                            )
                        self._save_parallel_checkpoint(status="BLOCKED", error=err)
                        return {"status": "BLOCKED", "run_id": run_id, "error": err, "verification": post_ver}

                    self._integration_status = {
                        "status": "VERIFIED",
                        "integrated_files": integ["integrated_files"],
                        "conflicts": [],
                    }
                    for r in completed_workers:
                        self.checkpoint.mark_task_completed(
                            r["task_key"],
                            r.get("output", ""),
                            r.get("verification", post_ver),
                            bugs=r.get("bugs"),
                            lessons=r.get("lessons"),
                            changed_files=r.get("files_changed"),
                        )

                for r in blocked_workers:
                    self.checkpoint.mark_task_failed(
                        r["task_key"],
                        r.get("error", "Worker blocked"),
                        blocked=True,
                        verification_result=r.get("verification"),
                        bugs=r.get("bugs"),
                    )

                if needs_approval:
                    ap = needs_approval[0]
                    self._save_parallel_checkpoint(status="NEEDS_APPROVAL", pending_approval=ap)
                    return {"status": "NEEDS_APPROVAL", "run_id": run_id, **ap}

                if rate_limited:
                    rl = rate_limited[0]
                    self._save_parallel_checkpoint(status="PAUSED", error=rl.get("error", "Rate limited"))
                    return {"status": "PAUSED", "run_id": run_id, "reason": "RATE_LIMITED", "error": rl.get("error")}

                if blocked_workers and not self.continue_on_independent:
                    err = blocked_workers[0].get("error", "Worker blocked")
                    self._save_parallel_checkpoint(status="BLOCKED", error=err)
                    return {"status": "BLOCKED", "run_id": run_id, "error": err}

                self._save_parallel_checkpoint()

                if self._stop_after_task_event.is_set():
                    self._save_parallel_checkpoint(status="PAUSED", stop_after_task=True)
                    return {"status": "PAUSED", "run_id": run_id, "stopped_after_task": True}

            finally:
                isolator.cleanup()
                with self._lock:
                    for w in self._workers.values():
                        if w.state == "COMPLETED":
                            w.state = "IDLE"

        # Mark completed phases and run final audit
        project = self.store.load_project()
        completed_set = set(self.checkpoint.load().get("completed_tasks") or [])
        for phase in project.get("phases") or []:
            pid = phase.get("id", "")
            raw_tasks = phase.get("tasks") or [phase.get("objective") or f"Execute {pid}"]
            phase_keys = {f"{pid}:{i}" for i in range(len(raw_tasks))}
            if phase_keys.issubset(completed_set):
                self.session.complete_phase(pid)

        self._save_parallel_checkpoint(status="COMPLETED", task_status="COMPLETED")
        audit = ProjectAuditor(
            self.store,
            self.checkpoint,
            self.verifier,
            workdir=str(self.base_workdir),
        ).audit(run_final_verify=False)
        self.monitor.publish_panel("Parallel Project Execution Complete")
        return {
            "status": "COMPLETED",
            "run_id": run_id,
            "progress": self.monitor.snapshot(),
            "integration": self.view_integration_progress(),
            "audit": audit,
        }

    def start_background(self, *, approval_granted: bool = False) -> bool:
        if self.is_running():
            return False
        self._thread = threading.Thread(
            target=self.run_project,
            kwargs={"approval_granted": approval_granted},
            daemon=True,
            name=f"pm-parallel-{self.store.project_id}",
        )
        self._thread.start()
        return True
