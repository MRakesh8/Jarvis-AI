"""
core/perception — JARVIS Phase 7A Desktop Perception Engine.

Interface contract for Agent B (Screen Intelligence Engine):
    from core.perception import (
        DesktopPerceptionEngine,
        DesktopObservation,
        MonitorInfo,
        WindowInfo,
        CursorInfo,
        RegionOfInterest,
        compute_cursor_roi,
        compute_window_roi,
        expand_roi,
        crop_roi_from_image,
    )
"""
from core.perception.engine import DesktopPerceptionEngine
from core.perception.models import (
    CursorInfo,
    DesktopObservation,
    MonitorInfo,
    RegionOfInterest,
    WindowInfo,
)
from core.perception.roi import (
    compute_cursor_roi,
    compute_window_roi,
    crop_roi_from_image,
    expand_roi,
)

__all__ = [
    "DesktopPerceptionEngine",
    "DesktopObservation",
    "MonitorInfo",
    "WindowInfo",
    "CursorInfo",
    "RegionOfInterest",
    "compute_cursor_roi",
    "compute_window_roi",
    "expand_roi",
    "crop_roi_from_image",
]
