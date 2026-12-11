"""
core/perception/models.py — Structured data models for Desktop Perception.

Provides perception data only (no semantic conclusions). Designed as the
interface contract between Phase 7A (Desktop Perception Engine) and Phase 7B
(Screen Intelligence Engine).
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from typing import Any, Dict, List, Optional


@dataclass
class MonitorInfo:
    index: int
    left: int
    top: int
    width: int
    height: int
    is_primary: bool = False
    dpi_scale: float = 1.0

    @property
    def right(self) -> int:
        return self.left + self.width

    @property
    def bottom(self) -> int:
        return self.top + self.height

    def contains(self, x: int, y: int) -> bool:
        return self.left <= x < self.right and self.top <= y < self.bottom

    def to_dict(self) -> Dict[str, Any]:
        return {
            **asdict(self),
            "right": self.right,
            "bottom": self.bottom,
        }


@dataclass
class WindowInfo:
    hwnd: int = 0
    title: str = ""
    left: int = 0
    top: int = 0
    right: int = 0
    bottom: int = 0
    is_foreground: bool = False
    pid: Optional[int] = None
    process_name: str = ""

    @property
    def width(self) -> int:
        return max(0, self.right - self.left)

    @property
    def height(self) -> int:
        return max(0, self.bottom - self.top)

    def contains(self, x: int, y: int) -> bool:
        return self.left <= x < self.right and self.top <= y < self.bottom

    def to_dict(self) -> Dict[str, Any]:
        return {
            **asdict(self),
            "width": self.width,
            "height": self.height,
        }


@dataclass
class CursorInfo:
    x: int
    y: int
    monitor_index: Optional[int] = None
    inside_active_window: bool = False
    rel_x: Optional[int] = None
    rel_y: Optional[int] = None

    def to_dict(self) -> Dict[str, Any]:
        return asdict(self)


@dataclass
class RegionOfInterest:
    kind: str  # "cursor" | "active_window" | "custom" | "expanded"
    left: int
    top: int
    width: int
    height: int
    monitor_index: Optional[int] = None
    image_bytes: Optional[bytes] = field(default=None, repr=False)
    mime_type: str = "image/jpeg"

    @property
    def right(self) -> int:
        return self.left + self.width

    @property
    def bottom(self) -> int:
        return self.top + self.height

    def to_dict(self, include_bytes: bool = False) -> Dict[str, Any]:
        d = {
            "kind": self.kind,
            "left": self.left,
            "top": self.top,
            "width": self.width,
            "height": self.height,
            "right": self.right,
            "bottom": self.bottom,
            "monitor_index": self.monitor_index,
            "mime_type": self.mime_type,
            "has_image": self.image_bytes is not None,
            "byte_length": len(self.image_bytes) if self.image_bytes else 0,
        }
        if include_bytes:
            d["image_bytes"] = self.image_bytes
        return d


@dataclass
class DesktopObservation:
    timestamp: str
    capture_status: str  # "OK" | "PARTIAL" | "FAILED"
    monitors: List[MonitorInfo] = field(default_factory=list)
    active_monitor_index: Optional[int] = None
    screen_width: int = 0
    screen_height: int = 0
    dpi_scale: float = 1.0
    active_window: Optional[WindowInfo] = None
    cursor: Optional[CursorInfo] = None
    screenshot_bytes: Optional[bytes] = field(default=None, repr=False)
    screenshot_mime: str = "image/jpeg"
    raw_screenshot_bytes: Optional[bytes] = field(default=None, repr=False)
    raw_image_width: int = 0
    raw_image_height: int = 0
    processed_image_width: int = 0
    processed_image_height: int = 0
    regions: Dict[str, RegionOfInterest] = field(default_factory=dict)
    errors: List[str] = field(default_factory=list)
    confidence: float = 1.0

    def to_dict(self, include_bytes: bool = False) -> Dict[str, Any]:
        return {
            "timestamp": self.timestamp,
            "capture_status": self.capture_status,
            "monitors": [m.to_dict() for m in self.monitors],
            "active_monitor_index": self.active_monitor_index,
            "screen_width": self.screen_width,
            "screen_height": self.screen_height,
            "dpi_scale": self.dpi_scale,
            "active_window": self.active_window.to_dict() if self.active_window else None,
            "cursor": self.cursor.to_dict() if self.cursor else None,
            "has_screenshot": self.screenshot_bytes is not None,
            "screenshot_mime": self.screenshot_mime,
            "screenshot_byte_length": len(self.screenshot_bytes) if self.screenshot_bytes else 0,
            "regions": {k: v.to_dict(include_bytes=include_bytes) for k, v in self.regions.items()},
            "errors": list(self.errors),
            "confidence": self.confidence,
        }
