"""
actions/project_manager.py — JARVIS Autonomous Project Management tool.

Auto-discovered by core.action_loader via the module-level TOOL dict.
Provides voice and text access to the core.pm project-management engine:
  - Creating projects & running the conversational requirements interview
  - Generating specifications & phased roadmaps
  - Generating Antigravity execution prompts
  - Tracking tasks, bugs, lessons learned, and phase/final reports
"""
from __future__ import annotations

import json
import threading
from pathlib import Path
from typing import Any, Dict, Optional

from core.pm import (
    AutonomousRunnerV2,
    BugTracker,
    EnvManager,
    ExecutionTracker,
    ExecutorRegistry,
    LessonsDB,
    PMSession,
    PMStore,
    ParallelOrchestrator,
    PhaseReporter,
    PromptEngine,
)

_RUNNERS: Dict[str, AutonomousRunnerV2] = {}
_PARALLEL_RUNNERS: Dict[str, ParallelOrchestrator] = {}
_RUNNER_LOCK = threading.Lock()


def _adapt_live_executor(live_exec, workdir: str):
    """Adapt an ExecutorInterface instance to TaskExecutor's executor_fn signature."""
    def _fn(prompt: str, ctx: dict) -> dict:
        res = live_exec.execute(
            prompt,
            workdir,
            task_id=ctx.get("task_id", ""),
            context=ctx,
        )
        return {
            "executed": bool(res.executed),
            "summary": res.stdout or res.error or f"Status: {res.status}",
            "output": res.stdout or res.stderr or res.error,
            "files_changed": list(res.files_changed or []),
            "error": res.error or "",
        }
    return _fn


def _get_runner(
    store: PMStore,
    player=None,
    *,
    workdir: Optional[str] = None,
    verify_cmd: Optional[list] = None,
    use_dev_agent: Optional[bool] = None,
) -> AutonomousRunnerV2:
    with _RUNNER_LOCK:
        r = _RUNNERS.get(store.project_id)
        if r is None:
            r = AutonomousRunnerV2(
                store,
                workdir=workdir,
                verify_cmd=verify_cmd,
                use_dev_agent=bool(use_dev_agent) if use_dev_agent is not None else False,
                player=player,
            )
            _RUNNERS[store.project_id] = r
        else:
            if player is not None:
                r.monitor.player = player
            if workdir is not None:
                r.executor.workdir = workdir
                r.verifier.workdir = workdir
            if verify_cmd is not None:
                r.verifier.default_verify_cmd = list(verify_cmd)
            if use_dev_agent is not None:
                r.executor.use_dev_agent = bool(use_dev_agent)
        return r


def _log(player, text: str) -> None:
    if player is not None:
        try:
            player.write_log(f"JARVIS: {text}")
        except Exception:
            pass


def _show(player, title: str, text: str) -> None:
    if player is not None:
        try:
            player.show_content(title, text)
        except Exception:
            pass


def _resolve_store(project: str) -> Optional[PMStore]:
    if not project:
        projects = PMStore.list_projects()
        if len(projects) == 1:
            return PMStore(projects[0]["id"])
        return None
    return PMStore.find_project(project)


