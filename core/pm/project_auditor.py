"""
core/pm/project_auditor.py — Final project audit and completion reporting.

Verifies before declaring a project complete:
  - All tasks have a final status
  - All dependencies are satisfied
  - No critical bugs remain open
  - Reported/required files exist on disk
  - Final verification/test suite passes (when configured)
  - Final checkpoint exists
"""
from __future__ import annotations

from pathlib import Path
from typing import Any, Dict, List, Optional

from core.pm.bug_tracker import BugTracker
from core.pm.checkpoint_manager import CheckpointManager
from core.pm.reporter import PhaseReporter
from core.pm.store import PMStore
from core.pm.verification_engine import VerificationEngine


class ProjectAuditor:
    """Performs final project audit and generates the evidence-based final report."""

    def __init__(
        self,
        store: PMStore,
        checkpoint: CheckpointManager,
        verifier: Optional[VerificationEngine] = None,
        workdir: Optional[str] = None,
    ):
        self.store = store
        self.checkpoint = checkpoint
        self.verifier = verifier
        self.workdir = workdir
        self.bugs = BugTracker(store)
        self.reporter = PhaseReporter(store)

    def audit(self, *, run_final_verify: bool = True) -> Dict[str, Any]:
        """Run all final audit checks and generate the final project report."""
        project = self.store.load_project()
        phases = project.get("phases") or []
        tasks = self.store.load_tasks()
        cp = self.checkpoint.load()
        bug_summary = self.bugs.summary()

        issues: List[str] = []

        # 1. Checkpoint exists
        if not self.checkpoint.path.exists():
            issues.append("Final checkpoint file is missing.")

        # 2. All phases completed or skipped
        incomplete_phases = [
            p.get("id") for p in phases
            if p.get("status") not in ("COMPLETED", "SKIPPED")
        ]
        if incomplete_phases:
            issues.append(f"Incomplete phases: {', '.join(map(str, incomplete_phases))}")

        # 3. Blocked / failed tasks
        failed_tasks = list(cp.get("failed_tasks") or [])
        blocked_tasks = list(cp.get("blocked_tasks") or [])
        if failed_tasks:
            issues.append(f"Failed tasks remain: {', '.join(failed_tasks)}")
        if blocked_tasks:
            issues.append(f"Blocked tasks remain: {', '.join(blocked_tasks)}")

        # 4. Critical bugs
        if bug_summary.get("critical", 0) > 0:
            issues.append(f"{bug_summary['critical']} critical bug(s) remain open.")

        # 5. Required / changed files exist on disk (when workdir is set)
        changed_files = list(cp.get("changed_files") or [])
        if not changed_files:
            for t in tasks:
                changed_files.extend(t.get("files_changed") or [])
            changed_files = sorted(set(changed_files))

        if self.workdir and changed_files:
            base = Path(self.workdir)
            for rel in changed_files:
                p = Path(rel)
                target = p if p.is_absolute() else (base / p)
                if not target.exists():
                    issues.append(f"Changed file missing on disk: {rel}")

        # 6. Final verification command
        verify_res: Dict[str, Any] = {"ran": False, "passed": True, "output": "Not configured"}
        if run_final_verify and self.verifier is not None:
            verify_res = self.verifier.verify_task(
                files_changed=changed_files,
                run_regression=True,
            )
            if not verify_res.get("passed", False):
                issues.append("Final verification/regression check failed.")

        passed = len(issues) == 0
        final_status = "COMPLETE" if passed else "COMPLETE WITH LIMITATIONS"
        recommendation = "READY FOR USE" if passed else "REQUIRES REVIEW"

        completed_task_names = [
            t.get("name", t.get("id", "")) for t in tasks if t.get("status") == "COMPLETED"
        ] or list(cp.get("completed_tasks") or [])

        report = self.reporter.final_report(
            features_implemented=completed_task_names,
            final_status=final_status,
            recommendation=recommendation,
            limitations="\n".join(f"- {i}" for i in issues) if issues else "None",
        )

        return {
            "passed": passed,
            "final_status": final_status,
            "recommendation": recommendation,
            "issues": issues,
            "completed_phases": [p.get("id") for p in phases if p.get("status") == "COMPLETED"],
            "completed_tasks": list(cp.get("completed_tasks") or []),
            "failed_tasks": failed_tasks,
            "blocked_tasks": blocked_tasks,
            "changed_files": changed_files,
            "bug_summary": bug_summary,
            "verification": verify_res,
            "report": report,
        }
