"""
core/interaction — Phase 8 Controlled Desktop Interaction & Agent Execution Bridge.
"""
from core.interaction.bridge import CapabilityBroker, DesktopActionBridge
from core.interaction.models import ActionRequest, ActionResult, ActionStatus, RiskLevel
from core.interaction.safety import RiskEvaluator, validate_target_safety, validate_workspace_path

__all__ = [
    "ActionRequest",
    "ActionResult",
    "ActionStatus",
    "RiskLevel",
    "RiskEvaluator",
    "DesktopActionBridge",
    "CapabilityBroker",
    "validate_target_safety",
    "validate_workspace_path",
]