def project_manager(parameters: dict, player=None, session_memory=None) -> str:
    """Handle project management actions safely without raising."""
    try:
        if not isinstance(parameters, dict):
            parameters = {}
        action = str(parameters.get("action", "status")).strip().lower()
        project_ref = str(parameters.get("project", "")).strip()

        if action == "list":
            projects = PMStore.list_projects()
            if not projects:
                return "Sir, there are no managed projects yet. Say 'create a project' to start one."
            lines = [f"- {p['name']} ({p['id']}) — {p['status']} / {p['phase']}" for p in projects]
            _show(player, "Managed Projects", "\n".join(lines))
            return f"Sir, you have {len(projects)} managed project(s): " + ", ".join(p["name"] for p in projects) + "."

        if action == "create":
            name = str(parameters.get("name") or project_ref or "").strip()
            goal = str(parameters.get("goal") or parameters.get("description") or "").strip()
            if not name:
                return "Sir, please tell me the project name so I can create it."
            if not goal:
                goal = f"Build {name}"
            store = PMStore.create_project(name, goal)
            env_mode = str(parameters.get("env_mode", "AUTO_DETECT")).strip().upper()
            EnvManager(store).setup_environment(env_mode)
            session = PMSession(store)
            group, question = session.get_next_question()
            _show(player, f"New Project: {name}", f"Goal: {goal}\n\n{question}")
            _log(player, f"Created project '{name}' ({store.project_id}). Starting requirements interview ({group}).")
            return (
                f"Sir, I've created project {name} and set up its workspace. "
                f"Let's start the requirements interview with {group}: {question}"
            )

        store = _resolve_store(project_ref)
        if store is None:
            return "Sir, I couldn't find that project. Please specify the project name or create one first."

        session = PMSession(store)

        if action == "status":
            summary = session.project_summary()
            bugs = BugTracker(store).summary()
            tasks = ExecutionTracker(store).summary()
            text = (
                f"Project: {summary['name']} ({summary['id']})\n"
                f"Goal: {summary['goal']}\n"
                f"Status: {summary['status']} | Current Phase: {summary['current_phase']}\n"
                f"Progress: {summary['progress_pct']}% ({summary['phases_done']}/{summary['phases_total']} phases)\n"
                f"Tasks: {tasks['total']} total ({tasks['COMPLETED']} completed, {tasks['IN_PROGRESS']} in progress)\n"
                f"Open Bugs: {bugs['open']} (Critical: {bugs['critical']}, High: {bugs['high']})"
            )
            _show(player, f"Project Status: {summary['name']}", text)
            return (
                f"Sir, {summary['name']} is in {summary['status']} on {summary['current_phase']}, "
                f"{summary['progress_pct']}% complete with {bugs['open']} open bug(s)."
            )

        if action == "env":
            env_mgr = EnvManager(store)
            mode = str(parameters.get("mode", "")).strip().upper()
            if mode:
                env_mgr.setup_environment(mode)
            desc = env_mgr.describe()
            _show(player, "Development Environment", desc)
            env = env_mgr.get_environment()
            return f"Sir, the active environment for this project is {env.get('name', 'Standard Antigravity')}."

        if action == "interview":
            group = str(parameters.get("group", "")).strip().lower() or session.current_interview_group()
            if group == "done":
                return "Sir, the requirements interview is already complete. You can now generate the specification."
            skip = bool(parameters.get("skip", False))
            answer = str(parameters.get("answer", "")).strip()
            if skip:
                next_q = session.skip_group(group)
            elif answer:
                next_q = session.record_answer(group, answer)
            else:
                _, q = session.get_next_question()
                _show(player, f"Requirements: {group}", q)
                return f"Sir, for {group}: {q}"

            if not next_q:
                _show(player, "Requirements Complete", session.requirements_summary())
                return "Sir, all requirement groups are complete. Ready to generate the project specification."
            next_group = session.current_interview_group()
            _show(player, f"Requirements: {next_group}", next_q)
            return f"Got it. Next, {next_group}: {next_q}"

        if action == "spec":
            generate = bool(parameters.get("generate", True))
            proj = store.load_project()
            if not generate and proj.get("specification"):
                spec_txt = json.dumps(proj["specification"], indent=2, ensure_ascii=False)
                _show(player, "Project Specification", spec_txt)
                return f"Sir, I've displayed the specification for {proj.get('name')}."

            if player is not None and not parameters.get("sync", False):
                def _run_spec():
                    spec = session.generate_specification()
                    _show(player, "Project Specification", json.dumps(spec, indent=2, ensure_ascii=False))
                    _log(player, f"Specification generated for {proj.get('name')}.")
                threading.Thread(target=_run_spec, daemon=True).start()
                return f"Sir, I'm generating the project specification for {proj.get('name')} in the background."
            spec = session.generate_specification()
            return f"Sir, specification generated for {spec.get('project_name', proj.get('name'))}."

        if action == "roadmap":
            generate = bool(parameters.get("generate", True))
            proj = store.load_project()
            if not generate and proj.get("phases"):
                _show(player, "Project Roadmap", json.dumps(proj["phases"], indent=2, ensure_ascii=False))
                return f"Sir, {proj.get('name')} has {len(proj['phases'])} phases in its roadmap."

            if player is not None and not parameters.get("sync", False):
                def _run_roadmap():
                    phases = session.generate_roadmap()
                    _show(player, "Project Roadmap", json.dumps(phases, indent=2, ensure_ascii=False))
                    _log(player, f"Roadmap generated with {len(phases)} phases.")
                threading.Thread(target=_run_roadmap, daemon=True).start()
                return f"Sir, I'm building the phased roadmap for {proj.get('name')} in the background."
            phases = session.generate_roadmap()
            return f"Sir, roadmap generated with {len(phases)} phases."

        if action == "prompt":
            phase_id = str(parameters.get("phase_id") or store.load_project().get("current_phase", "PHASE_0")).strip()
            task_name = str(parameters.get("task_name", "")).strip()
            task_desc = str(parameters.get("task_description", "")).strip()
            engine = PromptEngine(store)
            if task_name:
                prompt = engine.generate_task_prompt(task_name, task_desc or task_name, phase_id)
            else:
                prompt = engine.generate_phase_prompt(phase_id)
            _show(player, f"Prompt: {phase_id}", prompt)
            return f"Sir, I've generated the Antigravity prompt for {phase_id} and displayed it on screen."

        if action == "advance_phase":
            phase_id = str(parameters.get("phase_id") or store.load_project().get("current_phase", "")).strip()
            status = str(parameters.get("status", "COMPLETED")).strip().upper()
            res = session.advance_phase(phase_id, status)
            if not res:
                return f"Sir, phase {phase_id} was not found in the roadmap."
            return f"Sir, {phase_id} is now marked {status}."

        if action == "report_bug":
            title = str(parameters.get("title", "")).strip()
            desc = str(parameters.get("description", "")).strip()
            if not title:
                return "Sir, please provide a bug title."
            sev = str(parameters.get("severity", "MEDIUM")).strip().upper()
            bug = BugTracker(store).report(
                title,
                desc or title,
                sev,
                phase=str(parameters.get("phase_id", "")),
                root_cause=str(parameters.get("root_cause", "")),
                fix_strategy=str(parameters.get("fix_strategy", "")),
            )
            return f"Sir, logged {bug['id']} ({bug['severity']}): {bug['title']}."

        if action == "list_bugs":
            bt = BugTracker(store)
            _show(player, "Bug Tracker", bt.format_bug_list())
            s = bt.summary()
            return f"Sir, there are {s['open']} open bugs out of {s['total']} total."

        if action == "update_bug":
            bug_id = str(parameters.get("bug_id", "")).strip()
            status = str(parameters.get("status", "")).strip().upper()
            bt = BugTracker(store)
            if status == "FIXED":
                res = bt.mark_fixed(bug_id, str(parameters.get("fix_description", "")))
            elif status == "VERIFIED":
                res = bt.verify(bug_id, str(parameters.get("evidence", "Verified")))
            elif status == "INVESTIGATING":
                res = bt.investigate(
                    bug_id,
                    str(parameters.get("root_cause", "")),
                    str(parameters.get("fix_strategy", "")),
                )
            elif status == "FIXING":
                res = bt.start_fix(bug_id)
            else:
                res = store.update_bug(bug_id, status=status or "OPEN")
            if not res:
                return f"Sir, bug {bug_id} was not found."
            return f"Sir, {bug_id} is now {res['status']}."

        if action == "record_lesson":
            failure = str(parameters.get("failure", "")).strip()
            root_cause = str(parameters.get("root_cause", "")).strip()
            correction = str(parameters.get("corrective_action", "")).strip()
            verification = str(parameters.get("verification", "")).strip()
            lesson = str(parameters.get("reusable_lesson", "")).strip()
            conf = str(parameters.get("confidence", "MEDIUM")).strip().upper()
            if not (failure and lesson):
                return "Sir, I need at least the failure description and reusable lesson."
            rec = LessonsDB(store).record(failure, root_cause, correction, verification, lesson, conf)
            return f"Sir, recorded {rec['id']} with {rec['confidence']} confidence."

        if action == "list_lessons":
            ldb = LessonsDB(store)
            _show(player, "Lessons Learned", ldb.format_lessons())
            count = len(store.load_lessons())
            return f"Sir, there are {count} lesson(s) recorded for this project."

        if action == "phase_report":
            phase_id = str(parameters.get("phase_id") or store.load_project().get("current_phase", "PHASE_0")).strip()
            status = str(parameters.get("status", "COMPLETED")).strip().upper()
            work_done = str(parameters.get("work_done", "Phase work completed.")).strip()
            rep = PhaseReporter(store).phase_report(
                phase_id=phase_id,
                status=status,
                work_done=work_done,
                files_changed=parameters.get("files_changed", []) or [],
                tests_run=str(parameters.get("tests_run", "None")),
                test_results=str(parameters.get("test_results", "Not run")),
                bugs_found=parameters.get("bugs_found", []) or [],
                bugs_fixed=parameters.get("bugs_fixed", []) or [],
                remaining=str(parameters.get("remaining", "")),
            )
            _show(player, f"Phase Report: {phase_id}", rep)
            return f"Sir, generated and saved the phase report for {phase_id}."

        if action == "final_report":
            rep = PhaseReporter(store).final_report(
                features_implemented=parameters.get("features_implemented", []) or [],
                final_status=str(parameters.get("final_status", "COMPLETE WITH LIMITATIONS")),
                recommendation=str(parameters.get("recommendation", "READY FOR TESTING")),
                limitations=str(parameters.get("limitations", "")),
            )
            _show(player, "Final Project Report", rep)
            return "Sir, the final project completion report has been generated and saved."

        if action == "run_status":
            runner = _get_runner(store, player)
            st = runner.load_state()
            prog = runner.get_progress()
            _show(player, "Runner Status", json.dumps({"progress": prog, "checkpoint": st}, indent=2))
            return (
                f"Sir, runner status for {store.project_id} is {st.get('status')} "
                f"on {st.get('current_phase') or 'none'} "
                f"({prog.get('completed_tasks', 0)}/{prog.get('total_tasks', 0)} tasks completed)."
            )

        if action == "pause_run":
            st = _get_runner(store, player).pause()
            return f"Sir, paused execution for {store.project_id} (status: {st.get('status')})."

        if action == "resume_run":
            st = _get_runner(store, player).resume()
            return f"Sir, resumed execution for {store.project_id} (status: {st.get('status')})."

        if action == "cancel_run":
            st = _get_runner(store, player).cancel()
            return f"Sir, cancelled execution for {store.project_id} (status: {st.get('status')})."

        if action == "recover_run":
            st = _get_runner(store, player).recover()
            return f"Sir, recovered checkpoint for {store.project_id} (status: {st.get('status')})."

        if action == "stop_after_task":
            st = _get_runner(store, player).stop_after_current_task()
            return f"Sir, scheduled clean stop after the current task for {store.project_id}."

        if action == "run_parallel":
            workspace = str(
                parameters.get("workspace")
                or parameters.get("workdir")
                or store.load_project().get("workspace")
                or ""
            ).strip()
            if not workspace:
                return "Sir, run_parallel requires a 'workdir' or 'workspace' path for isolated worker execution."
            ws_p = Path(workspace).resolve()
            if not ws_p.exists() or not ws_p.is_dir():
                return f"Sir, workspace does not exist: {workspace}"
            workspace = str(ws_p)
            store.update_project(workspace=workspace)
            approval = bool(parameters.get("approval_granted", False))
            use_live = bool(parameters.get("use_live_executor", False))
            exec_name = str(parameters.get("executor_name", "")).strip()
            exec_fn = None
            if use_live or exec_name:
                live_exec = ExecutorRegistry(player=player).select_best(exec_name)
                if live_exec is not None:
                    exec_fn = lambda prompt, ctx: _adapt_live_executor(live_exec, ctx["workdir"])(prompt, ctx)
            with _RUNNER_LOCK:
                pr = _PARALLEL_RUNNERS.get(store.project_id)
                if pr is None or str(pr.base_workdir) != workspace:
                    pr = ParallelOrchestrator(
                        store,
                        workdir=workspace,
                        executor_fn=exec_fn,
                        verify_cmd=parameters.get("verify_cmd"),
                        regression_cmd=parameters.get("regression_cmd"),
                        use_dev_agent=bool(parameters.get("use_dev_agent", False)),
                        player=player,
                    )
                    _PARALLEL_RUNNERS[store.project_id] = pr
            if player is not None and not parameters.get("sync", False):
                if not pr.start_background(approval_granted=approval):
                    return f"Sir, a parallel runner is already active for {store.project_id}."
                return f"Sir, started two-worker parallel execution for {store.project_id} in the background."
            res = pr.run_project(approval_granted=approval)
            return f"Sir, parallel execution for {store.project_id} finished with status {res.get('status')}."

        if action in ("parallel_status", "worker_status", "task_board"):
            with _RUNNER_LOCK:
                pr = _PARALLEL_RUNNERS.get(store.project_id)
            if pr is None:
                return f"Sir, no parallel run has been initialized for {store.project_id}."
            if action == "worker_status":
                wid = str(parameters.get("worker_id") or "worker-a").strip()
                w = pr.view_worker(wid)
                _show(player, f"Worker Status: {wid}", json.dumps(w, indent=2))
                return f"Sir, {wid} is currently {w.get('state') if w else 'unknown'}."
            if action == "task_board":
                board = pr.view_task_board()
                _show(player, "Shared Task Board", json.dumps(board, indent=2))
                return f"Sir, the task board has {len(board)} task(s)."
            info = {
                "workers": {wid: pr.view_worker(wid) for wid in ("worker-a", "worker-b")},
                "integration": pr.view_integration_progress(),
                "conflicts": pr.view_conflicts(),
            }
            _show(player, "Parallel Execution Status", json.dumps(info, indent=2))
            return f"Sir, integration status for {store.project_id} is {info['integration'].get('status')}."

        if action in ("plan_project", "complete_project"):
            from core.pm import ProjectCompletionEngine
            ws = str(
                parameters.get("workspace")
                or parameters.get("workdir")
                or store.load_project().get("workspace")
                or ""
            ).strip()
            if not ws:
                resolved = ProjectCompletionEngine.resolve_project_from_context(
                    project_hint=store.project_id,
                )
                if not resolved.get("ok"):
                    return f"Sir, {resolved.get('reason', 'please provide a valid workspace folder first.')}"
                ws = resolved["workspace"]
            goal_text = str(parameters.get("goal") or store.load_project().get("goal") or "Complete project").strip()
            eng = ProjectCompletionEngine(
                store,
                workdir=ws,
                executor_name=str(parameters.get("executor_name", "")).strip(),
                use_live_executor=bool(parameters.get("use_live_executor", False)),
                auto_select_executor=bool(parameters.get("auto_select_executor", False)),
                verify_cmd=parameters.get("verify_cmd"),
                regression_cmd=parameters.get("regression_cmd"),
                player=player,
            )
            res = eng.execute_and_complete(
                goal_text,
                plan_only=(action == "plan_project"),
                approval_granted=bool(parameters.get("approval_granted", False)),
                parallel=bool(parameters.get("parallel", True)),
            )
            _show(player, f"Completion: {store.project_id}", json.dumps(res, indent=2, default=str)[:3800])
            return f"Sir, {action} for {store.project_id} finished with status {res.get('completion_status')}."

        if action == "blockers":
            runner = _get_runner(store, player)
            cp = runner.load_state()
            blocked_tasks = list(cp.get("blocked_tasks") or [])
            open_bugs = BugTracker(store).open_bugs()
            err = str(cp.get("error") or "")
            if not blocked_tasks and not open_bugs and not err:
                return f"Sir, there are no blockers recorded for {store.project_id}."
            parts = []
            if blocked_tasks:
                parts.append(f"Blocked tasks: {', '.join(blocked_tasks)}")
            if open_bugs:
                parts.append(f"Open bugs: {', '.join(b.get('id', '?') for b in open_bugs)}")
            if err:
                parts.append(f"Latest error: {err}")
            msg = " | ".join(parts)
            _show(player, f"Blockers: {store.project_id}", msg)
            return f"Sir, blockers for {store.project_id}: {msg}"

        if action == "audit_project":
            from core.pm import ProjectAuditor
            runner = _get_runner(store, player, workdir=parameters.get("workdir") or parameters.get("workspace"))
            audit = ProjectAuditor(store, runner.checkpoint, runner.verifier, workdir=runner.verifier.workdir).audit()
            _show(player, "Final Project Audit", audit["report"])
            return f"Sir, final project audit for {store.project_id} finished: {audit['final_status']}."

        if action == "executors":
            summary = ExecutorRegistry(player=player).summary()
            _show(player, "Available Executors", json.dumps(summary, indent=2))
            avail = [e["name"] for e in summary if e.get("available")]
            return f"Sir, available live executors: {', '.join(avail) if avail else 'none'}."

        if action == "set_workspace":
            ws_raw = str(parameters.get("workspace") or parameters.get("workdir") or "").strip()
            if not ws_raw:
                return "Sir, please provide a workspace folder path."
            ws_path = Path(ws_raw).resolve()
            if not ws_path.exists() or not ws_path.is_dir():
                return f"Sir, workspace does not exist: {ws_raw}"
            store.update_project(workspace=str(ws_path))
            return f"Sir, workspace for {store.project_id} is now set to {ws_path}."

        if action == "analyze_workspace":
            from core.pm.control_center import ProjectControlCenterService
            info = ProjectControlCenterService.analyze_workspace(store.project_id)
            _show(player, f"Workspace Analysis: {store.project_id}", json.dumps(info, indent=2))
            return (
                f"Sir, analyzed {info['workspace']}: {len(info['source_files'])} source file(s), "
                f"{len(info['test_files'])} test file(s)."
            )

        if action in ("run_phase", "run_project"):
            phase_id = str(parameters.get("phase_id") or store.load_project().get("current_phase", "PHASE_0")).strip()
            approval = bool(parameters.get("approval_granted", False))
            workspace = str(
                parameters.get("workspace")
                or parameters.get("workdir")
                or store.load_project().get("workspace")
                or ""
            ).strip()
            if workspace:
                ws_p = Path(workspace).resolve()
                if not ws_p.exists() or not ws_p.is_dir():
                    return f"Sir, workspace does not exist: {workspace}"
                workspace = str(ws_p)
                store.update_project(workspace=workspace)
            use_live = bool(parameters.get("use_live_executor", False))
            exec_name = str(parameters.get("executor_name", "")).strip()
            runner = _get_runner(
                store,
                player,
                workdir=workspace or None,
                verify_cmd=parameters.get("verify_cmd"),
                use_dev_agent=parameters.get("use_dev_agent"),
            )
            if use_live or exec_name:
                if not workspace:
                    return "Sir, a valid workspace folder is required for live executor execution."
                live_exec = ExecutorRegistry(player=player).select_best(exec_name)
                if live_exec is not None:
                    runner.executor._executor_fn = _adapt_live_executor(
                        live_exec,
                        workspace,
                    )
            if action == "run_project":
                if player is not None and not parameters.get("sync", False):
                    started = runner.start_background(None, approval_granted=approval)
                    if not started:
                        return f"Sir, an autonomous runner is already active for {store.project_id}."
                    return f"Sir, started autonomous project execution for {store.project_id} in the background."
                res = runner.run_project(approval_granted=approval)
                return f"Sir, project {store.project_id} finished with status {res.get('status')}."

            if player is not None and not parameters.get("sync", False):
                started = runner.start_background(phase_id, approval_granted=approval)
                if not started:
                    return f"Sir, a phase runner is already active for {store.project_id}."
                return f"Sir, started {phase_id} execution in the background."
            res = runner.run_phase(phase_id, approval_granted=approval)
            return f"Sir, {phase_id} finished with status {res.get('status')}."

        return f"Sir, unknown project_manager action '{action}'."
    except Exception as exc:
        return f"Sir, project_manager encountered an error: {exc}"


