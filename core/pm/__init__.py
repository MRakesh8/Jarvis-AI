"""
core/pm — JARVIS Project Management System
==========================================

This package provides the full autonomous project-management lifecycle:

    IDEA → REQUIREMENTS → SPECIFICATION → ARCHITECTURE → ROADMAP
         → PROMPT GENERATION → EXECUTION TRACKING → TESTING
         → BUG TRACKING → VERIFICATION → LESSONS LEARNED
         → PHASE REPORTING → FINAL AUDIT

Public surface:
    from core.pm import PMStore, PMSession, PromptEngine, BugTracker,
                        LessonsDB, PhaseReporter, EnvManager
"""
from core.pm.store             import PMStore
from core.pm.session           import PMSession
from core.pm.prompt_engine     import PromptEngine
from core.pm.bug_tracker       import BugTracker
from core.pm.lessons           import LessonsDB
from core.pm.reporter          import PhaseReporter
from core.pm.env_manager       import EnvManager
from core.pm.execution         import ExecutionTracker
from core.pm.execution_result  import ExecutionResult
from core.pm.executor_interface import ExecutorInterface
from core.pm.executor_adapter  import AgyCliExecutor, DevAgentExecutor
from core.pm.executor_registry import ExecutorRegistry
from core.pm.runner            import AutonomousRunner
from core.pm.autonomous_runner import AutonomousRunnerV2, TaskSelector
from core.pm.checkpoint_manager import CheckpointManager
from core.pm.task_executor     import TaskExecutor, TaskPromptBuilder, SnapshotDiff
from core.pm.verification_engine import VerificationEngine
from core.pm.bug_fix_loop      import BugFixLoop
from core.pm.progress_monitor  import ProgressMonitor
from core.pm.project_auditor   import ProjectAuditor
from core.pm.multi_agent       import (
    WORKER_STATES,
    MasterOrchestratorInterface,
    SharedTaskBoard,
    TaskBoardEntry,
    WorkerAgentInterface,
    WorkerStatus,
    WorkspaceIsolationPolicy,
)
from core.pm.workspace_isolator import WorkspaceIsolator
from core.pm.parallel_runner    import ParallelOrchestrator
from core.pm.control_center     import ProjectControlCenterService
from core.pm.completion_engine  import ProjectCompletionEngine, StructuredGoal, parse_natural_language_goal

__all__ = [
    "PMStore", "PMSession", "PromptEngine",
    "BugTracker", "LessonsDB", "PhaseReporter", "EnvManager",
    "ExecutionTracker", "ExecutionResult", "ExecutorInterface",
    "AgyCliExecutor", "DevAgentExecutor", "ExecutorRegistry",
    "AutonomousRunner", "AutonomousRunnerV2", "TaskSelector",
    "CheckpointManager", "TaskExecutor", "TaskPromptBuilder", "SnapshotDiff",
    "VerificationEngine", "BugFixLoop", "ProgressMonitor",
    "ProjectAuditor", "SharedTaskBoard", "TaskBoardEntry", "WorkerStatus", "WORKER_STATES",
    "WorkspaceIsolationPolicy", "WorkerAgentInterface", "MasterOrchestratorInterface",
    "WorkspaceIsolator", "ParallelOrchestrator", "ProjectControlCenterService",
    "ProjectCompletionEngine", "StructuredGoal", "parse_natural_language_goal",
]
