"""
core/pm/bug_fix_loop.py — Bounded bug detection, root-cause investigation,
targeted fix execution, and regression verification.

Enforces:
  - Configurable max_fix_attempts (default 3)
  - Identical-failure fingerprinting to break infinite loops early
  - Regression test execution alongside the original failing verification
  - Automatic BugTracker + LessonsDB recording
  - BLOCKED status escalation when fixes are exhausted
"""
from __future__ import annotations

import hashlib
import re
from typing import Any, Dict, List, Optional

from core.pm.bug_tracker import BugTracker
from core.pm.lessons import LessonsDB
from core.pm.prompt_engine import PromptEngine
from core.pm.store import PMStore
from core.pm.task_executor import TaskExecutor
from core.pm.verification_engine import VerificationEngine


def _fingerprint_error(output: str) -> str:
    """Normalize transient numbers/paths and hash the failure signature."""
    norm = re.sub(r"\b\d{4}-\d{2}-\d{2}[T ]\d{2}:\d{2}:\d{2}\b", "<TS>", output or "")
    norm = re.sub(r"0x[0-9a-fA-F]+", "<ADDR>", norm)
    norm = " ".join(norm.split()).lower()[:2000]
    return hashlib.sha256(norm.encode("utf-8", errors="replace")).hexdigest()[:16]


def _investigate_root_cause(output: str, files_changed: List[str]) -> tuple[str, str]:
    """Extract deterministic root cause and fix strategy from verification output."""
    low = (output or "").lower()
    if "syntaxerror" in low or "invalid syntax" in low:
        cause = "Python syntax error detected during verification."
        strategy = "Fix syntax in the affected file(s) and re-run verification."
    elif "modulenotfounderror" in low or "importerror" in low:
        cause = "Missing import or module resolution failure."
        strategy = "Fix import paths or missing module references without adding new dependencies."
    elif "assertionerror" in low or "fail" in low:
        cause = "Test assertion or verification check failed."
        strategy = "Inspect failing test expectation and align implementation with acceptance criteria."
    elif "timed out" in low:
        cause = "Verification command exceeded timeout."
        strategy = "Eliminate blocking/infinite loops and re-run verification."
    else:
        cause = "Verification command returned non-zero exit code."
        strategy = "Inspect command output, fix the root issue in affected files, and re-verify."

    if files_changed:
        cause += f" Likely area: {', '.join(files_changed[:5])}."
    return cause, strategy


