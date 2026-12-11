"""
core/pm/completion_engine.py — Phase 9 Autonomous Project Execution & Completion Engine.

Connects:
  Natural-Language Goal
    → Workspace Verification & Read-Only Project Analysis
    → Editable Plan Generation & Dependency Validation
    → Executor Selection (ExecutorRegistry / custom executor_fn)
    → Continuous / Two-Worker Parallel Execution (AutonomousRunnerV2 / ParallelOrchestrator)
    → Verification, Bounded Bug-Fix Loop & Final Project Audit
    → Truthful Completion Status (COMPLETED | COMPLETED_WITH_LIMITATIONS | BLOCKED | FAILED | STOPPED | IN_PROGRESS)
"""
from __future__ import annotations

import subprocess
import sys
from dataclasses import asdict, dataclass, field
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional

from core.interaction.models import ActionRequest, RiskLevel
from core.interaction.safety import RiskEvaluator
from core.pm.autonomous_runner import AutonomousRunnerV2, TaskSelector
from core.pm.checkpoint_manager import CheckpointManager
from core.pm.control_center import ProjectControlCenterService
from core.pm.executor_registry import ExecutorRegistry
from core.pm.parallel_runner import ParallelOrchestrator
from core.pm.project_auditor import ProjectAuditor
from core.pm.store import PMStore


@dataclass
class StructuredGoal:
    goal: str
    project_name: str
    workspace: str
    scope: str = "full"  # bugs | tests | features | full
    constraints: List[str] = field(default_factory=lambda: [
        "Work strictly inside the verified workspace.",
        "Preserve existing working functionality and tests.",
    ])
    completion_criteria: List[str] = field(default_factory=lambda: [
        "All planned tasks completed and verified.",
        "Project tests pass with zero critical open bugs.",
    ])
    risk: str = "MEDIUM"
    max_task_attempts: int = 3
    max_fix_attempts: int = 3
    parallel_allowed: bool = True

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


def parse_natural_language_goal(
    goal_text: str,
    *,
    project_name: str = "",
    workspace: str = "",
    parallel_allowed: bool = True,
) -> StructuredGoal:
    """Convert a natural-language project request into a StructuredGoal."""
    g = str(goal_text or "").strip()
    if not g:
        raise ValueError("Project goal cannot be empty.")
    low = g.lower()

    if any(k in low for k in ("bug", "fix", "broken", "error")):
        scope = "bugs"
    elif any(k in low for k in ("test", "verify", "audit")):
        scope = "tests"
    elif any(k in low for k in ("readme", "feature", "implement", "add")):
        scope = "features"
    else:
        scope = "full"

    risk_lvl, _ = RiskEvaluator.classify(ActionRequest(action_type="edit_file", target_query=g))
    ws_name = Path(workspace).name if workspace else ""
    proj = project_name.strip() or ws_name or "ManagedProject"

    return StructuredGoal(
        goal=g,
        project_name=proj,
        workspace=workspace,
        scope=scope,
        risk=risk_lvl.value,
        parallel_allowed=parallel_allowed,
    )


