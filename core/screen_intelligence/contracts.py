"""
core/screen_intelligence/contracts.py — Data contracts for Screen Intelligence.

Defines:
  - PerceptionSnapshot: input contract consumed from Agent A (or core.screenview)
  - EvidenceSource & EvidenceItem: strict separation of observation vs inference
  - UIState: explicit UI state taxonomy (visible != opened != active != running)
  - OCRBox, CursorTargetResult, ScreenAnalysisResult
"""
from __future__ import annotations

from dataclasses import asdict, dataclass, field
from enum import Enum
from typing import Any, Dict, List, Optional, Tuple


class EvidenceSource(str, Enum):
    DIRECT_OBSERVATION = "DIRECT_OBSERVATION"
    VISION_INTERPRETATION = "VISION_INTERPRETATION"
    ACCESSIBILITY_EVIDENCE = "ACCESSIBILITY_EVIDENCE"
    FILESYSTEM_EVIDENCE = "FILESYSTEM_EVIDENCE"
    INFERENCE = "INFERENCE"


class UIState(str, Enum):
    VISIBLE = "VISIBLE"
    HOVERED = "HOVERED"
    SELECTED = "SELECTED"
    OPENED = "OPENED"
    ACTIVE = "ACTIVE"
    EXPANDED = "EXPANDED"
    COLLAPSED = "COLLAPSED"
    RUNNING = "RUNNING"
    LOADING = "LOADING"
    COMPLETED = "COMPLETED"
    FAILED = "FAILED"
    UNKNOWN = "UNKNOWN"


@dataclass
class PerceptionSnapshot:
    """Input contract from Desktop Perception Engine (Agent A) or screenview."""

    screenshot_bytes: Optional[bytes] = None
    screenshot_mime: str = "image/jpeg"
    screenshot_path: Optional[str] = None
    cursor_x: Optional[int] = None
    cursor_y: Optional[int] = None
    active_window_title: str = ""
    active_process: str = ""
    window_rect: Optional[Tuple[int, int, int, int]] = None   # (x, y, w, h)
    monitor_rect: Optional[Tuple[int, int, int, int]] = None  # (x, y, w, h)
    roi_rect: Optional[Tuple[int, int, int, int]] = None      # (x, y, w, h)
    scale_factor: float = 1.0
    accessibility_elements: List[Dict[str, Any]] = field(default_factory=list)
    extra: Dict[str, Any] = field(default_factory=dict)

    @classmethod
    def from_dict(cls, data: Dict[str, Any]) -> "PerceptionSnapshot":
        return cls(
            screenshot_bytes=data.get("screenshot_bytes"),
            screenshot_mime=str(data.get("screenshot_mime") or "image/jpeg"),
            screenshot_path=data.get("screenshot_path"),
            cursor_x=data.get("cursor_x"),
            cursor_y=data.get("cursor_y"),
            active_window_title=str(data.get("active_window_title") or ""),
            active_process=str(data.get("active_process") or ""),
            window_rect=tuple(data["window_rect"]) if data.get("window_rect") else None,
            monitor_rect=tuple(data["monitor_rect"]) if data.get("monitor_rect") else None,
            roi_rect=tuple(data["roi_rect"]) if data.get("roi_rect") else None,
            scale_factor=float(data.get("scale_factor") or 1.0),
            accessibility_elements=list(data.get("accessibility_elements") or []),
            extra=dict(data.get("extra") or {}),
        )

    @classmethod
    def from_observation(
        cls,
        obs: Any,
        accessibility_elements: Optional[List[Dict[str, Any]]] = None,
    ) -> "PerceptionSnapshot":
        """Build a PerceptionSnapshot directly from Phase 7A DesktopObservation."""
        win = getattr(obs, "active_window", None)
        cur = getattr(obs, "cursor", None)
        regions = getattr(obs, "regions", {}) or {}
        monitors = getattr(obs, "monitors", []) or []
        active_idx = getattr(obs, "active_monitor_index", None)
        mon = next((m for m in monitors if getattr(m, "index", None) == active_idx), None)

        win_rect = (win.left, win.top, win.width, win.height) if win and win.width > 0 else None
        mon_rect = (mon.left, mon.top, mon.width, mon.height) if mon else None
        cursor_roi = regions.get("cursor")
        roi_rect = (cursor_roi.left, cursor_roi.top, cursor_roi.width, cursor_roi.height) if cursor_roi else None

        return cls(
            screenshot_bytes=getattr(obs, "screenshot_bytes", None),
            screenshot_mime=getattr(obs, "screenshot_mime", "image/jpeg"),
            cursor_x=cur.x if cur else None,
            cursor_y=cur.y if cur else None,
            active_window_title=(win.title if win else "") or "",
            active_process=(win.process_name if win else "") or "",
            window_rect=win_rect,
            monitor_rect=mon_rect,
            roi_rect=roi_rect,
            scale_factor=float(getattr(obs, "dpi_scale", 1.0) or 1.0),
            accessibility_elements=list(accessibility_elements or []),
            extra={
                "capture_status": getattr(obs, "capture_status", "UNKNOWN"),
                "perception_errors": list(getattr(obs, "errors", []) or []),
                "inside_active_window": bool(cur.inside_active_window) if cur else False,
            },
        )


