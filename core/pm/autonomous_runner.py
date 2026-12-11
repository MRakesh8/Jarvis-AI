"""
core/pm/autonomous_runner.py — Phase 2 Autonomous Execution Engine.

Coordinates:
  - TaskSelector: roadmap-wide dependency-aware task selection & duplicate prevention
  - TaskPromptBuilder + TaskExecutor: rich prompts & verified execution
  - VerificationEngine: implementation inspection, test execution, acceptance checks
  - BugFixLoop: bounded bug detection, root-cause analysis, repair & regression checks
  - CheckpointManager: atomic state persistence & crash recovery
  - ProgressMonitor: real-time progress & thread-safe UI logging
  - Human approval gates for destructive / high-risk operations
  - Safe pause, resume, and cancellation
"""
from __future__ import annotations

import threading
import time
import uuid
from typing import Any, Callable, Dict, List, Optional

from core.pm.bug_fix_loop import BugFixLoop, _fingerprint_error
from core.pm.checkpoint_manager import CheckpointManager
from core.pm.env_manager import EnvManager
from core.pm.execution import ExecutionTracker
from core.pm.progress_monitor import ProgressMonitor
from core.pm.project_auditor import ProjectAuditor
from core.pm.reporter import PhaseReporter
from core.pm.session import PMSession
from core.pm.store import PMStore
from core.pm.task_executor import SnapshotDiff, TaskExecutor, TaskPromptBuilder, check_human_approval
from core.pm.verification_engine import VerificationEngine


