"""
core/interaction/safety.py — Risk classification, approval gates, and target safety.
"""
from __future__ import annotations

import time
from pathlib import Path
from typing import Any, Optional, Tuple

from core.interaction.models import ActionRequest, RiskLevel

_HIGH_RISK_KEYWORDS = (
    "delete", "remove", "drop", "format", "wipe", "deploy", "publish",
    "payment", "checkout", "buy", "spend", "send_message", "email",
    "password", "secret", "api_key", "credential", "security", "registry",
    "irreversible",
)

_MEDIUM_RISK_KEYWORDS = (
    "edit_file", "write_file", "install", "pip ", "npm ", "config", "settings",
    "create_file", "run_command", "terminal",
)


class RiskEvaluator:
    """Classifies desktop/agent actions into LOW, MEDIUM, or HIGH risk."""

    @staticmethod
    def classify(req: ActionRequest) -> Tuple[RiskLevel, str]:
        text = " ".join([
            req.action_type,
            req.target_query,
            req.text,
            " ".join(req.keys),
        ]).lower()

        for kw in _HIGH_RISK_KEYWORDS:
            if kw in text:
                return RiskLevel.HIGH, f"High-risk operation detected ('{kw}'); explicit approval required."

        for kw in _MEDIUM_RISK_KEYWORDS:
            if kw in text:
                return RiskLevel.MEDIUM, f"Medium-risk operation ('{kw}'); workspace/verification enforced."

        return RiskLevel.LOW, "Low-risk reversible UI/navigation action."


def validate_workspace_path(workspace: str) -> Optional[str]:
    """Return error string if `workspace` is provided and invalid/missing, else None."""
    if not workspace:
        return None
    p = Path(workspace)
    if not p.exists() or not p.is_dir():
        return f"Workspace does not exist or is not a directory: {workspace}"
    return None


def validate_target_safety(
    *,
    rect: Optional[Tuple[int, int, int, int]],
    ambiguous: bool,
    confidence: str,
    observed_mono_ts: Optional[float],
    max_age_sec: float = 5.0,
    click_coords: Optional[Tuple[int, int]] = None,
    desktop_bounds: Optional[Tuple[int, int, int, int]] = None,
) -> Optional[str]:
    """Return a safety block reason if clicking/acting on target is unsafe, else None."""
    if ambiguous:
        return "Target is ambiguous across multiple UI elements."
    if confidence in ("LOW", "UNKNOWN"):
        return f"Target confidence is insufficient ({confidence})."
    if observed_mono_ts is not None and (time.monotonic() - observed_mono_ts) > max_age_sec:
        return f"Target coordinates are stale (older than {max_age_sec}s)."
    if rect is not None:
        rx, ry, w, h = rect
        if w <= 0 or h <= 0:
            return "Target bounding box has non-positive dimensions."
        if w * h > 250_000:
            return "Target is a large enclosing container rather than a specific control."
        if click_coords is not None:
            cx, cy = click_coords
            if not (rx <= cx < rx + w and ry <= cy < ry + h):
                return f"Click coordinates ({cx}, {cy}) fall outside target bounding box {rect}."
    if click_coords is not None and desktop_bounds is not None:
        cx, cy = click_coords
        dl, dt, dr, db = desktop_bounds
        if not (dl <= cx < dr and dt <= cy < db):
            return f"Click coordinates ({cx}, {cy}) fall outside visible desktop bounds {desktop_bounds}."
    return None