class ProjectCompletionEngine:
    """Orchestrates end-to-end project analysis, planning, execution, and completion."""

    def __init__(
        self,
        store: PMStore,
        *,
        workdir: str | Path,
        executor_fn: Optional[Callable[[str, dict], dict]] = None,
        executor_name: str = "",
        use_live_executor: bool = False,
        auto_select_executor: bool = False,
        verify_cmd: Optional[List[str]] = None,
        regression_cmd: Optional[List[str]] = None,
        max_workers: int = 2,
        max_task_attempts: int = 3,
        max_fix_attempts: int = 3,
        player=None,
    ):
        self.store = store
        self.workdir = Path(workdir).resolve()
        if not self.workdir.exists() or not self.workdir.is_dir():
            raise ValueError(f"Workspace does not exist or is not a directory: {self.workdir}")

        self.store.update_project(workspace=str(self.workdir))
        self.executor_fn = executor_fn
        self.executor_name = executor_name
        self.use_live_executor = use_live_executor
        self.auto_select_executor = auto_select_executor
        self.verify_cmd = verify_cmd
        self.regression_cmd = regression_cmd
        self.max_workers = max(1, min(2, int(max_workers)))
        self.max_task_attempts = max(1, int(max_task_attempts))
        self.max_fix_attempts = max(1, int(max_fix_attempts))
        self.player = player

    def analyze(self, *, run_existing_tests: bool = False) -> Dict[str, Any]:
        """Read-only project inspection (never modifies workspace files)."""
        info = ProjectControlCenterService.analyze_workspace(self.store.project_id)

        tech_stack: List[str] = []
        if any(f.endswith(".py") for f in info["source_files"]):
            tech_stack.append("Python")
        if (self.workdir / "package.json").exists() or any(f.endswith((".js", ".ts")) for f in info["source_files"]):
            tech_stack.append("Node.js/JS")
        if (self.workdir / "requirements.txt").exists():
            tech_stack.append("requirements.txt")
        if (self.workdir / "pyproject.toml").exists():
            tech_stack.append("pyproject.toml")

        todos: List[str] = []
        for rel in info["source_files"][:25]:
            p = self.workdir / rel
            try:
                for idx, line in enumerate(p.read_text(encoding="utf-8", errors="replace").splitlines(), start=1):
                    if "TODO" in line or "FIXME" in line:
                        todos.append(f"{rel}:{idx}: {line.strip()[:120]}")
            except Exception:
                pass

        test_status: Dict[str, Any] = {"ran": False, "passed": None, "output": "Not run"}
        if run_existing_tests and info["test_files"]:
            proc = subprocess.run(
                [sys.executable, "-m", "unittest", "discover", "-s", ".", "-p", "test*.py"],
                cwd=str(self.workdir),
                capture_output=True,
                text=True,
                timeout=30,
            )
            test_status = {
                "ran": True,
                "passed": proc.returncode == 0,
                "returncode": proc.returncode,
                "output": ((proc.stdout or "") + "\n" + (proc.stderr or "")).strip()[:2000],
            }

        return {
            **info,
            "tech_stack": tech_stack,
            "todos": todos[:20],
            "test_status": test_status,
        }

    def generate_plan(
        self,
        structured_goal: StructuredGoal,
        analysis: Dict[str, Any],
        *,
        custom_phases: Optional[List[dict]] = None,
    ) -> List[dict]:
        """Build and persist an editable phased plan with dependencies & owned files."""
        if custom_phases is not None:
            phases = custom_phases
        else:
            existing_phases = self.store.load_project().get("phases") or []
            if existing_phases:
                phases = existing_phases
            else:
                tasks: List[dict] = []
                if analysis.get("todos"):
                    for i, todo in enumerate(analysis["todos"][:2], start=1):
                        fpath = todo.split(":", 1)[0]
                        tasks.append({
                            "id": f"T{i}",
                            "name": f"Resolve {fpath}",
                            "description": f"Address pending work in {fpath}: {todo}",
                            "priority": "HIGH",
                            "depends_on": [],
                            "owned_files": [fpath],
                            "complexity": "MEDIUM",
                            "risk": "MEDIUM",
                            "acceptance_criteria": [f"{fpath} updated and passes checks"],
                        })
                else:
                    tasks.append({
                        "id": "T1",
                        "name": "Implement goal",
                        "description": structured_goal.goal,
                        "priority": "HIGH",
                        "depends_on": [],
                        "owned_files": analysis.get("source_files", [])[:1] or ["app.py"],
                        "complexity": "MEDIUM",
                        "risk": structured_goal.risk,
                        "acceptance_criteria": structured_goal.completion_criteria,
                    })

                verify_task = {
                    "id": f"T{len(tasks) + 1}",
                    "name": "Verify and test project",
                    "description": "Run project verification and tests.",
                    "priority": "HIGH",
                    "depends_on": [t["id"] for t in tasks],
                    "owned_files": [],
                    "complexity": "LOW",
                    "risk": "LOW",
                    "acceptance_criteria": ["All tests pass"],
                    "verify_cmd": self.verify_cmd or (
                        [sys.executable, "-m", "unittest", "discover", "-s", ".", "-p", "test*.py"]
                        if analysis.get("test_files") else None
                    ),
                }
                tasks.append(verify_task)
                phases = [{
                    "id": "PHASE_0",
                    "name": "Execution",
                    "objective": structured_goal.goal,
                    "dependencies": [],
                    "status": "PENDING",
                    "tasks": tasks,
                }]

        self.store.update_project(phases=phases, current_phase=phases[0]["id"] if phases else "")
        return phases

    @staticmethod
    def resolve_project_from_context(
        *,
        project_hint: str = "",
        workspace_hint: str = "",
        context_engine=None,
    ) -> Dict[str, Any]:
        """Resolve (store, workspace) safely using explicit hints or DesktopContextEngine.

        Never silently creates a folder, never switches workspaces, and never falls
        back to the JARVIS application root. Returns `needs_clarification=True` if uncertain.
        """
        store = PMStore.find_project(project_hint) if project_hint else None
        ws_raw = str(workspace_hint or "").strip()

        if context_engine is not None:
            context_engine.refresh_desktop(capture_screen=False)
            context_engine.refresh_project_and_tasks(project_hint=project_hint)
            if context_engine.ctx.conflicts:
                return {
                    "ok": False,
                    "needs_clarification": True,
                    "reason": context_engine.ctx.conflicts[0],
                }
            if store is None and context_engine.ctx.project.pm_project_id:
                store = PMStore.find_project(context_engine.ctx.project.pm_project_id)
            if not ws_raw and context_engine.ctx.project.workspace_verified:
                ws_raw = context_engine.ctx.project.workspace_path

        if store is None:
            projects = PMStore.list_projects()
            if len(projects) == 1:
                store = PMStore(projects[0]["id"])
            else:
                return {
                    "ok": False,
                    "needs_clarification": True,
                    "reason": "Could not uniquely identify which project you mean. Please specify the project name.",
                }

        if not ws_raw:
            ws_raw = str(store.load_project().get("workspace") or "").strip()
        if not ws_raw:
            return {
                "ok": False,
                "needs_clarification": True,
                "reason": f"No workspace folder is configured for '{store.project_id}'. Please provide the workspace path.",
            }

        ws_p = Path(ws_raw).resolve()
        if not ws_p.exists() or not ws_p.is_dir():
            return {
                "ok": False,
                "needs_clarification": False,
                "reason": f"Configured workspace does not exist: {ws_raw}",
            }
        return {"ok": True, "store": store, "workspace": str(ws_p)}

    def _resolve_executor(self) -> Optional[Callable[[str, dict], dict]]:
        if self.executor_fn is not None:
            return self.executor_fn
        if self.use_live_executor or self.executor_name or self.auto_select_executor:
            live = ExecutorRegistry(player=self.player).select_best(self.executor_name)
            if live is not None and live.is_available():
                def _fn(prompt: str, ctx: dict) -> dict:
                    ws = Path(ctx.get("workdir") or self.workdir)
                    res = live.execute(prompt, ws, task_id=ctx.get("task_id", ""), context=ctx)
                    return {
                        "executed": bool(res.executed),
                        "summary": res.stdout or res.error or f"Status: {res.status}",
                        "output": res.stdout or res.stderr or res.error,
                        "files_changed": list(res.files_changed or []),
                        "error": res.error or "",
                    }
                return _fn
        return None

    @staticmethod
    def _can_run_parallel(phases: List[dict]) -> bool:
        """True if at least two tasks declare disjoint non-empty owned_files."""
        for p in phases:
            owned_sets = []
            for t in p.get("tasks") or []:
                if isinstance(t, dict) and (t.get("owned_files") or t.get("files_to_create")):
                    owned_sets.append(set(t.get("owned_files") or t.get("files_to_create")))
            if len(owned_sets) >= 2:
                for i in range(len(owned_sets)):
                    for j in range(i + 1, len(owned_sets)):
                        if owned_sets[i].isdisjoint(owned_sets[j]):
                            return True
        return False

    def execute_and_complete(
        self,
        goal_text: str,
        *,
        plan_only: bool = False,
        custom_phases: Optional[List[dict]] = None,
        approval_granted: bool = False,
        parallel: bool = True,
        run_existing_tests: bool = False,
    ) -> Dict[str, Any]:
        """Run the full Phase 9 workflow: Goal -> Analyze -> Plan -> Execute -> Audit."""
        sgoal = parse_natural_language_goal(
            goal_text,
            project_name=self.store.load_project().get("name", ""),
            workspace=str(self.workdir),
            parallel_allowed=parallel,
        )
        analysis = self.analyze(run_existing_tests=run_existing_tests)
        phases = self.generate_plan(sgoal, analysis, custom_phases=custom_phases)

        cp = CheckpointManager(self.store)
        dep_check = TaskSelector(self.store, cp).validate_dependencies()
        if not dep_check["valid"]:
            err = "; ".join(dep_check["cycles"] + dep_check["invalid_refs"])
            return {
                "completion_status": "BLOCKED",
                "goal": sgoal.to_dict(),
                "analysis": analysis,
                "phases": phases,
                "error": err,
            }

        if plan_only:
            return {
                "completion_status": "IN_PROGRESS",
                "goal": sgoal.to_dict(),
                "analysis": analysis,
                "phases": phases,
                "plan_ready": True,
            }

        exec_fn = self._resolve_executor()
        use_parallel = parallel and self.max_workers >= 2 and self._can_run_parallel(phases)

        if use_parallel:
            runner = ParallelOrchestrator(
                self.store,
                workdir=self.workdir,
                executor_fn=exec_fn,
                verify_cmd=self.verify_cmd,
                regression_cmd=self.regression_cmd,
                max_workers=self.max_workers,
                max_task_attempts=self.max_task_attempts,
                max_fix_attempts=self.max_fix_attempts,
                player=self.player,
            )
            run_res = runner.run_project(approval_granted=approval_granted)
        else:
            runner = AutonomousRunnerV2(
                self.store,
                executor_fn=exec_fn,
                verify_cmd=self.verify_cmd,
                regression_cmd=self.regression_cmd,
                workdir=str(self.workdir),
                max_task_attempts=self.max_task_attempts,
                max_fix_attempts=self.max_fix_attempts,
                player=self.player,
            )
            run_res = runner.run_project(approval_granted=approval_granted)

        raw_status = str(run_res.get("status") or "FAILED").upper()
        if raw_status == "COMPLETED":
            audit = run_res.get("audit") or ProjectAuditor(
                self.store, cp, workdir=str(self.workdir)
            ).audit(run_final_verify=False)
            final_st = "COMPLETED" if audit.get("passed") else "COMPLETED_WITH_LIMITATIONS"
            return {
                "completion_status": final_st,
                "mode": "parallel" if use_parallel else "sequential",
                "goal": sgoal.to_dict(),
                "analysis": analysis,
                "run_result": run_res,
                "audit": audit,
            }

        if raw_status in ("PAUSED", "CANCELLED"):
            comp_st = "STOPPED"
        elif raw_status in ("BLOCKED", "NEEDS_APPROVAL"):
            comp_st = "BLOCKED"
        else:
            comp_st = "FAILED"

        return {
            "completion_status": comp_st,
            "mode": "parallel" if use_parallel else "sequential",
            "goal": sgoal.to_dict(),
            "analysis": analysis,
            "run_result": run_res,
            "error": run_res.get("error") or run_res.get("reason") or "",
        }