class TaskSelector:
    """Selects the next eligible task from the project roadmap without dependency violations."""

    def __init__(self, store: PMStore, checkpoint: CheckpointManager):
        self.store = store
        self.checkpoint = checkpoint

    @staticmethod
    def _normalize_task(phase_id: str, idx: int, raw_task: Any) -> Dict[str, Any]:
        if isinstance(raw_task, dict):
            tid = str(raw_task.get("id") or f"{phase_id}:{idx}")
            return {
                "key": f"{phase_id}:{idx}",
                "id": tid,
                "phase_id": phase_id,
                "index": idx,
                "name": str(raw_task.get("name") or f"Task {idx + 1}"),
                "description": str(raw_task.get("description") or raw_task.get("name") or f"Task {idx + 1}"),
                "dependencies": list(raw_task.get("depends_on") or raw_task.get("dependencies") or []),
                "requirements": list(raw_task.get("requirements") or []),
                "acceptance": list(raw_task.get("acceptance_criteria") or []),
                "testing": list(raw_task.get("testing_requirements") or []),
                "files_to_create": list(raw_task.get("files_to_create") or []),
                "files_to_modify": list(raw_task.get("files_to_modify") or []),
                "verify_cmd": raw_task.get("verify_cmd"),
                "command": raw_task.get("command"),
                "requires_approval": bool(raw_task.get("requires_approval", False)),
                "approval_reason": raw_task.get("approval_reason", ""),
                "raw": raw_task,
            }
        text = str(raw_task)
        return {
            "key": f"{phase_id}:{idx}",
            "id": f"{phase_id}:{idx}",
            "phase_id": phase_id,
            "index": idx,
            "name": text,
            "description": text,
            "dependencies": [],
            "requirements": [],
            "acceptance": [],
            "testing": [],
            "files_to_create": [],
            "files_to_modify": [],
            "verify_cmd": None,
            "command": None,
            "requires_approval": False,
            "approval_reason": "",
            "raw": raw_task,
        }

    def phase_dependencies_met(self, phase: dict, phases: List[dict]) -> bool:
        deps = phase.get("dependencies") or []
        if not deps:
            return True
        status_map = {p.get("id"): p.get("status") for p in phases}
        return all(status_map.get(d) in ("COMPLETED", "SKIPPED") for d in deps)

    def select_next_task(self, target_phase_id: Optional[str] = None) -> Optional[Dict[str, Any]]:
        """Return the next eligible pending task, or None if none are eligible."""
        project = self.store.load_project()
        phases = project.get("phases") or []
        state = self.checkpoint.load()
        completed = set(state.get("completed_tasks") or [])
        blocked = set(state.get("blocked_tasks") or [])
        in_prog = set(state.get("in_progress_tasks") or [])

        # Build completed task IDs & keys for task-level dependency checks
        completed_ids = set(completed)
        for p in phases:
            pid = p.get("id", "")
            raw_tasks = p.get("tasks") or [p.get("objective") or f"Execute {pid}"]
            for idx, rt in enumerate(raw_tasks):
                norm = self._normalize_task(pid, idx, rt)
                if norm["key"] in completed:
                    completed_ids.add(norm["id"])

        for phase in phases:
            pid = phase.get("id", "")
            if target_phase_id and pid != target_phase_id:
                continue
            if phase.get("status") in ("COMPLETED", "SKIPPED"):
                continue
            if not self.phase_dependencies_met(phase, phases):
                continue

            raw_tasks = phase.get("tasks") or [phase.get("objective") or f"Execute {pid}"]
            for idx, rt in enumerate(raw_tasks):
                task = self._normalize_task(pid, idx, rt)
                key = task["key"]
                if key in completed or key in blocked or key in in_prog:
                    continue
                if all(dep in completed_ids for dep in task["dependencies"]):
                    return task
        return None

    def validate_dependencies(self) -> Dict[str, Any]:
        """Detect invalid dependency references and dependency cycles across phases & tasks."""
        project = self.store.load_project()
        phases = project.get("phases") or []

        phase_ids = {p.get("id") for p in phases if p.get("id")}
        phase_graph: Dict[str, List[str]] = {}
        invalid_refs: List[str] = []

        task_graph: Dict[str, List[str]] = {}
        task_ids: set[str] = set()

        for p in phases:
            pid = p.get("id", "")
            deps = list(p.get("dependencies") or [])
            phase_graph[pid] = deps
            for d in deps:
                if d not in phase_ids:
                    invalid_refs.append(f"Phase '{pid}' depends on unknown phase '{d}'")

            raw_tasks = p.get("tasks") or [p.get("objective") or f"Execute {pid}"]
            for idx, rt in enumerate(raw_tasks):
                norm = self._normalize_task(pid, idx, rt)
                task_ids.add(norm["id"])
                task_ids.add(norm["key"])
                task_graph[norm["id"]] = list(norm["dependencies"])

        for tid, deps in task_graph.items():
            for d in deps:
                if d not in task_ids:
                    invalid_refs.append(f"Task '{tid}' depends on unknown task '{d}'")

        def _find_cycles(graph: Dict[str, List[str]], label: str) -> List[str]:
            cycles: List[str] = []
            state: Dict[str, int] = {}  # 0=unvisited, 1=visiting, 2=done

            def dfs(node: str, path: List[str]) -> None:
                state[node] = 1
                for nxt in graph.get(node, []):
                    if nxt not in graph:
                        continue
                    if state.get(nxt, 0) == 1:
                        cycles.append(f"{label} dependency cycle: {' -> '.join(path + [nxt])}")
                    elif state.get(nxt, 0) == 0:
                        dfs(nxt, path + [nxt])
                state[node] = 2

            for n in graph:
                if state.get(n, 0) == 0:
                    dfs(n, [n])
            return cycles

        cycles = _find_cycles(phase_graph, "Phase") + _find_cycles(task_graph, "Task")
        return {
            "valid": not invalid_refs and not cycles,
            "invalid_refs": invalid_refs,
            "cycles": cycles,
        }

    def has_remaining_work(self) -> bool:
        """Return True if any non-completed, non-skipped phase has non-completed tasks."""
        project = self.store.load_project()
        phases = project.get("phases") or []
        completed = set(self.checkpoint.load().get("completed_tasks") or [])
        for p in phases:
            if p.get("status") in ("COMPLETED", "SKIPPED"):
                continue
            pid = p.get("id", "")
            raw_tasks = p.get("tasks") or [p.get("objective") or f"Execute {pid}"]
            for idx in range(len(raw_tasks)):
                if f"{pid}:{idx}" not in completed:
                    return True
        return False


