"""
core/screen_intelligence/engine.py — Screen Intelligence Engine & Question Router.

Consumes PerceptionSnapshot (from Agent A or screenview), routes natural-language
questions to the appropriate depth (OCR, Vision, Cursor Target, State Reasoning,
Project Bridge), separates Direct Observation / Vision / Accessibility / Filesystem /
Inference in the Evidence Model, and handles unclear/failed captures gracefully.
"""
from __future__ import annotations

import re
import time
from typing import Any, Dict, List, Optional, Tuple

from core.screen_intelligence.contracts import (
    EvidenceItem,
    EvidenceSource,
    PerceptionSnapshot,
    ScreenAnalysisResult,
)
from core.screen_intelligence.cursor_target import CursorTargetResolver
from core.screen_intelligence.ocr_engine import OCREngine
from core.screen_intelligence.project_bridge import ScreenProjectBridge
from core.screen_intelligence.state_reasoner import UIStateReasoner
from core.screen_intelligence.vision_engine import VisionEngine


class ScreenIntelligenceEngine:
    """Main entry point for Agent B's Screen Intelligence Engine."""

    def __init__(
        self,
        *,
        ocr_engine: Optional[OCREngine] = None,
        vision_engine: Optional[VisionEngine] = None,
        cursor_resolver: Optional[CursorTargetResolver] = None,
        state_reasoner: Optional[UIStateReasoner] = None,
        project_bridge: Optional[ScreenProjectBridge] = None,
    ):
        self.ocr = ocr_engine or OCREngine()
        self.vision = vision_engine or VisionEngine()
        self.cursor = cursor_resolver or CursorTargetResolver()
        self.states = state_reasoner or UIStateReasoner()
        self.projects = project_bridge or ScreenProjectBridge()

    @staticmethod
    def classify_question(question: str) -> Dict[str, Any]:
        q = (question or "").strip().lower()
        need_cursor = any(k in q for k in ("mouse", "cursor", "pointing", "this button", "this icon", "under my"))
        need_project = any(k in q for k in ("project", "folder", "workspace", "antigravity", "completed", "work is"))
        need_error = any(k in q for k in ("error", "fail", "exception", "traceback", "wrong", "crash"))
        read_only = any(k in q for k in ("read this", "read the screen", "what text"))
        app_only = any(k in q for k in ("what application", "which app", "what app am i")) and not (
            need_cursor or need_project or need_error or read_only
        )
        need_vision = (not read_only and not app_only) or need_cursor or need_project or any(
            k in q for k in ("explain", "what is on", "currently open", "running", "happening", "button do")
        )

        # Extract explicit project reference if user says "Look at the X project"
        m = re.search(r"look at (?:the )?([\w\-]+)(?: project)?", q)
        requested_project = m.group(1) if m else ""

        return {
            "need_ocr": not app_only,
            "need_vision": need_vision,
            "need_cursor": need_cursor,
            "need_project": need_project,
            "need_error": need_error,
            "app_only": app_only,
            "requested_project": requested_project,
        }

    def analyze(self, snapshot: PerceptionSnapshot, question: str = "What is on my screen?") -> ScreenAnalysisResult:
        t_start = time.monotonic()
        route = self.classify_question(question)
        evidence: List[EvidenceItem] = []
        uncertainty: List[str] = list(snapshot.extra.get("perception_errors") or [])

        # 1. Window / Perception direct observations
        app_name = snapshot.active_process or ""
        window_title = snapshot.active_window_title or ""
        if window_title or app_name:
            evidence.append(
                EvidenceItem(
                    source_type=EvidenceSource.DIRECT_OBSERVATION,
                    statement=f"Active window: '{window_title}' ({app_name})".strip(),
                    confidence="HIGH",
                )
            )

        if snapshot.accessibility_elements:
            evidence.append(
                EvidenceItem(
                    source_type=EvidenceSource.ACCESSIBILITY_EVIDENCE,
                    statement=f"Received {len(snapshot.accessibility_elements)} accessibility element(s).",
                    confidence="HIGH",
                )
            )

        # 2. Spatial OCR (with ROI retry / fallback to full screen if ROI yields nothing)
        t_ocr0 = time.monotonic()
        ocr_boxes, ocr_lines, ocr_backend = [], [], "skipped"
        if route["need_ocr"]:
            roi = snapshot.roi_rect
            if route["need_cursor"] and roi is None and snapshot.cursor_x is not None and snapshot.cursor_y is not None:
                mon_l = int(snapshot.extra.get("monitor_left", 0) or 0)
                mon_t = int(snapshot.extra.get("monitor_top", 0) or 0)
                local_x = snapshot.cursor_x - mon_l
                local_y = snapshot.cursor_y - mon_t
                roi = (max(0, local_x - 200), max(0, local_y - 120), 400, 240)

            ocr_boxes, ocr_lines, ocr_backend = self.ocr.extract(snapshot.screenshot_bytes, roi=roi)
            if roi is not None and not ocr_boxes and snapshot.screenshot_bytes:
                ocr_boxes, ocr_lines, ocr_backend = self.ocr.extract(snapshot.screenshot_bytes, roi=None)

            if ocr_boxes:
                evidence.append(
                    EvidenceItem(
                        source_type=EvidenceSource.DIRECT_OBSERVATION,
                        statement=f"OCR ({ocr_backend}) extracted {len(ocr_boxes)} text box(es) across {len(ocr_lines)} line(s).",
                        confidence="HIGH" if any(b.confidence >= 0.7 for b in ocr_boxes) else "MEDIUM",
                    )
                )
            elif snapshot.screenshot_bytes:
                uncertainty.append(f"OCR backend '{ocr_backend}' returned no text boxes.")
        ocr_ms = round((time.monotonic() - t_ocr0) * 1000, 2) if route["need_ocr"] else 0.0

        # 3. Visual Intelligence
        t_vis0 = time.monotonic()
        vision_data: Dict[str, Any] = {}
        if route["need_vision"] and snapshot.screenshot_bytes:
            vision_data = self.vision.analyze(snapshot, question=question)
            if vision_data.get("available"):
                if not app_name and vision_data.get("application"):
                    app_name = str(vision_data["application"])
                evidence.append(
                    EvidenceItem(
                        source_type=EvidenceSource.VISION_INTERPRETATION,
                        statement=str(vision_data.get("summary") or "Visual layout analyzed."),
                        confidence="MEDIUM",
                    )
                )
            else:
                uncertainty.append(str(vision_data.get("error") or "Vision analysis unavailable."))
        elif route["need_vision"] and not snapshot.screenshot_bytes:
            uncertainty.append("No screenshot bytes were provided in perception snapshot.")
        vision_ms = round((time.monotonic() - t_vis0) * 1000, 2) if (route["need_vision"] and snapshot.screenshot_bytes) else 0.0

        # 4. Cursor Target Understanding
        cursor_res = None
        if snapshot.cursor_x is not None and snapshot.cursor_y is not None:
            cursor_res = self.cursor.resolve(
                snapshot.cursor_x,
                snapshot.cursor_y,
                ocr_boxes=ocr_boxes,
                accessibility_elements=snapshot.accessibility_elements,
                vision_elements=vision_data.get("ui_elements") or [],
            )
            if cursor_res.best_target:
                src = (
                    EvidenceSource.ACCESSIBILITY_EVIDENCE
                    if cursor_res.best_target.source == "accessibility"
                    else EvidenceSource.INFERENCE
                )
                evidence.append(
                    EvidenceItem(
                        source_type=src,
                        statement=(
                            f"Probable cursor target: '{cursor_res.best_target.label}' "
                            f"({cursor_res.best_target.role}, conf={cursor_res.confidence})."
                        ),
                        confidence=cursor_res.confidence,
                        detail=cursor_res.ambiguity_reason,
                    )
                )
            if cursor_res.ambiguous:
                uncertainty.append(cursor_res.ambiguity_reason)

        # 5. UI State Reasoning
        state_list = self.states.reason(snapshot, ocr_boxes, vision_data)

        # 6. Screen-to-Project Intelligence
        project_ctx: Dict[str, Any] = {}
        if route["need_project"] or self.projects.is_ide_or_dev_app(snapshot, vision_data):
            project_ctx = self.projects.inspect_project(
                snapshot,
                ocr_boxes,
                vision_data,
                requested_project=route["requested_project"],
            )
            if project_ctx.get("workspace_verified"):
                evidence.append(
                    EvidenceItem(
                        source_type=EvidenceSource.FILESYSTEM_EVIDENCE,
                        statement=f"Verified workspace at {project_ctx['workspace_path']} ({len(project_ctx['top_level_files'])} top-level items).",
                        confidence="HIGH",
                    )
                )
            if project_ctx.get("pm_project"):
                pm = project_ctx["pm_project"]
                evidence.append(
                    EvidenceItem(
                        source_type=EvidenceSource.FILESYSTEM_EVIDENCE,
                        statement=f"PMStore project '{pm['name']}' is {pm['status']} ({pm['tasks_completed']}/{pm['tasks_total']} tasks done, {pm['open_bugs']} open bugs).",
                        confidence="HIGH",
                    )
                )

        # 7. Compose truthful answer
        answer = self._compose_answer(
            question=question,
            route=route,
            app_name=app_name,
            window_title=window_title,
            ocr_lines=ocr_lines,
            vision_data=vision_data,
            cursor_res=cursor_res,
            states=state_list,
            project_ctx=project_ctx,
            uncertainty=uncertainty,
        )

        return ScreenAnalysisResult(
            question=question,
            answer=answer,
            app_name=app_name,
            window_title=window_title,
            ocr_boxes=ocr_boxes,
            ocr_lines=ocr_lines,
            vision_data=vision_data,
            cursor_target=cursor_res,
            states=state_list,
            project_context=project_ctx,
            evidence=evidence,
            uncertainty=uncertainty,
            timing_ms={
                "ocr_ms": ocr_ms,
                "vision_ms": vision_ms,
                "total_ms": round((time.monotonic() - t_start) * 1000, 2),
            },
        )

    @staticmethod
    def _compose_answer(
        *,
        question: str,
        route: dict,
        app_name: str,
        window_title: str,
        ocr_lines: List[str],
        vision_data: Dict[str, Any],
        cursor_res: Any,
        states: list,
        project_ctx: Dict[str, Any],
        uncertainty: List[str],
    ) -> str:
        parts: List[str] = []

        if route["need_cursor"] and cursor_res is not None:
            if cursor_res.best_target:
                bt = cursor_res.best_target
                msg = f"Your cursor at ({cursor_res.cursor_x}, {cursor_res.cursor_y}) is pointing at '{bt.label}' ({bt.role}, confidence: {cursor_res.confidence})."
                if bt.parent_container:
                    msg += f" Inside '{bt.parent_container}'."
                if cursor_res.ambiguous:
                    msg += f" Note: {cursor_res.ambiguity_reason}"
                parts.append(msg)
            else:
                parts.append(f"No UI element was identified near cursor ({cursor_res.cursor_x}, {cursor_res.cursor_y}).")

        if route["need_error"]:
            errs = [s.subject for s in states if s.state.value == "FAILED"]
            if errs:
                parts.append("Observed error(s): " + "; ".join(errs[:5]))
            else:
                parts.append("No explicit error text was directly observed on screen.")

        if project_ctx and project_ctx.get("detected_project_name"):
            pname = project_ctx["detected_project_name"]
            if project_ctx.get("workspace_verified"):
                parts.append(
                    f"Project '{pname}' is verified on disk at {project_ctx['workspace_path']}."
                )
            else:
                parts.append(
                    f"Project '{pname}' appears on screen, though its filesystem workspace was not verified."
                )
            if project_ctx.get("pm_project"):
                pm = project_ctx["pm_project"]
                parts.append(
                    f"Tracked status: {pm['status']} ({pm['tasks_completed']}/{pm['tasks_total']} tasks completed)."
                )

        if not route["need_cursor"] and not route["need_error"]:
            if vision_data.get("summary"):
                parts.append(str(vision_data["summary"]))
            elif window_title or app_name:
                parts.append(f"Active window is '{window_title}' ({app_name}).")
            running = [s.subject for s in states if s.state.value == "RUNNING"]
            if running:
                parts.append("Running: " + ", ".join(running[:3]) + ".")

        if not parts and ocr_lines:
            parts.append("Visible text: " + " | ".join(ocr_lines[:6]))

        if not parts:
            parts.append("Screen content could not be determined clearly.")
        if uncertainty and len(parts) == 1 and "could not" in parts[0].lower():
            parts.append("Limitations: " + "; ".join(uncertainty))

        return " ".join(parts)
