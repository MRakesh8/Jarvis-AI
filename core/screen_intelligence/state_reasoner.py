"""
core/screen_intelligence/state_reasoner.py — Evidence-based UI State Reasoning.

Strictly distinguishes:
  VISIBLE, HOVERED, SELECTED, OPENED, ACTIVE, EXPANDED, COLLAPSED,
  RUNNING, LOADING, COMPLETED, FAILED.

Never upgrades a weaker observation into a stronger claim without evidence:
  - A visible project entry -> VISIBLE (not OPENED)
  - A selected item -> SELECTED (not OPENED unless editor/tree files confirm)
  - A visible terminal -> VISIBLE (not RUNNING unless spinner/active command clues exist)
  - A folder icon -> VISIBLE (not EXPANDED unless chevron/children/accessibility confirm)
"""
from __future__ import annotations

from typing import Any, Dict, List

from core.screen_intelligence.contracts import (
    OCRBox,
    PerceptionSnapshot,
    StateAssessment,
    UIState,
)


class UIStateReasoner:
    """Derives conservative, evidence-backed UI state assessments."""

    def reason(
        self,
        snapshot: PerceptionSnapshot,
        ocr_boxes: List[OCRBox],
        vision_data: Dict[str, Any],
    ) -> List[StateAssessment]:
        assessments: List[StateAssessment] = []

        # 1. Foreground window -> ACTIVE
        if snapshot.active_window_title or snapshot.active_process:
            label = snapshot.active_window_title or snapshot.active_process
            assessments.append(
                StateAssessment(
                    subject=f"Window: {label}",
                    state=UIState.ACTIVE,
                    confidence="HIGH",
                    evidence="Reported as foreground active window by desktop perception.",
                )
            )

        # 2. Accessibility elements (authoritative for focused/selected/expanded/collapsed)
        for el in snapshot.accessibility_elements:
            name = str(el.get("name") or el.get("label") or "").strip()
            if not name:
                continue
            role = str(el.get("role") or "element").lower()
            if el.get("focused"):
                assessments.append(
                    StateAssessment(subject=name, state=UIState.ACTIVE, confidence="HIGH", evidence="Accessibility focused=True")
                )
            elif el.get("selected"):
                assessments.append(
                    StateAssessment(subject=name, state=UIState.SELECTED, confidence="HIGH", evidence="Accessibility selected=True (selected does not imply opened)")
                )

            if role in ("treeitem", "folder", "list_item") or "expanded" in el:
                if el.get("expanded") is True:
                    assessments.append(
                        StateAssessment(subject=name, state=UIState.EXPANDED, confidence="HIGH", evidence="Accessibility expanded=True")
                    )
                elif el.get("expanded") is False:
                    assessments.append(
                        StateAssessment(subject=name, state=UIState.COLLAPSED, confidence="HIGH", evidence="Accessibility expanded=False")
                    )

        # 3. Vision elements (treat conservatively)
        for el in vision_data.get("ui_elements") or []:
            label = str(el.get("label") or "").strip()
            raw_state = str(el.get("state") or "VISIBLE").strip().upper()
            role = str(el.get("role") or "").lower()
            if not label:
                continue
            try:
                state = UIState(raw_state)
            except ValueError:
                state = UIState.VISIBLE

            # Guard: a folder icon alone is VISIBLE, not EXPANDED, unless state explicitly says EXPANDED
            if role == "folder" and state not in (UIState.EXPANDED, UIState.COLLAPSED, UIState.SELECTED):
                state = UIState.VISIBLE

            assessments.append(
                StateAssessment(
                    subject=label,
                    state=state,
                    confidence="MEDIUM",
                    evidence=f"Vision model reported {role or 'element'} in state {state.value}.",
                )
            )

        # 4. Running / Loading indicators (only when explicit clues exist)
        for clue in vision_data.get("running_indicators") or []:
            assessments.append(
                StateAssessment(
                    subject=str(clue),
                    state=UIState.RUNNING,
                    confidence="MEDIUM",
                    evidence="Visual running/progress indicator observed.",
                )
            )

        # 5. Error states from OCR or Vision
        for err in vision_data.get("errors_visible") or []:
            assessments.append(
                StateAssessment(
                    subject=str(err)[:120],
                    state=UIState.FAILED,
                    confidence="HIGH",
                    evidence="Error text directly observed by vision.",
                )
            )

        for box in ocr_boxes:
            if box.role_hint == "error":
                assessments.append(
                    StateAssessment(
                        subject=box.text[:120],
                        state=UIState.FAILED,
                        confidence="HIGH" if box.confidence >= 0.7 else "MEDIUM",
                        evidence=f"Error text observed in OCR (conf={box.confidence:.2f}).",
                    )
                )

        # 6. Project open vs visible distinction
        vis_proj = str(vision_data.get("visible_project") or "").strip()
        if vis_proj:
            clues = " ".join(str(c).lower() for c in (vision_data.get("project_state_clues") or []))
            title_low = (snapshot.active_window_title or "").lower()
            if vis_proj.lower() in title_low or "files open in editor" in clues or "open" in clues:
                assessments.append(
                    StateAssessment(
                        subject=f"Project: {vis_proj}",
                        state=UIState.OPENED,
                        confidence="HIGH" if vis_proj.lower() in title_low else "MEDIUM",
                        evidence="Project name appears in active window title or editor/tree open clues.",
                    )
                )
            elif "highlight" in clues or "select" in clues:
                assessments.append(
                    StateAssessment(
                        subject=f"Project: {vis_proj}",
                        state=UIState.SELECTED,
                        confidence="MEDIUM",
                        evidence="Project entry appears highlighted/selected, not confirmed open.",
                    )
                )
            else:
                assessments.append(
                    StateAssessment(
                        subject=f"Project: {vis_proj}",
                        state=UIState.VISIBLE,
                        confidence="MEDIUM",
                        evidence="Project entry is visible on screen; open state is not confirmed.",
                    )
                )

        return assessments
