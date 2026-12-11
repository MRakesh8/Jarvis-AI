"""
core/pm/session.py — Project session: requirements interview, spec, roadmap.

PMSession manages the conversational state for one project.
It wraps a PMStore and adds:
  - Multi-turn requirements collection (stateful question groups)
  - Specification generation (via core.gemini)
  - Roadmap generation (via core.gemini)
  - Phase lifecycle (advance, complete, fail)

Thread-safe: all mutations go through PMStore's RLock.
"""
from __future__ import annotations

import json
from datetime import datetime
from typing import Any, Dict, List, Optional, Tuple

from core.pm.store import PMStore
from core import gemini


# ── Interview state machine ───────────────────────────────────────────────────

INTERVIEW_GROUPS = [
    "purpose",          # Why build this? What problem?
    "users",            # Who uses it? Types of users?
    "platform",         # Web / mobile / desktop / API / other?
    "features",         # Core, optional, future features?
    "ui_ux",            # Design style, layout, branding?
    "technology",       # Stack preferences, APIs, AI?
    "constraints",      # Budget, timeline, limitations?
    "existing",         # Existing code/repo/workspace?
    "deployment",       # Hosting, CI/CD, cloud?
    "security",         # Auth, data privacy, compliance?
    "done",             # All groups complete
]

INTERVIEW_PROMPTS = {
    "purpose": (
        "Let's start with the **purpose**.\n\n"
        "1. What problem does this project solve?\n"
        "2. What is the expected outcome or end result?\n"
        "3. Why do you want to build it now?"
    ),
    "users": (
        "Now, **who will use it**?\n\n"
        "1. Who is the primary user?\n"
        "2. Are there different user types (e.g. admin, regular user, guest)?\n"
        "3. What is their technical level?"
    ),
    "platform": (
        "What **platform(s)** should this run on?\n\n"
        "Options: Web app, Mobile (Android/iOS), Desktop, Backend API, CLI, AI system, or combination."
    ),
    "features": (
        "Let's define the **features**.\n\n"
        "1. What are the core features (must-have for v1)?\n"
        "2. Any optional or nice-to-have features?\n"
        "3. Any features you explicitly want to leave for a future version?"
    ),
    "ui_ux": (
        "Tell me about **UI/UX**.\n\n"
        "1. What design style do you prefer? (minimal, modern, dashboard-heavy, etc.)\n"
        "2. Any color preferences or brand guidelines?\n"
        "3. Any reference apps or designs you admire?\n"
        "*(Skip if this is a backend-only or API project.)*"
    ),
    "technology": (
        "Any **technology preferences**?\n\n"
        "1. Frontend framework? (React, Vue, plain HTML, PyQt, etc. — or no preference)\n"
        "2. Backend language/framework? (Python/FastAPI, Node/Express, etc. — or no preference)\n"
        "3. Database? (SQLite, PostgreSQL, Firebase, etc.)\n"
        "4. Any specific APIs or AI models required?\n"
        "*(I'll recommend if you have no preference.)*"
    ),
    "constraints": (
        "What **constraints** apply?\n\n"
        "1. Budget — is this free-only, or is a paid API/service acceptable?\n"
        "2. Timeline — any deadline?\n"
        "3. Any hardware, hosting, or regulatory limitations?"
    ),
    "existing": (
        "Is there an **existing codebase or workspace** to build on?\n\n"
        "1. Any existing repository or project directory?\n"
        "2. Existing features that must be preserved?\n"
        "3. Any existing documentation, database, or deployment?"
    ),
    "deployment": (
        "How should it be **deployed**?\n\n"
        "1. Where should it run? (local, VPS, cloud, app store, etc.)\n"
        "2. Any CI/CD or automation requirements?\n"
        "3. Expected traffic or scale?"
    ),
    "security": (
        "Any **security requirements**?\n\n"
        "1. Does it need user authentication/authorization?\n"
        "2. Any data privacy rules (GDPR, HIPAA, etc.)?\n"
        "3. Any API key or secret management requirements?"
    ),
}


