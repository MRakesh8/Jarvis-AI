"""
core/screen_intelligence/cursor_target.py — Cursor Target Understanding.

Combines cursor coordinates with OCR boxes, accessibility elements, and
vision-detected UI elements. Never naively picks the nearest OCR word alone:
considers containment, distance, element size (specificity), parent container,
and reports ambiguity when multiple distinct targets tie closely.
"""
from __future__ import annotations

import math
from typing import Any, Dict, List, Optional, Tuple

from core.screen_intelligence.contracts import (
    CursorTargetResult,
    OCRBox,
    TargetCandidate,
)


def _rect_distance(px: int, py: int, x: int, y: int, w: int, h: int) -> Tuple[float, bool]:
    """Return (edge_distance_px, overlaps_cursor)."""
    dx = max(x - px, 0, px - (x + w))
    dy = max(y - py, 0, py - (y + h))
    if dx == 0 and dy == 0:
        return 0.0, True
    return math.hypot(dx, dy), False


def _score_candidate(
    px: int,
    py: int,
    x: int,
    y: int,
    w: int,
    h: int,
    source: str,
    base_conf: float,
) -> Tuple[float, float, bool]:
    dist, overlaps = _rect_distance(px, py, x, y, w, h)
    area = max(1, w * h)
    # Source reliability weight: accessibility > vision > ocr
    source_bonus = {"accessibility": 0.12, "vision": 0.08, "ocr": 0.04}.get(source, 0.0)
    if overlaps:
        # Prefer smaller, more specific UI elements over huge background containers
        specificity = 1.0 / (1.0 + math.log10(max(10.0, area / 100.0)))
        score = 0.50 + 0.30 * specificity + source_bonus + 0.05 * base_conf
    else:
        if dist > 120:
            return 0.0, dist, False
        proximity = max(0.0, 1.0 - (dist / 120.0))
        score = 0.55 * proximity + source_bonus + 0.05 * base_conf
    return round(min(1.0, score), 4), round(dist, 2), overlaps


class CursorTargetResolver:
    """Identifies what UI element the user's cursor is pointing at."""

    def resolve(
        self,
        cursor_x: int,
        cursor_y: int,
        *,
        ocr_boxes: Optional[List[OCRBox]] = None,
        accessibility_elements: Optional[List[Dict[str, Any]]] = None,
        vision_elements: Optional[List[Dict[str, Any]]] = None,
    ) -> CursorTargetResult:
        raw_candidates: List[TargetCandidate] = []
        containers: List[Tuple[str, Tuple[int, int, int, int]]] = []

        # 1. Accessibility elements
        for el in accessibility_elements or []:
            rect = el.get("rect")
            label = str(el.get("name") or el.get("label") or "").strip()
            if not rect or len(rect) != 4 or not label:
                continue
            x, y, w, h = int(rect[0]), int(rect[1]), max(1, int(rect[2])), max(1, int(rect[3]))
            role = str(el.get("role") or "control")
            score, dist, overlaps = _score_candidate(cursor_x, cursor_y, x, y, w, h, "accessibility", 0.95)
            if overlaps and w * h > 30_000:
                containers.append((label, (x, y, w, h)))
            if score > 0:
                raw_candidates.append(
                    TargetCandidate(
                        label=label,
                        role=role,
                        rect=(x, y, w, h),
                        source="accessibility",
                        score=score,
                        distance_px=dist,
                        overlaps_cursor=overlaps,
                        confidence=0.9,
                    )
                )

        # 2. Vision elements
        for el in vision_elements or []:
            rect = el.get("rect")
            label = str(el.get("label") or "").strip()
            if not rect or len(rect) != 4 or not label:
                continue
            x, y, w, h = int(rect[0]), int(rect[1]), max(1, int(rect[2])), max(1, int(rect[3]))
            role = str(el.get("role") or "element")
            score, dist, overlaps = _score_candidate(cursor_x, cursor_y, x, y, w, h, "vision", 0.8)
            if overlaps and w * h > 30_000:
                containers.append((label, (x, y, w, h)))
            if score > 0:
                raw_candidates.append(
                    TargetCandidate(
                        label=label,
                        role=role,
                        rect=(x, y, w, h),
                        source="vision",
                        score=score,
                        distance_px=dist,
                        overlaps_cursor=overlaps,
                        confidence=0.75,
                    )
                )

        # 3. OCR boxes
        for box in ocr_boxes or []:
            score, dist, overlaps = _score_candidate(
                cursor_x, cursor_y, box.x, box.y, box.w, box.h, "ocr", box.confidence
            )
            if score > 0:
                raw_candidates.append(
                    TargetCandidate(
                        label=box.text,
                        role=box.role_hint,
                        rect=(box.x, box.y, box.w, box.h),
                        source="ocr",
                        score=score,
                        distance_px=dist,
                        overlaps_cursor=overlaps,
                        confidence=max(0.4, box.confidence),
                    )
                )

        # Attach parent container if a larger enclosing container exists
        for cand in raw_candidates:
            cx, cy, cw, ch = cand.rect
            for cname, (px, py, pw, ph) in containers:
                if cname != cand.label and px <= cx and py <= cy and (px + pw) >= (cx + cw) and (py + ph) >= (cy + ch):
                    cand.parent_container = cname
                    break

        raw_candidates.sort(key=lambda c: (-c.score, c.distance_px))

        if not raw_candidates:
            return CursorTargetResult(
                cursor_x=cursor_x,
                cursor_y=cursor_y,
                best_target=None,
                candidates=[],
                ambiguous=False,
                confidence="LOW",
            )

        best = raw_candidates[0]
        ambiguous = False
        ambiguity_reason = ""
        if len(raw_candidates) >= 2:
            second = raw_candidates[1]
            same_label = best.label.lower() == second.label.lower()
            is_parent = best.parent_container and best.parent_container.lower() == second.label.lower()
            if not same_label and not is_parent:
                if (not best.overlaps_cursor and abs(best.score - second.score) <= 0.06) or (
                    best.overlaps_cursor and second.overlaps_cursor and abs(best.score - second.score) <= 0.04
                ):
                    ambiguous = True
                    ambiguity_reason = (
                        f"Cursor is between '{best.label}' ({best.distance_px}px) "
                        f"and '{second.label}' ({second.distance_px}px)."
                    )

        conf = "HIGH" if (best.overlaps_cursor and not ambiguous) else ("MEDIUM" if not ambiguous else "LOW")
        return CursorTargetResult(
            cursor_x=cursor_x,
            cursor_y=cursor_y,
            best_target=best,
            candidates=raw_candidates[:5],
            ambiguous=ambiguous,
            ambiguity_reason=ambiguity_reason,
            confidence=conf,
        )
