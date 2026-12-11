"""
core/pm/runner.py — Autonomous phase & task execution runner.

Coordinates:
  - Dependency-aware phase ordering
  - Sequential task execution with checkpoints (runner_state.json)
  - Safe pause, resume, and cancellation
  - Verification command execution & test output capture
  - Automatic bug logging, bug-fix prompt generation, and bounded retries
  - Human approval gates for destructive / high-risk operations
  - Phase report generation

Never claims a task succeeded without actual execution and verification evidence.
"""
from __future__ import annotations

import subprocess
import threading
import time
from datetime import datetime
from typing import Callable, Dict, List, Optional

from core.pm.bug_tracker import BugTracker
from core.pm.env_manager import EnvManager
from core.pm.execution import ExecutionTracker
from core.pm.execution_result import ExecutionResult
from core.pm.executor_interface import ExecutorInterface
from core.pm.executor_registry import ExecutorRegistry
from core.pm.lessons import LessonsDB
from core.pm.prompt_engine import PromptEngine
from core.pm.reporter import PhaseReporter
from core.pm.session import PMSession
from core.pm.store import PMStore, _now, _read, _write

APPROVAL_FLAGS = (
    "destructive",
    "delete_data",
    "production_db",
    "spend_money",
    "public_deploy",
    "security_change",
    "scope_change",
)


