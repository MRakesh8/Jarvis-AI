"""
core/pm/prompt_engine.py — Antigravity prompt generator.

Generates precise, complete prompts for every development task.
Every prompt includes:
  - Project context
  - Current state
  - Exact task
  - Requirements
  - Constraints
  - Implementation guidance
  - Acceptance criteria
  - Testing requirements
  - Expected output/report format

Prompts are stored to disk so they can be re-used or reviewed.
"""
from __future__ import annotations

import json
from datetime import datetime
from pathlib import Path
from typing import Optional

from core.pm.store import PMStore
from core.pm.lessons import LessonsDB


class PromptEngine:
    """Generates structured Antigravity development prompts."""

    def __init__(self, store: PMStore):
        self.store = store

    def generate_task_prompt(
        self,
        task_name:       str,
        task_description: str,
        phase_id:        str,
        *,
        requirements:    Optional[list] = None,
        constraints:     Optional[list] = None,
        impl_guidance:   Optional[str] = None,
        acceptance:      Optional[list] = None,
        testing:         Optional[list] = None,
        files_to_create: Optional[list] = None,
        files_to_modify: Optional[list] = None,
        context_extra:   Optional[str] = None,
    ) -> str:
        """Generate a complete, specific Antigravity prompt for a task."""
        project = self.store.load_project()
        spec    = project.get("specification", {})
        phases  = project.get("phases", [])

        # Find current phase
        phase_data = next((p for p in phases if p.get("id") == phase_id), {})

        # Build completed phases summary
        completed = [p.get("name", p.get("id", "")) for p in phases if p.get("status") == "COMPLETED"]
        completed_str = ", ".join(completed) if completed else "None yet"

        # Build the prompt
        lines = [
            "=" * 70,
            f"JARVIS PROJECT MANAGEMENT SYSTEM — TASK PROMPT",
            f"Generated: {datetime.now().isoformat(timespec='seconds')}",
            "=" * 70,
            "",
            "## PROJECT CONTEXT",
            f"- **Project:**        {project.get('name', 'Unknown')}",
            f"- **Goal:**           {project.get('goal', '')}",
            f"- **Phase:**          {phase_id} — {phase_data.get('name', '')}",
            f"- **Phase Objective:**{phase_data.get('objective', '')}",
            f"- **Completed Phases:**{completed_str}",
            "",
        ]

        # Spec summary
        if spec:
            lines += [
                "## SPECIFICATION SUMMARY",
                f"- **Objective:**  {spec.get('objective', '')}",
                f"- **Platform:**   {spec.get('platform', '')}",
                f"- **Tech Stack:** {json.dumps(spec.get('tech_stack', {}), ensure_ascii=False)}",
                "",
            ]

        # Task
        lines += [
            "## TASK",
            f"**{task_name}**",
            "",
            task_description,
            "",
        ]

        # Requirements
        if requirements:
            lines += ["## REQUIREMENTS"]
            for r in requirements:
                lines.append(f"- {r}")
            lines.append("")

        # Constraints
        base_constraints = [
            "Do NOT break existing voice session, UI, actions, memory, or provider functionality.",
            "Do NOT create Qt widgets from worker threads — use player.show_content() / player.write_log().",
            "Do NOT edit config/api_keys.json directly — use memory.config_manager.",
            "Do NOT add new dependencies without explicit approval.",
            "Do NOT use hardcoded model names — import from core.gemini and use gemini.FAST / gemini.SMART.",
            "All new files must be in the correct module location per the existing architecture.",
        ]
        all_constraints = base_constraints + (constraints or [])
        lines += ["## CONSTRAINTS"]
        for c in all_constraints:
            lines.append(f"- {c}")
        lines.append("")

        # Implementation guidance
        if impl_guidance:
            lines += [
                "## IMPLEMENTATION GUIDANCE",
                impl_guidance,
                "",
            ]

        # Files
        if files_to_create:
            lines += ["## FILES TO CREATE"]
            for f in files_to_create:
                lines.append(f"- `{f}`")
            lines.append("")

        if files_to_modify:
            lines += ["## FILES TO MODIFY"]
            for f in files_to_modify:
                lines.append(f"- `{f}`")
            lines.append("")

        # Acceptance criteria
        if acceptance:
            lines += ["## ACCEPTANCE CRITERIA"]
            for a in acceptance:
                lines.append(f"- {a}")
            lines.append("")

        # Testing
        if testing:
            lines += ["## TESTING REQUIREMENTS"]
            for t in testing:
                lines.append(f"- {t}")
            lines.append("")

        # Extra context & high-confidence lessons
        lessons_block = LessonsDB(self.store).lessons_for_prompt_injection()
        if lessons_block:
            lines += [lessons_block, ""]

        if context_extra:
            lines += ["## ADDITIONAL CONTEXT", context_extra, ""]

        # Output format
        lines += [
            "## REQUIRED OUTPUT REPORT",
            "When complete, provide a report with these sections:",
            "1. **Summary** — what was implemented",
            "2. **Files Changed** — list every file created or modified",
            "3. **Implementation Details** — key decisions and approach",
            "4. **Tests Executed** — commands run and their output",
            "5. **Results** — did it work? Evidence",
            "6. **Errors Encountered** — any errors and how resolved",
            "7. **Remaining Work** — anything not completed and why",
            "8. **Acceptance Criteria Status** — PASS / FAIL / PARTIAL for each criterion",
            "",
            "=" * 70,
        ]

        prompt = "\n".join(lines)

        # Save to store
        task = self.store.add_task({
            "phase":       phase_id,
            "name":        task_name,
            "description": task_description,
            "status":      "PENDING",
        })
        self.store.save_prompt(task["id"], prompt)

        return prompt

    def generate_bug_fix_prompt(
        self,
        bug_id:        str,
        bug_title:     str,
        description:   str,
        root_cause:    str,
        affected_files: list,
        fix_strategy:  str,
    ) -> str:
        """Generate a focused bug-fix prompt."""
        project = self.store.load_project()
        lines = [
            "=" * 70,
            f"JARVIS — BUG FIX PROMPT",
            f"Generated: {datetime.now().isoformat(timespec='seconds')}",
            "=" * 70,
            "",
            "## BUG CONTEXT",
            f"- **Bug ID:**       {bug_id}",
            f"- **Title:**        {bug_title}",
            f"- **Project:**      {project.get('name', '')}",
            "",
            "## DESCRIPTION",
            description,
            "",
            "## ROOT CAUSE",
            root_cause,
            "",
            "## AFFECTED FILES",
        ]
        for f in affected_files:
            lines.append(f"- `{f}`")
        lines += [
            "",
            "## FIX STRATEGY",
            fix_strategy,
            "",
            "## CONSTRAINTS",
            "- Fix ONLY what is described. Do not refactor unrelated code.",
            "- Do not change function signatures that other modules depend on.",
            "- Do not add new dependencies.",
            "- After fixing, run all relevant tests to confirm no regressions.",
            "",
            "## REQUIRED OUTPUT",
            "1. Files changed (with diffs or descriptions)",
            "2. Test results confirming the fix",
            "3. Regression test results",
            "4. Confirmation the bug is resolved",
            "",
            "=" * 70,
        ]
        return "\n".join(lines)

    def generate_phase_prompt(self, phase_id: str) -> str:
        """Generate the master prompt for an entire phase."""
        project = self.store.load_project()
        phases = project.get("phases", [])
        spec = project.get("specification", {})
        phase = next((p for p in phases if p.get("id") == phase_id), {})

        if not phase:
            return f"Phase {phase_id} not found in project roadmap."

        tasks_str = "\n".join(f"  {i+1}. {t}" for i, t in enumerate(phase.get("tasks", [])))
        ac_str    = "\n".join(f"  - {a}" for a in phase.get("acceptance_criteria", []))
        testing_str = "\n".join(f"  - {t}" for t in phase.get("testing_requirements", []))

        lines = [
            "=" * 70,
            f"JARVIS — PHASE EXECUTION PROMPT",
            f"Phase: {phase_id} — {phase.get('name', '')}",
            f"Generated: {datetime.now().isoformat(timespec='seconds')}",
            "=" * 70,
            "",
            "## PROJECT CONTEXT",
            f"**Project:** {project.get('name', '')}",
            f"**Goal:** {project.get('goal', '')}",
            "",
            "## PHASE OBJECTIVE",
            phase.get("objective", ""),
            "",
            "## TASKS",
            tasks_str or "  (No tasks defined — use your judgment based on the objective)",
            "",
            "## ACCEPTANCE CRITERIA",
            ac_str or "  (Complete all tasks described above)",
            "",
            "## TESTING REQUIREMENTS",
            testing_str or "  (Run appropriate tests for all implemented functionality)",
            "",
            "## CONSTRAINTS",
            "  - Do not break existing JARVIS functionality",
            "  - Follow existing code architecture (core/, actions/, plugins/, gui/)",
            "  - Use core.gemini for all LLM calls",
            "  - Use player.write_log() / player.show_content() — no Qt from worker threads",
            "",
            "## RISKS",
        ]
        for r in phase.get("risks", ["None identified"]):
            lines.append(f"  - {r}")
        lines += [
            "",
            "## REQUIRED OUTPUT REPORT",
            "1. Summary of work done",
            "2. All files created or modified",
            "3. Test results (actual output, not just 'passed')",
            "4. Bugs found and their status",
            "5. Acceptance criteria: PASS / FAIL / PARTIAL for each",
            "6. Remaining work if any",
            "7. Recommendation for next phase",
            "",
            "=" * 70,
        ]
        return "\n".join(lines)
