"""
core/interaction/models.py — Data models for Phase 8 Controlled Desktop Interaction.
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from datetime import datetime
from enum import Enum
from typing import Any, Callable, Dict, Optional, Tuple


class RiskLevel(str, Enum):
    LOW = "LOW"
    MEDIUM = "MEDIUM"
    HIGH = "HIGH"


class ActionStatus(str, Enum):
    # Planning pipeline states (Parts 11-12)
    ACTION_PLANNED    = "ACTION_PLANNED"      # plan built, not yet executed
    TARGET_IDENTIFIED = "TARGET_IDENTIFIED"   # target resolved, awaiting execution
    ACTION_STARTED    = "ACTION_STARTED"      # action dispatched, result pending
    # Completion / outcome states (original)
    ACTION_ATTEMPTED  = "ACTION_ATTEMPTED"
    ACTION_EXECUTED   = "ACTION_EXECUTED"
    ACTION_VERIFIED   = "ACTION_VERIFIED"
    ACTION_FAILED     = "ACTION_FAILED"
    ACTION_BLOCKED    = "ACTION_BLOCKED"
    ACTION_UNCERTAIN  = "ACTION_UNCERTAIN"


@dataclass
class ActionRequest:
    action_type: str  # click | double_click | right_click | move | scroll | type | hotkey | press | focus_window
    target_query: str = ""
    coordinates: Optional[Tuple[int, int]] = None
    text: str = ""
    keys: Tuple[str, ...] = ()
    scroll_direction: str = "down"
    scroll_amount: int = 3
    expected_window_title: str = ""
    expected_workspace: str = ""
    verify_fn: Optional[Callable[[Any, Any], bool]] = None
    approval_granted: bool = False
    timeout_sec: float = 15.0
    max_target_age_sec: float = 5.0
    workspace: str = ""


@dataclass
class ActionResult:
    requested_action: str
    target: str
    status: ActionStatus
    risk_level: RiskLevel
    executed: bool = False
    verified: bool = False
    confidence: str = "LOW"  # HIGH | MEDIUM | LOW | UNKNOWN
    evidence: Dict[str, Any] = field(default_factory=dict)
    error: str = ""
    timestamp: str = field(default_factory=lambda: datetime.now().isoformat(timespec="seconds"))

    def to_dict(self) -> Dict[str, Any]:
        return {
            "requested_action": self.requested_action,
            "target": self.target,
            "status": self.status.value,
            "risk_level": self.risk_level.value,
            "executed": self.executed,
            "verified": self.verified,
            "confidence": self.confidence,
            "evidence": dict(self.evidence),
            "error": self.error,
            "timestamp": self.timestamp,
        }