class PMSession:
    """Manages the full lifecycle of one project session."""

    def __init__(self, store: PMStore):
        self.store = store
        self._data: dict = store.load_project()

    def _reload(self) -> None:
        self._data = self.store.load_project()

    # ── Requirements interview ────────────────────────────────────────────────

    def current_interview_group(self) -> str:
        self._reload()
        return self._data.get("interview_group", "purpose")

    def is_interview_complete(self) -> bool:
        return self.current_interview_group() == "done"

    def get_next_question(self) -> Tuple[str, str]:
        """Return (group_name, question_text) for the next group, or ('done', '')."""
        group = self.current_interview_group()
        if group == "done":
            return ("done", "")
        return (group, INTERVIEW_PROMPTS.get(group, ""))

    def record_answer(self, group: str, answer: str) -> str:
        """Store the answer for `group` and advance to the next group.

        Returns the next question text, or '' if the interview is now complete.
        """
        self._reload()
        reqs = self._data.get("requirements", {})
        reqs[group] = {
            "answer":     answer,
            "recorded":   datetime.now().isoformat(timespec="seconds"),
        }
        # Advance to next group
        try:
            idx = INTERVIEW_GROUPS.index(group)
            next_group = INTERVIEW_GROUPS[idx + 1] if idx + 1 < len(INTERVIEW_GROUPS) else "done"
        except ValueError:
            next_group = "done"

        self.store.update_project(
            requirements=reqs,
            interview_group=next_group,
            status="REQUIREMENTS" if next_group != "done" else "SPECIFICATION",
        )
        self._reload()
        if next_group == "done":
            return ""
        return INTERVIEW_PROMPTS.get(next_group, "")

    def skip_group(self, group: str) -> str:
        """Skip a requirements group (e.g. UI/UX for a pure API project)."""
        return self.record_answer(group, "(skipped)")

    def requirements_summary(self) -> str:
        """Human-readable summary of collected requirements."""
        self._reload()
        reqs = self._data.get("requirements", {})
        lines = ["# Requirements Summary\n"]
        for group in INTERVIEW_GROUPS[:-1]:  # skip 'done'
            info = reqs.get(group, {})
            answer = info.get("answer", "*(not answered)*")
            if answer == "(skipped)":
                continue
            lines.append(f"## {group.replace('_', ' ').title()}\n{answer}\n")
        return "\n".join(lines)

    # ── Specification generation ──────────────────────────────────────────────

    def generate_specification(self) -> dict:
        """Call the LLM to produce a structured project specification.

        Returns the spec dict and saves it to the store.
        May return a partial/fallback spec if the model is unavailable.
        """
        self._reload()
        project = self._data
        reqs_summary = self.requirements_summary()

        prompt = f"""You are a professional Requirements Engineer.

Based on the following project requirements interview, produce a structured
project specification as a JSON object.

PROJECT NAME: {project.get('name', 'Unknown')}
GOAL: {project.get('goal', '')}

REQUIREMENTS INTERVIEW:
{reqs_summary}

Produce a JSON object with these keys:
{{
  "project_name": "...",
  "objective": "one-sentence objective",
  "problem_statement": "...",
  "target_users": ["..."],
  "functional_requirements": ["FR-1: ...", "FR-2: ..."],
  "non_functional_requirements": ["NFR-1: ...", "NFR-2: ..."],
  "core_features": ["..."],
  "optional_features": ["..."],
  "future_scope": ["..."],
  "platform": "...",
  "tech_stack": {{"frontend": "...", "backend": "...", "database": "...", "other": "..."}},
  "architecture_notes": "...",
  "security_requirements": ["..."],
  "performance_requirements": ["..."],
  "constraints": ["..."],
  "assumptions": ["..."],
  "risks": ["..."],
  "acceptance_criteria": ["AC-1: ...", "AC-2: ..."],
  "confirmed": ["list of confirmed facts"],
  "assumed": ["list of assumptions made"],
  "recommended": ["list of recommendations"],
  "future_scope_items": ["list of future items"]
}}

Return ONLY the JSON object. No markdown, no commentary.
"""
        spec = gemini.as_json(prompt, tier=gemini.SMART)

        if not spec or not isinstance(spec, dict):
            # Fallback: minimal spec from raw data
            spec = {
                "project_name":             project.get("name", "Unknown"),
                "objective":                project.get("goal", ""),
                "problem_statement":        "",
                "target_users":             [],
                "functional_requirements":  [],
                "non_functional_requirements": [],
                "core_features":            [],
                "optional_features":        [],
                "future_scope":             [],
                "platform":                 "",
                "tech_stack":               {},
                "architecture_notes":       "",
                "security_requirements":    [],
                "performance_requirements": [],
                "constraints":              [],
                "assumptions":              ["Specification was auto-generated from limited data"],
                "risks":                    [],
                "acceptance_criteria":      [],
                "confirmed":                [],
                "assumed":                  ["All details assumed due to model unavailability"],
                "recommended":              [],
                "future_scope_items":       [],
                "_note":                    "Fallback spec — LLM unavailable",
            }

        self.store.update_project(specification=spec, status="ARCHITECTURE")
        self._reload()
        return spec

    # ── Roadmap generation ────────────────────────────────────────────────────

    def generate_roadmap(self) -> list:
        """Generate a phase-based development roadmap from the specification."""
        self._reload()
        spec = self._data.get("specification", {})
        if not spec:
            spec = {"project_name": self._data.get("name", ""), "objective": self._data.get("goal", "")}

        prompt = f"""You are a professional Technical Project Manager.

Based on this project specification, design a phased development roadmap.

SPECIFICATION:
{json.dumps(spec, indent=2)}

Produce a JSON array of phases. Each phase:
{{
  "id": "PHASE_N",
  "name": "Phase name",
  "objective": "What this phase achieves",
  "tasks": ["task 1", "task 2", ...],
  "dependencies": ["PHASE_X"],
  "expected_output": "What exists after this phase",
  "acceptance_criteria": ["AC-1", "AC-2"],
  "testing_requirements": ["unit tests", "integration tests", etc.],
  "risks": ["risk 1"],
  "estimated_effort": "S/M/L/XL",
  "status": "PENDING"
}}

Include these phases where applicable (omit phases that are truly not needed):
- PHASE_0: Environment Audit
- PHASE_1: Foundation & Setup
- PHASE_2: Core Data Models / Backend
- PHASE_3: Core Features
- PHASE_4: Advanced Features
- PHASE_5: Security & Reliability
- PHASE_6: Testing & QA
- PHASE_7: UI/UX Polish
- PHASE_8: Documentation
- PHASE_9: Deployment
- PHASE_10: Final Audit

Adapt phases to the actual project. Do not include phases that are not needed.
Return ONLY the JSON array.
"""
        roadmap = gemini.as_json(prompt, tier=gemini.SMART)

        if not roadmap or not isinstance(roadmap, list):
            roadmap = [
                {"id": "PHASE_0", "name": "Environment & Audit",   "objective": "Inspect workspace",          "tasks": [],   "dependencies": [], "expected_output": "Baseline report",   "acceptance_criteria": [], "testing_requirements": [], "risks": [], "estimated_effort": "S",  "status": "PENDING"},
                {"id": "PHASE_1", "name": "Foundation & Setup",    "objective": "Project scaffolding",         "tasks": [],   "dependencies": ["PHASE_0"], "expected_output": "Running skeleton", "acceptance_criteria": [], "testing_requirements": [], "risks": [], "estimated_effort": "M", "status": "PENDING"},
                {"id": "PHASE_2", "name": "Core Features",         "objective": "Build primary functionality", "tasks": [],   "dependencies": ["PHASE_1"], "expected_output": "Core features", "acceptance_criteria": [], "testing_requirements": [], "risks": [], "estimated_effort": "L", "status": "PENDING"},
                {"id": "PHASE_3", "name": "Testing & Final Audit", "objective": "QA and final report",        "tasks": [],   "dependencies": ["PHASE_2"], "expected_output": "Final report", "acceptance_criteria": [], "testing_requirements": [], "risks": [], "estimated_effort": "M", "status": "PENDING"},
            ]

        self.store.update_project(phases=roadmap, current_phase="PHASE_0", status="PLANNING")
        self._reload()
        return roadmap

    # ── Phase lifecycle ───────────────────────────────────────────────────────

    def advance_phase(self, phase_id: str, status: str = "IN_PROGRESS") -> Optional[dict]:
        """Mark a phase with the given status."""
        self._reload()
        phases = self._data.get("phases", [])
        for p in phases:
            if p.get("id") == phase_id:
                p["status"] = status
                if status == "IN_PROGRESS":
                    p["started_at"] = datetime.now().isoformat(timespec="seconds")
                elif status in ("COMPLETED", "FAILED", "BLOCKED"):
                    p["completed_at"] = datetime.now().isoformat(timespec="seconds")
                self.store.update_project(phases=phases, current_phase=phase_id)
                self._reload()
                return p
        return None

    def complete_phase(self, phase_id: str) -> Optional[dict]:
        return self.advance_phase(phase_id, "COMPLETED")

    def fail_phase(self, phase_id: str, reason: str = "") -> Optional[dict]:
        self._reload()
        phases = self._data.get("phases", [])
        for p in phases:
            if p.get("id") == phase_id:
                p["status"] = "FAILED"
                p["failure_reason"] = reason
                p["completed_at"] = datetime.now().isoformat(timespec="seconds")
                self.store.update_project(phases=phases)
                self._reload()
                return p
        return None

    def next_pending_phase(self) -> Optional[dict]:
        """Return the first phase with status PENDING."""
        self._reload()
        for p in self._data.get("phases", []):
            if p.get("status") == "PENDING":
                return p
        return None

    def current_phase_data(self) -> Optional[dict]:
        """Return the data for the current phase."""
        self._reload()
        current_id = self._data.get("current_phase", "")
        for p in self._data.get("phases", []):
            if p.get("id") == current_id:
                return p
        return None

    # ── Progress ──────────────────────────────────────────────────────────────

    def calculate_progress(self) -> int:
        """Return 0-100 percentage based on completed phases."""
        self._reload()
        phases = self._data.get("phases", [])
        if not phases:
            return 0
        done = sum(1 for p in phases if p.get("status") in ("COMPLETED", "SKIPPED"))
        return int(done / len(phases) * 100)

    def project_summary(self) -> dict:
        """Return a concise dashboard summary."""
        self._reload()
        d = self._data
        bugs = self.store.load_bugs()
        open_bugs = sum(1 for b in bugs if b.get("status") not in ("FIXED", "VERIFIED", "WONT_FIX"))
        return {
            "id":            d.get("id", ""),
            "name":          d.get("name", ""),
            "goal":          d.get("goal", ""),
            "status":        d.get("status", ""),
            "current_phase": d.get("current_phase", ""),
            "progress_pct":  self.calculate_progress(),
            "open_bugs":     open_bugs,
            "phases_done":   sum(1 for p in d.get("phases", []) if p.get("status") == "COMPLETED"),
            "phases_total":  len(d.get("phases", [])),
            "updated_at":    d.get("updated_at", ""),
        }

    # ── Decision log ─────────────────────────────────────────────────────────

    def record_decision(self, decision: str, reason: str, made_by: str = "JARVIS") -> None:
        self._reload()
        decisions = self._data.get("decisions", [])
        decisions.append({
            "decision":   decision,
            "reason":     reason,
            "made_by":    made_by,
            "timestamp":  datetime.now().isoformat(timespec="seconds"),
        })
        self.store.update_project(decisions=decisions)