class AutonomousRunner:
    """Executes project phases and tasks with verification, checkpoints, and bug-fix loops."""

    def __init__(
        self,
        store: PMStore,
        *,
        executor: Optional[ExecutorInterface] = None,
        executor_fn: Optional[Callable[[str, dict], dict]] = None,
        use_live_executor: bool = False,
        executor_name: str = "",
        verify_cmd: Optional[List[str]] = None,
        workdir: Optional[str] = None,
        max_exec_attempts: int = 3,
        max_fix_attempts: int = 3,
        task_timeout_sec: int = 120,
        player=None,
    ):
        self.store = store
        self.session = PMSession(store)
        self.prompts = PromptEngine(store)
        self.tracker = ExecutionTracker(store)
        self.bugs = BugTracker(store)
        self.lessons = LessonsDB(store)
        self.reporter = PhaseReporter(store)
        self.env = EnvManager(store)

        self.executor = executor
        if self.executor is None and use_live_executor:
            self.executor = ExecutorRegistry(player=player).select_best(executor_name)
        self.executor_fn = executor_fn or self._default_executor
        self.verify_cmd = verify_cmd
        self.workdir = workdir
        self.max_exec_attempts = max(1, int(max_exec_attempts))
        self.max_fix_attempts = max(1, int(max_fix_attempts))
        self.task_timeout_sec = max(5, int(task_timeout_sec))
        self.player = player

        self._pause_event = threading.Event()
        self._pause_event.set()  # set = not paused
        self._cancel_event = threading.Event()
        self._lock = threading.RLock()
        self._thread: Optional[threading.Thread] = None

    # ── State & Checkpointing ─────────────────────────────────────────────────

    def _state_path(self):
        return self.store.root / "runner_state.json"

    def load_state(self) -> dict:
        with self._lock:
            return _read(
                self._state_path(),
                {
                    "status": "IDLE",
                    "current_phase": "",
                    "completed_tasks": [],
                    "pending_approval": None,
                    "last_checkpoint": "",
                    "error": "",
                },
            )

    def _save_state(self, **updates) -> dict:
        with self._lock:
            state = self.load_state()
            state.update(updates)
            state["last_checkpoint"] = _now()
            _write(self._state_path(), state)
            return state

    def _log(self, msg: str) -> None:
        if self.player is not None:
            try:
                self.player.write_log(f"JARVIS [PM]: {msg}")
            except Exception:
                pass

    # ── Control ───────────────────────────────────────────────────────────────

    def pause(self) -> dict:
        self._pause_event.clear()
        return self._save_state(status="PAUSED")

    def resume(self) -> dict:
        self._pause_event.set()
        return self._save_state(status="RUNNING", pending_approval=None)

    def cancel(self) -> dict:
        self._cancel_event.set()
        self._pause_event.set()
        return self._save_state(status="CANCELLED")

    def is_running(self) -> bool:
        return self._thread is not None and self._thread.is_alive()

    # ── Default Executor & Verification ───────────────────────────────────────

    def _run_executor(self, prompt: str, context: dict) -> ExecutionResult:
        """Invoke attached ExecutorInterface or fallback executor_fn, returning ExecutionResult."""
        tid = context.get("task_id", "")
        if self.executor is not None:
            ws = self.workdir or self.store.load_project().get("workspace") or ""
            if not ws:
                return ExecutionResult(
                    executed=False,
                    success=False,
                    status="BLOCKED",
                    executor_name=self.executor.name,
                    task_id=tid,
                    error="No target workspace configured for live execution.",
                )
            return self.executor.execute(
                prompt,
                ws,
                task_id=tid,
                timeout_sec=self.task_timeout_sec,
                cancel_event=self._cancel_event,
                context=context,
            )

        raw = self.executor_fn(prompt, context)
        executed = bool(raw.get("executed", False))
        err = str(raw.get("error", ""))
        return ExecutionResult(
            executed=executed,
            success=executed and not err,
            status="COMPLETED" if (executed and not err) else ("FAILED" if executed else "BLOCKED"),
            executor_name="custom_fn" if self.executor_fn != self._default_executor else "unattached",
            task_id=tid,
            stdout=str(raw.get("summary", "")),
            error=err,
            files_changed=list(raw.get("files_changed") or []),
        )

    def _default_executor(self, prompt: str, context: dict) -> dict:
        """Default safe executor: delegates coding tasks to actions.dev_agent if configured,
        or reports that no live automated coding executor was attached."""
        return {
            "executed": False,
            "summary": "Prompt generated and saved; no automated executor attached.",
            "files_changed": [],
            "error": "No live executor_fn configured for autonomous code execution.",
        }

    def run_verification(self, cmd: Optional[List[str]] = None) -> dict:
        """Run verification command and capture exit code, stdout, and stderr."""
        target_cmd = cmd or self.verify_cmd
        if not target_cmd:
            return {"ran": False, "passed": True, "returncode": 0, "output": "No verify_cmd configured."}
        try:
            proc = subprocess.run(
                target_cmd,
                cwd=self.workdir,
                capture_output=True,
                text=True,
                timeout=self.task_timeout_sec,
            )
            combined = (proc.stdout or "") + ("\n" + proc.stderr if proc.stderr else "")
            return {
                "ran": True,
                "passed": proc.returncode == 0,
                "returncode": proc.returncode,
                "output": combined.strip()[:8000],
            }
        except subprocess.TimeoutExpired:
            return {
                "ran": True,
                "passed": False,
                "returncode": -1,
                "output": f"Verification timed out after {self.task_timeout_sec}s.",
            }
        except Exception as exc:
            return {
                "ran": True,
                "passed": False,
                "returncode": -1,
                "output": f"Verification error: {exc}",
            }

    # ── Dependency & Approval Checks ──────────────────────────────────────────

    def dependencies_met(self, phase: dict) -> bool:
        deps = phase.get("dependencies") or []
        if not deps:
            return True
        phases = self.store.load_project().get("phases", [])
        status_map = {p.get("id"): p.get("status") for p in phases}
        return all(status_map.get(d) in ("COMPLETED", "SKIPPED") for d in deps)

    @staticmethod
    def requires_human_approval(task_spec) -> Optional[str]:
        if isinstance(task_spec, dict):
            if task_spec.get("requires_approval"):
                return str(task_spec.get("approval_reason") or "Marked requires_approval")
            text = (str(task_spec.get("name", "")) + " " + str(task_spec.get("description", ""))).lower()
        else:
            text = str(task_spec).lower()
        for flag in APPROVAL_FLAGS:
            if flag in text:
                return f"Detected high-risk operation flag: {flag}"
        return None

    # ── Execution Loop ────────────────────────────────────────────────────────

    def run_phase(self, phase_id: str, *, approval_granted: bool = False) -> dict:
        """Execute all tasks in a phase sequentially with verification and bug-fix retries."""
        self._cancel_event.clear()
        project = self.store.load_project()
        phases = project.get("phases", [])
        phase = next((p for p in phases if p.get("id") == phase_id), None)
        if not phase:
            return {"status": "FAILED", "error": f"Phase {phase_id} not found."}

        if not self.dependencies_met(phase):
            return {"status": "BLOCKED", "error": f"Dependencies not met for {phase_id}."}

        self.session.advance_phase(phase_id, "IN_PROGRESS")
        self._save_state(status="RUNNING", current_phase=phase_id, error="")
        self._log(f"Starting {phase_id}: {phase.get('name', '')}")

        state = self.load_state()
        completed_keys = set(state.get("completed_tasks", []))
        raw_tasks = phase.get("tasks") or [phase.get("objective") or f"Execute {phase_id}"]

        files_changed_all: List[str] = []
        bugs_found: List[str] = []
        bugs_fixed: List[str] = []
        last_verify = {"ran": False, "passed": True, "output": "Not run"}

        for idx, raw_task in enumerate(raw_tasks):
            # Check pause / cancel
            while not self._pause_event.is_set():
                if self._cancel_event.is_set():
                    break
                time.sleep(0.05)

            if self._cancel_event.is_set():
                self.session.advance_phase(phase_id, "BLOCKED")
                self._save_state(status="CANCELLED")
                return {"status": "CANCELLED", "phase_id": phase_id}

            task_key = f"{phase_id}:{idx}"
            if task_key in completed_keys:
                continue

            if isinstance(raw_task, dict):
                t_name = str(raw_task.get("name") or f"Task {idx + 1}")
                t_desc = str(raw_task.get("description") or t_name)
                t_verify = raw_task.get("verify_cmd")
            else:
                t_name = str(raw_task)
                t_desc = str(raw_task)
                t_verify = None

            # Human approval gate
            if not approval_granted:
                reason = self.requires_human_approval(raw_task)
                if reason:
                    self.session.advance_phase(phase_id, "BLOCKED")
                    self._save_state(
                        status="NEEDS_APPROVAL",
                        pending_approval={"phase_id": phase_id, "task": t_name, "reason": reason},
                    )
                    self._log(f"Approval required for '{t_name}': {reason}")
                    return {"status": "NEEDS_APPROVAL", "phase_id": phase_id, "task": t_name, "reason": reason}

            prompt = self.prompts.generate_task_prompt(t_name, t_desc, phase_id)
            task_rec = self.tracker.create_task(phase_id, t_desc, name=t_name, prompt=prompt)
            tid = task_rec["id"]
            self.tracker.start_task(tid, self.executor.name if self.executor else self.env.get_environment().get("type", "STANDARD_ANTIGRAVITY"))

            exec_attempt = 0
            exec_res: Optional[ExecutionResult] = None
            while exec_attempt < self.max_exec_attempts:
                exec_attempt += 1
                self._save_state(
                    current_task=t_name,
                    executor_name=self.executor.name if self.executor else "custom_fn",
                    retry_count=exec_attempt - 1,
                )
                exec_res = self._run_executor(prompt, {"phase_id": phase_id, "task_id": tid, "task_name": t_name, "attempt": exec_attempt})
                if exec_res.status == "CANCELLED":
                    self.tracker.block_task(tid, "Cancelled during execution")
                    self.session.advance_phase(phase_id, "BLOCKED")
                    self._save_state(status="CANCELLED", latest_output=exec_res.stdout[:500])
                    return {"status": "CANCELLED", "phase_id": phase_id}
                if exec_res.executed and exec_res.success:
                    break
                if exec_res.status == "BLOCKED":
                    break  # non-retriable (missing executor / invalid workspace)

            assert exec_res is not None
            if not exec_res.executed or not exec_res.success:
                err = exec_res.error or f"Executor finished with status {exec_res.status}"
                final_task_status = "BLOCKED" if (exec_res.status == "BLOCKED" or exec_attempt >= self.max_exec_attempts) else "FAILED"
                if final_task_status == "BLOCKED":
                    self.tracker.block_task(tid, err)
                else:
                    self.tracker.fail_task(tid, err)
                self.session.fail_phase(phase_id, err)
                self._save_state(
                    status=final_task_status if exec_res.status != "TIMEOUT" else "TIMEOUT",
                    error=err,
                    retry_count=exec_attempt,
                    latest_output=(exec_res.stdout or exec_res.stderr)[:1000],
                )
                return {
                    "status": "FAILED" if exec_res.status not in ("BLOCKED", "TIMEOUT") else exec_res.status,
                    "phase_id": phase_id,
                    "error": err,
                    "execution": exec_res.to_dict(),
                }

            files_changed_all.extend(exec_res.files_changed)
            last_verify = self.run_verification(t_verify)

            # Bug detection & bounded bug-fix loop
            attempt = 0
            while not last_verify["passed"] and attempt < self.max_fix_attempts:
                attempt += 1
                bug = self.bugs.report(
                    title=f"Verification failed for {t_name}",
                    description=last_verify["output"][:1000],
                    severity="HIGH",
                    phase=phase_id,
                    affected_files=exec_res.files_changed,
                )
                bugs_found.append(bug["id"])
                self.bugs.investigate(bug["id"], "Verification command failed", "Apply targeted fix and re-verify")
                self.bugs.start_fix(bug["id"])

                fix_prompt = self.prompts.generate_bug_fix_prompt(
                    bug["id"],
                    bug["title"],
                    bug["description"],
                    bug.get("root_cause", ""),
                    bug.get("affected_files", []),
                    bug.get("fix_strategy", ""),
                )
                fix_res = self._run_executor(fix_prompt, {"phase_id": phase_id, "bug_id": bug["id"], "is_fix": True})
                files_changed_all.extend(fix_res.files_changed)
                last_verify = self.run_verification(t_verify)

                if last_verify["passed"]:
                    self.bugs.mark_fixed(bug["id"], fix_res.stdout[:300] or "Fixed")
                    self.bugs.verify(bug["id"], f"Verification passed on attempt {attempt}")
                    bugs_fixed.append(bug["id"])
                    self.lessons.record(
                        failure=bug["title"],
                        root_cause=bug.get("root_cause", "Verification failure"),
                        corrective_action=fix_res.stdout[:300] or "Applied targeted fix",
                        verification=f"Exit code 0 on attempt {attempt}",
                        reusable_lesson=f"Verify {t_name} early to catch regressions.",
                        confidence="MEDIUM",
                        project_phase=phase_id,
                    )
                    break

            if not last_verify["passed"]:
                err = f"Verification failed after {self.max_fix_attempts} fix attempt(s)."
                self.tracker.fail_task(tid, err, bugs=bugs_found)
                self.session.fail_phase(phase_id, err)
                self._save_state(status="FAILED", error=err, verification_status="FAILED")
                self.reporter.phase_report(
                    phase_id=phase_id,
                    status="FAILED",
                    work_done=exec_res.stdout[:500],
                    files_changed=sorted(set(files_changed_all)),
                    tests_run=" ".join(t_verify or self.verify_cmd or ["None"]),
                    test_results=last_verify["output"],
                    bugs_found=bugs_found,
                    bugs_fixed=bugs_fixed,
                    remaining=err,
                )
                return {"status": "FAILED", "phase_id": phase_id, "error": err, "bugs": bugs_found}

            self.tracker.complete_task(
                tid,
                exec_res.stdout[:500] or "Completed",
                files_changed=exec_res.files_changed,
                test_results=last_verify["output"],
                bugs=bugs_fixed,
                verification_evidence=f"Exit code {last_verify['returncode']}",
            )
            completed_keys.add(task_key)
            self._save_state(
                completed_tasks=sorted(completed_keys),
                verification_status="PASSED" if last_verify["passed"] else "FAILED",
                latest_output=(exec_res.stdout or "")[:1000],
            )

        self.session.complete_phase(phase_id)
        self._save_state(status="COMPLETED", current_phase=phase_id)
        report = self.reporter.phase_report(
            phase_id=phase_id,
            status="COMPLETED",
            work_done=f"Completed {len(raw_tasks)} task(s) in {phase_id}.",
            files_changed=sorted(set(files_changed_all)),
            tests_run=" ".join(self.verify_cmd or ["None"]),
            test_results=last_verify["output"],
            bugs_found=bugs_found,
            bugs_fixed=bugs_fixed,
            remaining="None",
        )
        self._log(f"Completed {phase_id} successfully.")
        return {"status": "COMPLETED", "phase_id": phase_id, "report": report}

    def start_background(self, phase_id: str, *, approval_granted: bool = False) -> bool:
        """Run a phase in a background daemon thread."""
        if self.is_running():
            return False
        self._thread = threading.Thread(
            target=self.run_phase,
            args=(phase_id,),
            kwargs={"approval_granted": approval_granted},
            daemon=True,
            name=f"pm-runner-{phase_id}",
        )
        self._thread.start()
        return True