class AutonomousRunnerV2:
    """Modular Phase 2 Autonomous Execution Engine."""

    def __init__(
        self,
        store: PMStore,
        *,
        executor_fn: Optional[Callable[[str, dict], dict]] = None,
        verify_cmd: Optional[List[str]] = None,
        regression_cmd: Optional[List[str]] = None,
        workdir: Optional[str] = None,
        use_dev_agent: bool = False,
        max_task_attempts: int = 3,
        max_fix_attempts: int = 3,
        task_timeout_sec: int = 120,
        max_run_seconds: int = 0,
        max_tasks_per_run: int = 0,
        continue_on_independent: bool = False,
        on_progress: Optional[Callable[[Dict[str, Any]], None]] = None,
        player=None,
    ):
        self.store = store
        self.session = PMSession(store)
        self.tracker = ExecutionTracker(store)
        self.reporter = PhaseReporter(store)
        self.env = EnvManager(store)

        self.checkpoint = CheckpointManager(store)
        self.selector = TaskSelector(store, self.checkpoint)
        self.prompt_builder = TaskPromptBuilder(store)
        self.executor = TaskExecutor(
            store,
            executor_fn=executor_fn,
            workdir=workdir,
            use_dev_agent=use_dev_agent,
            timeout_sec=task_timeout_sec,
        )
        self.verifier = VerificationEngine(
            workdir=workdir,
            default_verify_cmd=verify_cmd,
            regression_cmd=regression_cmd,
            timeout_sec=task_timeout_sec,
        )
        self.bug_loop = BugFixLoop(
            store,
            self.executor,
            self.verifier,
            max_fix_attempts=max_fix_attempts,
        )
        self.monitor = ProgressMonitor(store, self.checkpoint, player=player, on_progress=on_progress)

        self.max_task_attempts = max(1, int(max_task_attempts))
        self.max_run_seconds = max(0, int(max_run_seconds))
        self.max_tasks_per_run = max(0, int(max_tasks_per_run))
        self.continue_on_independent = bool(continue_on_independent)
        self._pause_event = threading.Event()
        self._pause_event.set()
        self._cancel_event = threading.Event()
        self._stop_after_task_event = threading.Event()
        self._thread: Optional[threading.Thread] = None

    # ── Control & Status ──────────────────────────────────────────────────────

    def load_state(self) -> Dict[str, Any]:
        return self.checkpoint.load()

    def get_progress(self) -> Dict[str, Any]:
        return self.monitor.snapshot()

    def recover(self) -> Dict[str, Any]:
        return self.checkpoint.recover()

    def pause(self) -> Dict[str, Any]:
        self._pause_event.clear()
        st = self.checkpoint.save(status="PAUSED")
        self.monitor.log("Execution paused.")
        return st

    def resume(self) -> Dict[str, Any]:
        self._pause_event.set()
        st = self.checkpoint.save(status="RUNNING", pending_approval=None)
        self.monitor.log("Execution resumed.")
        return st

    def cancel(self) -> Dict[str, Any]:
        self._cancel_event.set()
        self._pause_event.set()
        st = self.checkpoint.save(status="CANCELLED", in_progress_tasks=[])
        self.monitor.log("Execution cancelled safely; checkpoint preserved.")
        return st

    def stop_after_current_task(self) -> Dict[str, Any]:
        """Request a clean stop after the currently executing task finishes."""
        self._stop_after_task_event.set()
        st = self.checkpoint.save(stop_after_task=True)
        self.monitor.log("Stop requested after current task completes.")
        return st

    def is_running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    def _wait_if_paused(self) -> bool:
        """Block while paused; return True if cancelled."""
        while not self._pause_event.is_set():
            if self._cancel_event.is_set():
                return True
            time.sleep(0.05)
        return self._cancel_event.is_set()

    # ── Single-Task Execution ─────────────────────────────────────────────────

    def execute_task(self, task: Dict[str, Any], *, approval_granted: bool = False) -> Dict[str, Any]:
        """Execute, verify, and (if needed) repair a single eligible task."""
        phase_id = task["phase_id"]
        task_key = task["key"]
        task_name = task["name"]

        if self.executor.is_active(task_key):
            return {"status": "DUPLICATE", "task_key": task_key, "error": "Task already executing."}

        if not approval_granted:
            reason = check_human_approval(task["raw"])
            if reason:
                self.session.advance_phase(phase_id, "BLOCKED")
                self.checkpoint.save(
                    status="NEEDS_APPROVAL",
                    current_phase=phase_id,
                    current_task=task_name,
                    task_status="BLOCKED",
                    pending_approval={"phase_id": phase_id, "task_key": task_key, "task": task_name, "reason": reason},
                )
                self.monitor.log(f"Approval required for '{task_name}': {reason}")
                return {"status": "NEEDS_APPROVAL", "phase_id": phase_id, "task": task_name, "reason": reason}

        prompt = self.prompt_builder.build(
            phase_id,
            task_name,
            task["description"],
            requirements=task["requirements"],
            acceptance=task["acceptance"],
            testing=task["testing"],
            files_to_create=task["files_to_create"],
            files_to_modify=task["files_to_modify"],
        )
        task_rec = self.tracker.create_task(
            phase_id,
            task["description"],
            name=task_name,
            prompt=prompt,
            environment=self.env.get_environment().get("type", "STANDARD_ANTIGRAVITY"),
        )
        tid = task_rec["id"]
        self.store.save_prompt(tid, prompt)
        self.tracker.start_task(tid)

        last_error = ""
        last_err_fp = ""
        repeated_exec_errs = 0
        files_changed_all: List[str] = []
        bugs_all: List[str] = []
        lessons_all: List[str] = []
        last_verify: Dict[str, Any] = {"ran": False, "passed": False, "output": "Not run"}

        exec_name = "custom_fn" if self.executor._executor_fn else ("dev_agent" if self.executor.use_dev_agent else "none")
        self.checkpoint.save(executor_name=exec_name)

        for attempt in range(1, self.max_task_attempts + 1):
            if self._wait_if_paused():
                self.tracker.block_task(tid, "Cancelled by user")
                self.checkpoint.save(status="CANCELLED", in_progress_tasks=[])
                return {"status": "CANCELLED", "phase_id": phase_id, "task_key": task_key}

            self.checkpoint.mark_task_started(task_key, tid, phase_id, task_name, attempt, prompt)
            self.checkpoint.save(retry_count=attempt - 1)
            self.monitor.log(f"[{phase_id}] Executing '{task_name}' (attempt {attempt}/{self.max_task_attempts})")

            exec_res = self.executor.execute(
                task_key,
                prompt,
                {
                    "phase_id": phase_id,
                    "task_id": tid,
                    "task_key": task_key,
                    "task_name": task_name,
                    "attempt": attempt,
                    "command": task.get("command"),
                    "player": self.monitor.player,
                },
            )
            files_changed_all = sorted(set(files_changed_all) | set(exec_res.get("files_changed") or []))

            if not exec_res.get("executed", False):
                last_error = exec_res.get("error") or "Executor did not run task."
                if exec_res.get("duplicate"):
                    return {"status": "DUPLICATE", "task_key": task_key, "error": last_error}
                fp = _fingerprint_error(last_error)
                if fp == last_err_fp:
                    repeated_exec_errs += 1
                    if repeated_exec_errs >= 2:
                        last_error = f"Stuck task detected (repeated executor error): {last_error}"
                        break
                else:
                    last_err_fp = fp
                    repeated_exec_errs = 0
                continue

            last_verify = self.verifier.verify_task(
                files_changed=files_changed_all,
                verify_cmd=task.get("verify_cmd"),
                acceptance_criteria=task.get("acceptance"),
            )

            if last_verify.get("passed"):
                self.tracker.complete_task(
                    tid,
                    exec_res.get("summary") or "Completed",
                    files_changed=files_changed_all,
                    test_results=last_verify.get("output", ""),
                    bugs=bugs_all,
                    verification_evidence=f"Exit code {last_verify.get('returncode', 0)}",
                )
                self.checkpoint.mark_task_completed(
                    task_key,
                    exec_res.get("output", ""),
                    last_verify,
                    bugs=bugs_all,
                    lessons=lessons_all,
                    changed_files=files_changed_all,
                )
                return {
                    "status": "COMPLETED",
                    "task_key": task_key,
                    "task_id": tid,
                    "files_changed": files_changed_all,
                    "verification": last_verify,
                }

            # Verification failed -> enter bounded bug-fix loop
            fix_outcome = self.bug_loop.run(
                phase_id=phase_id,
                task_key=task_key,
                task_name=task_name,
                initial_verify=last_verify,
                files_changed=files_changed_all,
                verify_cmd=task.get("verify_cmd"),
                acceptance_criteria=task.get("acceptance"),
            )
            files_changed_all = sorted(set(files_changed_all) | set(fix_outcome.get("files_changed") or []))
            bugs_all.extend(fix_outcome.get("bugs") or [])
            lessons_all.extend(fix_outcome.get("lessons") or [])
            last_verify = fix_outcome.get("verification") or last_verify

            if fix_outcome.get("resolved"):
                self.tracker.complete_task(
                    tid,
                    "Completed after bug fix",
                    files_changed=files_changed_all,
                    test_results=last_verify.get("output", ""),
                    bugs=bugs_all,
                    verification_evidence=f"Exit code {last_verify.get('returncode', 0)}",
                )
                self.checkpoint.mark_task_completed(
                    task_key,
                    exec_res.get("output", ""),
                    last_verify,
                    bugs=bugs_all,
                    lessons=lessons_all,
                )
                return {
                    "status": "COMPLETED",
                    "task_key": task_key,
                    "task_id": tid,
                    "files_changed": files_changed_all,
                    "bugs": bugs_all,
                    "lessons": lessons_all,
                    "verification": last_verify,
                }

            last_error = fix_outcome.get("error") or "Verification and bug-fix loop failed."
            if fix_outcome.get("blocked"):
                break

        # Exhausted retries or blocked
        self.tracker.block_task(tid, last_error)
        self.session.fail_phase(phase_id, last_error)
        self.checkpoint.mark_task_failed(
            task_key,
            last_error,
            blocked=True,
            verification_result=last_verify,
            bugs=bugs_all,
        )
        return {
            "status": "BLOCKED",
            "phase_id": phase_id,
            "task_key": task_key,
            "task_id": tid,
            "error": last_error,
            "bugs": bugs_all,
        }

    # ── Phase & Project Loops ─────────────────────────────────────────────────

    def run_phase(self, phase_id: str, *, approval_granted: bool = False) -> Dict[str, Any]:
        """Execute all eligible tasks in `phase_id` sequentially."""
        self._cancel_event.clear()
        project = self.store.load_project()
        phases = project.get("phases") or []
        phase = next((p for p in phases if p.get("id") == phase_id), None)
        if not phase:
            return {"status": "FAILED", "error": f"Phase {phase_id} not found."}
        if not self.selector.phase_dependencies_met(phase, phases):
            return {"status": "BLOCKED", "error": f"Dependencies not met for {phase_id}."}

        self.session.advance_phase(phase_id, "IN_PROGRESS")
        self.checkpoint.save(status="RUNNING", current_phase=phase_id, error="")

        ran_any = False
        while True:
            if self._wait_if_paused():
                self.session.advance_phase(phase_id, "BLOCKED")
                return {"status": "CANCELLED", "phase_id": phase_id}

            next_task = self.selector.select_next_task(target_phase_id=phase_id)
            if next_task is None:
                break
            ran_any = True
            res = self.execute_task(next_task, approval_granted=approval_granted)
            if res["status"] != "COMPLETED":
                return res

        # Ensure all tasks in phase are actually completed (not blocked)
        state = self.checkpoint.load()
        raw_tasks = phase.get("tasks") or [phase.get("objective") or f"Execute {phase_id}"]
        phase_keys = {f"{phase_id}:{i}" for i in range(len(raw_tasks))}
        completed = set(state.get("completed_tasks") or [])
        if not phase_keys.issubset(completed):
            err = f"Phase {phase_id} has uncompleted or blocked tasks."
            self.checkpoint.save(status="BLOCKED", error=err)
            return {"status": "BLOCKED", "phase_id": phase_id, "error": err}

        self.session.complete_phase(phase_id)
        self.checkpoint.save(status="COMPLETED", current_phase=phase_id)
        report = self.reporter.phase_report(
            phase_id=phase_id,
            status="COMPLETED",
            work_done=f"Completed {len(raw_tasks)} task(s) in {phase_id}.",
            files_changed=[],
            tests_run=" ".join(self.verifier.default_verify_cmd or ["None"]),
            test_results=str((state.get("verification_result") or {}).get("output", "")),
            bugs_found=state.get("bugs") or [],
            bugs_fixed=state.get("bugs") or [],
            remaining="None",
        )
        self.monitor.log(f"Completed {phase_id} successfully.")
        return {"status": "COMPLETED", "phase_id": phase_id, "ran_any": ran_any, "report": report}

    def run_project(self, *, approval_granted: bool = False) -> Dict[str, Any]:
        """Autonomously execute all phases and tasks in dependency order."""
        self._cancel_event.clear()
        self._stop_after_task_event.clear()

        dep_check = self.selector.validate_dependencies()
        if not dep_check["valid"]:
            err = "; ".join(dep_check["cycles"] + dep_check["invalid_refs"])
            self.checkpoint.save(status="BLOCKED", error=err)
            self.monitor.log(f"Dependency validation failed: {err}")
            return {"status": "BLOCKED", "error": err, "dependency_check": dep_check}

        ws_files = sorted(SnapshotDiff.capture(self.executor.workdir).keys())
        self.checkpoint.recover(workspace_files=ws_files)
        run_id = uuid.uuid4().hex[:12]
        self.checkpoint.save(
            run_id=run_id,
            status="RUNNING",
            stop_after_task=False,
            workspace=str(self.executor.workdir or ""),
            error="",
        )
        run_start = time.monotonic()
        tasks_ran = 0

        while True:
            if self._wait_if_paused():
                return {"status": "CANCELLED", "run_id": run_id}

            if self.max_run_seconds and (time.monotonic() - run_start) >= self.max_run_seconds:
                msg = f"Run time limit ({self.max_run_seconds}s) reached; pausing safely."
                self.checkpoint.save(status="PAUSED", error=msg)
                self.monitor.log(msg)
                return {"status": "PAUSED", "run_id": run_id, "reason": msg, "progress": self.get_progress()}

            if self.max_tasks_per_run and tasks_ran >= self.max_tasks_per_run:
                msg = f"Run task limit ({self.max_tasks_per_run}) reached; pausing safely."
                self.checkpoint.save(status="PAUSED", error=msg)
                self.monitor.log(msg)
                return {"status": "PAUSED", "run_id": run_id, "reason": msg, "progress": self.get_progress()}

            task = self.selector.select_next_task()
            if task is None:
                if self.selector.has_remaining_work():
                    err = "Dependency deadlock or blocked tasks prevent further progress."
                    self.checkpoint.save(status="BLOCKED", error=err)
                    self.monitor.log(err)
                    return {"status": "BLOCKED", "run_id": run_id, "error": err, "progress": self.get_progress()}
                break

            pid = task["phase_id"]
            self.session.advance_phase(pid, "IN_PROGRESS")
            res = self.execute_task(task, approval_granted=approval_granted)
            tasks_ran += 1

            if res["status"] != "COMPLETED":
                if res["status"] == "BLOCKED" and self.continue_on_independent:
                    self.monitor.log(f"Task '{task['name']}' blocked; checking independent tasks.")
                    continue
                return res

            # Check if that completed the phase
            project = self.store.load_project()
            phase = next((p for p in project.get("phases", []) if p.get("id") == pid), None)
            if phase:
                raw_tasks = phase.get("tasks") or [phase.get("objective") or f"Execute {pid}"]
                phase_keys = {f"{pid}:{i}" for i in range(len(raw_tasks))}
                completed = set(self.checkpoint.load().get("completed_tasks") or [])
                if phase_keys.issubset(completed):
                    self.session.complete_phase(pid)
                    cp_state = self.checkpoint.load()
                    self.reporter.phase_report(
                        phase_id=pid,
                        status="COMPLETED",
                        work_done=f"Completed {len(raw_tasks)} task(s) in {pid}.",
                        files_changed=cp_state.get("changed_files") or [],
                        tests_run=" ".join(self.verifier.default_verify_cmd or ["None"]),
                        test_results=str((cp_state.get("verification_result") or {}).get("output", "")),
                        bugs_found=cp_state.get("bugs") or [],
                        bugs_fixed=cp_state.get("bugs") or [],
                        remaining="None",
                    )

            if self._stop_after_task_event.is_set():
                self.checkpoint.save(status="PAUSED", stop_after_task=True)
                self.monitor.log("Stopped cleanly after completing current task.")
                return {"status": "PAUSED", "run_id": run_id, "stopped_after_task": True, "progress": self.get_progress()}

        self.checkpoint.save(status="COMPLETED", task_status="COMPLETED")
        audit = ProjectAuditor(
            self.store,
            self.checkpoint,
            self.verifier,
            workdir=self.verifier.workdir,
        ).audit(run_final_verify=False)
        self.monitor.publish_panel("Project Execution Complete")
        return {"status": "COMPLETED", "run_id": run_id, "progress": self.get_progress(), "audit": audit}

    def start_background(self, phase_id: Optional[str] = None, *, approval_granted: bool = False) -> bool:
        """Run a phase (or full project if phase_id is None) in a background daemon thread."""
        if self.is_running():
            return False
        target = self.run_phase if phase_id else self.run_project
        args = (phase_id,) if phase_id else ()
        self._thread = threading.Thread(
            target=target,
            args=args,
            kwargs={"approval_granted": approval_granted},
            daemon=True,
            name=f"pm-v2-{phase_id or 'project'}",
        )
        self._thread.start()
        return True