@dataclass
class EvidenceItem:
    source_type: EvidenceSource
    statement: str
    confidence: str = "MEDIUM"  # LOW | MEDIUM | HIGH
    detail: str = ""

    def to_dict(self) -> dict:
        return {
            "source_type": self.source_type.value,
            "statement": self.statement,
            "confidence": self.confidence,
            "detail": self.detail,
        }


@dataclass
class OCRBox:
    text: str
    x: int
    y: int
    w: int
    h: int
    confidence: float = 0.0
    line_id: int = 0
    block_id: int = 0
    role_hint: str = "text"  # text | heading | button | menu | terminal | error | path | status

    @property
    def center(self) -> Tuple[int, int]:
        return (self.x + self.w // 2, self.y + self.h // 2)

    @property
    def right(self) -> int:
        return self.x + self.w

    @property
    def bottom(self) -> int:
        return self.y + self.h

    def contains(self, px: int, py: int) -> bool:
        return self.x <= px <= self.right and self.y <= py <= self.bottom

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class TargetCandidate:
    label: str
    role: str
    rect: Tuple[int, int, int, int]
    source: str  # ocr | accessibility | vision
    score: float
    distance_px: float
    overlaps_cursor: bool
    confidence: float = 0.5
    parent_container: str = ""

    def to_dict(self) -> dict:
        return asdict(self)


@dataclass
class CursorTargetResult:
    cursor_x: int
    cursor_y: int
    best_target: Optional[TargetCandidate] = None
    candidates: List[TargetCandidate] = field(default_factory=list)
    ambiguous: bool = False
    ambiguity_reason: str = ""
    confidence: str = "LOW"  # LOW | MEDIUM | HIGH

    def to_dict(self) -> dict:
        return {
            "cursor_x": self.cursor_x,
            "cursor_y": self.cursor_y,
            "best_target": self.best_target.to_dict() if self.best_target else None,
            "candidates": [c.to_dict() for c in self.candidates],
            "ambiguous": self.ambiguous,
            "ambiguity_reason": self.ambiguity_reason,
            "confidence": self.confidence,
        }


@dataclass
class StateAssessment:
    subject: str
    state: UIState
    confidence: str
    evidence: str

    def to_dict(self) -> dict:
        return {
            "subject": self.subject,
            "state": self.state.value,
            "confidence": self.confidence,
            "evidence": self.evidence,
        }


@dataclass
class ScreenAnalysisResult:
    question: str
    answer: str
    app_name: str = ""
    window_title: str = ""
    ocr_boxes: List[OCRBox] = field(default_factory=list)
    ocr_lines: List[str] = field(default_factory=list)
    vision_data: Dict[str, Any] = field(default_factory=dict)
    cursor_target: Optional[CursorTargetResult] = None
    states: List[StateAssessment] = field(default_factory=list)
    project_context: Dict[str, Any] = field(default_factory=dict)
    evidence: List[EvidenceItem] = field(default_factory=list)
    uncertainty: List[str] = field(default_factory=list)
    timing_ms: Dict[str, float] = field(default_factory=dict)

    def to_dict(self) -> dict:
        return {
            "question": self.question,
            "answer": self.answer,
            "app_name": self.app_name,
            "window_title": self.window_title,
            "ocr_boxes": [b.to_dict() for b in self.ocr_boxes],
            "ocr_lines": self.ocr_lines,
            "vision_data": self.vision_data,
            "cursor_target": self.cursor_target.to_dict() if self.cursor_target else None,
            "states": [s.to_dict() for s in self.states],
            "project_context": self.project_context,
            "evidence": [e.to_dict() for e in self.evidence],
            "uncertainty": self.uncertainty,
            "timing_ms": self.timing_ms,
        }