class BugFixLoop:
    """Handles bounded bug-fix cycles after a verification failure."""

    def __init__(
        self,
        store: PMStore,
        executor: TaskExecutor,
        verifier: VerificationEngine,
        *,
        max_fix_attempts: int = 3,
    ):
        self.store = store
        self.executor = executor
        self.verifier = verifier
        self.bugs = BugTracker(store)
        self.lessons = LessonsDB(store)
        self.prompts = PromptEngine(store)
        self.max_fix_attempts = max(1, int(max_fix_attempts))

    def run(
        self,
        *,
        phase_id: str,
        task_key: str,
        task_name: str,
        initial_verify: Dict[str, Any],
        files_changed: List[str],
        verify_cmd: Optional[List[str]] = None,
        acceptance_criteria: Optional[List[str]] = None,
    ) -> Dict[str, Any]:
        """Attempt bounded bug-fix iterations until verification passes or is blocked."""
        bug = self.bugs.report(
            title=f"Verification failed for {task_name}",
            description=str(initial_verify.get("output") or "")[:1500],
            severity="HIGH",
            phase=phase_id,
            affected_files=list(files_changed),
        )
        bug_id = bug["id"]
        root_cause, fix_strategy = _investigate_root_cause(
            str(initial_verify.get("output") or ""),
            files_changed,
        )
        self.bugs.investigate(bug_id, root_cause, fix_strategy)

        last_verify = initial_verify
        last_fp = _fingerprint_error(str(initial_verify.get("output") or ""))
        repeated_count = 0
        all_files = list(files_changed)
        lessons_recorded: List[str] = []

        for attempt in range(1, self.max_fix_attempts + 1):
            self.bugs.start_fix(bug_id)
            fix_prompt = self.prompts.generate_bug_fix_prompt(
                bug_id,
                bug["title"],
                str(last_verify.get("output") or bug["description"])[:2000],
                root_cause,
                all_files,
                fix_strategy,
            )
            fix_res = self.executor.execute(
                f"{task_key}:fix:{attempt}",
                fix_prompt,
                {
                    "phase_id": phase_id,
                    "task_key": task_key,
                    "task_name": task_name,
                    "bug_id": bug_id,
                    "is_fix": True,
                    "attempt": attempt,
                },
            )
            all_files = sorted(set(all_files) | set(fix_res.get("files_changed") or []))

            if not fix_res.get("executed", False):
                reason = fix_res.get("error") or "Fix executor did not execute."
                self.bugs.block(bug_id, reason)
                return {
                    "resolved": False,
                    "blocked": True,
                    "attempts": attempt,
                    "bug_id": bug_id,
                    "bugs": [bug_id],
                    "lessons": lessons_recorded,
                    "files_changed": all_files,
                    "verification": last_verify,
                    "error": reason,
                }

            # Run original failing verification AND regression suite
            last_verify = self.verifier.verify_task(
                files_changed=all_files,
                verify_cmd=verify_cmd,
                acceptance_criteria=acceptance_criteria,
                run_regression=True,
            )

            if last_verify.get("passed"):
                self.bugs.mark_fixed(bug_id, fix_res.get("summary") or "Fixed")
                self.bugs.verify(bug_id, f"Verification and regression passed on fix attempt {attempt}")
                lesson = self.lessons.record(
                    failure=bug["title"],
                    root_cause=root_cause,
                    corrective_action=fix_res.get("summary") or "Applied targeted fix",
                    verification=f"Exit code {last_verify.get('returncode', 0)} on attempt {attempt}",
                    reusable_lesson=f"Verify {task_name} and regression suite after changes.",
                    confidence="MEDIUM",
                    project_phase=phase_id,
                )
                lessons_recorded.append(lesson["id"])
                return {
                    "resolved": True,
                    "blocked": False,
                    "attempts": attempt,
                    "bug_id": bug_id,
                    "bugs": [bug_id],
                    "lessons": lessons_recorded,
                    "files_changed": all_files,
                    "verification": last_verify,
                    "error": "",
                }

            # Detect repeated identical failures to prevent infinite loops
            new_fp = _fingerprint_error(str(last_verify.get("output") or ""))
            if new_fp == last_fp:
                repeated_count += 1
                if repeated_count >= 2:
                    reason = (
                        f"Repeated identical failure detected for {bug_id} "
                        f"(attempt {attempt}/{self.max_fix_attempts}); stopping loop."
                    )
                    self.bugs.block(bug_id, reason)
                    return {
                        "resolved": False,
                        "blocked": True,
                        "attempts": attempt,
                        "bug_id": bug_id,
                        "bugs": [bug_id],
                        "lessons": lessons_recorded,
                        "files_changed": all_files,
                        "verification": last_verify,
                        "error": reason,
                    }
            else:
                repeated_count = 0
                last_fp = new_fp
                root_cause, fix_strategy = _investigate_root_cause(
                    str(last_verify.get("output") or ""),
                    all_files,
                )

        reason = f"Bug {bug_id} remained unresolved after {self.max_fix_attempts} fix attempt(s)."
        self.bugs.block(bug_id, reason)
        return {
            "resolved": False,
            "blocked": True,
            "attempts": self.max_fix_attempts,
            "bug_id": bug_id,
            "bugs": [bug_id],
            "lessons": lessons_recorded,
            "files_changed": all_files,
            "verification": last_verify,
            "error": reason,
        }
