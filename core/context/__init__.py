"""
core/context — Phase 7D Desktop Context Awareness & Session Continuity Engine.
"""
from core.context.engine import DesktopContextEngine
from core.context.models import (
    ConversationContextState,
    DesktopContextState,
    EvidenceRecord,
    ProjectContextState,
    SessionContext,
    TaskContextState,
)

__all__ = [
    "DesktopContextEngine",
    "SessionContext",
    "DesktopContextState",
    "ProjectContextState",
    "TaskContextState",
    "ConversationContextState",
    "EvidenceRecord",
]
