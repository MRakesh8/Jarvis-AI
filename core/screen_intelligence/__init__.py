"""
core/screen_intelligence — Screen Intelligence Engine (Phase 7B / Agent B).

Transforms desktop perception data (Agent A / core.screenview) into
evidence-based understanding: spatial OCR, multimodal vision, cursor target
resolution, UI state reasoning, and screen-to-project verification.
"""
from core.screen_intelligence.contracts import (
    CursorTargetResult,
    EvidenceItem,
    EvidenceSource,
    OCRBox,
    PerceptionSnapshot,
    ScreenAnalysisResult,
    StateAssessment,
    TargetCandidate,
    UIState,
)
from core.screen_intelligence.cursor_target import CursorTargetResolver
from core.screen_intelligence.engine import ScreenIntelligenceEngine
from core.screen_intelligence.ocr_engine import OCREngine, group_ocr_boxes
from core.screen_intelligence.project_bridge import ScreenProjectBridge
from core.screen_intelligence.state_reasoner import UIStateReasoner
from core.screen_intelligence.vision_engine import VisionEngine

__all__ = [
    "CursorTargetResolver",
    "CursorTargetResult",
    "EvidenceItem",
    "EvidenceSource",
    "OCRBox",
    "OCREngine",
    "PerceptionSnapshot",
    "ScreenAnalysisResult",
    "ScreenIntelligenceEngine",
    "ScreenProjectBridge",
    "StateAssessment",
    "TargetCandidate",
    "UIState",
    "UIStateReasoner",
    "VisionEngine",
    "group_ocr_boxes",
]
