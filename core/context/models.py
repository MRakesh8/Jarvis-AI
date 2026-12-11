"""
core/context/models.py — Lightweight structured models for Desktop Context &
Session Continuity (Phase 7D).
"""
from __future__ import annotations

import time
from dataclasses import asdict, dataclass, field
from datetime import datetime
from typing import Any, Dict, List, Optional


def _now_iso() -> str:
    return datetime.now().isoformat(timespec="seconds")


@dataclass
class EvidenceRecord:
    key: str
    source: str
    value: str
    confidence: str = "MEDIUM"  # HIGH | MEDIUM | LOW
    observed: bool = True       # True = direct observation, False = inference
    timestamp: str = field(default_factory=_now_iso)
    mono_ts: float = field(default_factory=time.monotonic)
    ttl_sec: float = 15.0

    def is_fresh(self, now_mono: Optional[float] = None) -> bool:
        if self.ttl_sec <= 0:
            return True
        now = time.monotonic() if now_mono is None else now_mono
        return (now - self.mono_ts) <= self.ttl_sec

    def to_dict(self) -> Dict[str, Any]:
        return {
            "key": self.key,
            "source": self.source,
            "value": self.value,
            "confidence": self.confidence,
            "observed": self.observed,
            "timestamp": self.timestamp,
            "fresh": self.is_fresh(),
        }


@dataclass
class DesktopContextState:
    active_app: str = ""
    process_name: str = ""
    window_title: str = ""
    cursor_target: str = ""
    visible_elements: List[str] = field(default_factory=list)
    activity: str = "idle"
    updated_at: str = ""
    mono_ts: float = 0.0

    def to_dict(self) -> Dict[str, Any]:
        return {
            "active_app": self.active_app,
            "process_name": self.process_name,
            "window_title": self.window_title,
            "cursor_target": self.cursor_target,
            "visible_elements": list(self.visible_elements),
            "activity": self.activity,
            "updated_at": self.updated_at,
        }


@dataclass
class ProjectContextState:
    project_name: str = ""
    workspace_path: str = ""
    workspace_verified: bool = False
    project_type: str = ""
    tech_stack: List[str] = field(default_factory=list)
    git_branch: str = ""
    relevant_files: List[str] = field(default_factory=list)
    tests: List[str] = field(default_factory=list)
    pm_project_id: str = ""
    link_status: str = "UNLINKED"  # ACTIVE | OPENED | SELECTED | VISIBLE | UNLINKED

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class TaskContextState:
    goal: str = ""
    current_task: str = ""
    last_task: str = ""
    task_status: str = "IDLE"
    completed_work: List[str] = field(default_factory=list)
    running_work: List[str] = field(default_factory=list)
    failed_work: List[str] = field(default_factory=list)
    blocked_work: List[str] = field(default_factory=list)
    next_step: str = ""
    checkpoint_status: str = ""

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class ConversationContextState:
    recent_instructions: List[str] = field(default_factory=list)
    recent_responses: List[str] = field(default_factory=list)
    decisions: List[str] = field(default_factory=list)
    constraints: List[str] = field(default_factory=list)
    unresolved_questions: List[str] = field(default_factory=list)

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class SessionContext:
    desktop: DesktopContextState = field(default_factory=DesktopContextState)
    project: ProjectContextState = field(default_factory=ProjectContextState)
    task: TaskContextState = field(default_factory=TaskContextState)
    conversation: ConversationContextState = field(default_factory=ConversationContextState)
    evidence: Dict[str, EvidenceRecord] = field(default_factory=dict)
    conflicts: List[str] = field(default_factory=list)
    overall_confidence: str = "LOW"  # HIGH | MEDIUM | LOW
    last_updated: str = ""

    def reset(self) -> None:
        self.desktop = DesktopContextState()
        self.project = ProjectContextState()
        self.task = TaskContextState()
        self.conversation = ConversationContextState()
        self.evidence.clear()
        self.conflicts.clear()
        self.overall_confidence = "LOW"
        self.last_updated = _now_iso()

    def format_status_summary(self) -> str:
        ws_label = "Verified" if self.project.workspace_verified else "Not verified"
        lines = [
            f"CURRENT APPLICATION: {self.desktop.active_app or self.desktop.window_title or 'Unknown'}",
            f"PROJECT: {self.project.project_name or 'None'} ({self.project.link_status})",
            f"WORKSPACE: {ws_label}" + (f" ({self.project.workspace_path})" if self.project.workspace_path else ""),
            f"CURRENT TASK: {self.task.current_task or 'None'}",
            f"TASK STATUS: {self.task.task_status}",
            f"CONTEXT CONFIDENCE: {self.overall_confidence.title()}",
            f"LAST UPDATED: {self.last_updated or 'Never'}",
        ]
        if self.conflicts:
            lines.append("CONFLICTS: " + " | ".join(self.conflicts))
        return "\n".join(lines)

    def to_dict(self) -> Dict[str, Any]:
        return {
            "desktop": self.desktop.to_dict(),
            "project": self.project.to_dict(),
            "task": self.task.to_dict(),
            "conversation": self.conversation.to_dict(),
            "evidence": {k: v.to_dict() for k, v in self.evidence.items()},
            "conflicts": list(self.conflicts),
            "overall_confidence": self.overall_confidence,
            "last_updated": self.last_updated,
        }