TOOL = {
    "name": "project_manager",
    "description": (
        "Autonomous Project Manager for planning, analyzing, executing, and completing software projects. "
        "Supports context-aware project/workspace resolution, analyzing existing workspaces, planning, "
        "autonomous completion (with optional parallel workers and live executors like agy_cli), "
        "reporting blockers, pause/resume/cancel/recovery, bug tracking, and final audits."
    ),
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "action": {
                "type": "STRING",
                "description": (
                    "Operation: 'create', 'list', 'status', 'set_workspace', 'analyze_workspace', "
                    "'plan_project', 'complete_project', 'blockers', 'audit_project', 'executors', "
                    "'run_phase', 'run_project', 'run_parallel', 'run_status', 'pause_run', "
                    "'resume_run', 'stop_after_task', 'cancel_run', 'recover_run', 'env', "
                    "'interview', 'spec', 'roadmap', 'prompt', 'advance_phase', 'report_bug', "
                    "'list_bugs', 'update_bug', 'record_lesson', 'list_lessons', 'phase_report', "
                    "or 'final_report'."
                ),
            },
            "project": {"type": "STRING", "description": "Project name or ID"},
            "workspace": {"type": "STRING", "description": "Existing project workspace folder path"},
            "workdir": {"type": "STRING", "description": "Alias for workspace folder path"},
            "name": {"type": "STRING", "description": "New project name (for create)"},
            "goal": {"type": "STRING", "description": "Project goal / natural-language task (for create, plan_project, complete_project)"},
            "auto_select_executor": {"type": "BOOLEAN", "description": "Auto-select best available live executor (e.g. agy_cli) for complete_project"},
            "use_live_executor": {"type": "BOOLEAN", "description": "Use live executor registry for execution"},
            "executor_name": {"type": "STRING", "description": "Specific executor name such as agy_cli"},
            "approval_granted": {"type": "BOOLEAN", "description": "Grant approval for gated/high-risk tasks"},
            "parallel": {"type": "BOOLEAN", "description": "Allow parallel workers when tasks have disjoint owned_files"},
            "sync": {"type": "BOOLEAN", "description": "Run synchronously instead of background thread"},
            "answer": {"type": "STRING", "description": "User answer for requirements interview"},
            "group": {"type": "STRING", "description": "Interview group name"},
            "skip": {"type": "BOOLEAN", "description": "Skip current interview group"},
            "phase_id": {"type": "STRING", "description": "Phase ID such as PHASE_0, PHASE_1"},
            "status": {"type": "STRING", "description": "New status for phase, bug, or report"},
            "task_name": {"type": "STRING", "description": "Task name for prompt generation"},
            "task_description": {"type": "STRING", "description": "Task description for prompt generation"},
            "title": {"type": "STRING", "description": "Bug title"},
            "description": {"type": "STRING", "description": "Bug or project description"},
            "severity": {"type": "STRING", "description": "Bug severity: CRITICAL, HIGH, MEDIUM, LOW"},
            "bug_id": {"type": "STRING", "description": "Bug ID e.g. BUG-0001"},
            "mode": {"type": "STRING", "description": "Environment mode: AUTO_DETECT, STANDARD_ANTIGRAVITY, MANUAL"},
        },
        "required": ["action"],
    },
    "handler": project_manager,
}
