"""
core/interaction/bridge.py — Controlled Desktop Action & Capability Bridge.

Implements:
  OBSERVE -> IDENTIFY TARGET -> CHECK CONFIDENCE/RISK -> EXECUTE -> OBSERVE AGAIN -> VERIFY RESULT
"""
from __future__ import annotations

import io
import re
import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from core.appidentity import fold
from core.interaction.models import ActionRequest, ActionResult, ActionStatus, RiskLevel
from core.interaction.safety import RiskEvaluator, validate_target_safety, validate_workspace_path


def _image_dimensions(img_bytes: Optional[bytes]) -> Tuple[int, int]:
    """Return (width, height) of an encoded image, or (0, 0) if unavailable."""
    if not img_bytes:
        return 0, 0
    try:
        import PIL.Image
        with PIL.Image.open(io.BytesIO(img_bytes)) as im:
            return int(im.width), int(im.height)
    except Exception:
        return 0, 0


def _desktop_bounds_from_obs(obs: Any) -> Optional[Tuple[int, int, int, int]]:
    """Compute overall visible desktop bounds (left, top, right, bottom) from monitors."""
    mons = getattr(obs, "monitors", None) or []
    if not mons:
        w = int(getattr(obs, "screen_width", 0) or 0)
        h = int(getattr(obs, "screen_height", 0) or 0)
        if w > 0 and h > 0:
            return (0, 0, w, h)
        return None
    left = min(int(getattr(m, "left", 0)) for m in mons)
    top = min(int(getattr(m, "top", 0)) for m in mons)
    right = max(int(getattr(m, "right", getattr(m, "left", 0) + getattr(m, "width", 0))) for m in mons)
    bottom = max(int(getattr(m, "bottom", getattr(m, "top", 0) + getattr(m, "height", 0))) for m in mons)
    return (left, top, right, bottom)


def _contains_phrase(haystack: str, needle: str) -> bool:
    if not haystack or not needle:
        return False
    return bool(re.search(rf"(?<!\w){re.escape(needle)}(?!\w)", haystack))


def _score_label_match(query_raw: str, candidate_raw: str, base_conf: float = 0.85) -> Tuple[float, str]:
    """Score how well `candidate_raw` matches `query_raw` (0.0 = reject)."""
    q_norm = " ".join((query_raw or "").strip().lower().split())
    c_norm = " ".join((candidate_raw or "").strip().lower().split())
    q_fold = fold(query_raw)
    c_fold = fold(candidate_raw)
    if not q_fold or not c_fold:
        return 0.0, "UNKNOWN"

    if c_norm == q_norm or c_fold == q_fold:
        return 1.0, "HIGH"
    if _contains_phrase(c_norm, q_norm):
        return (0.90 if base_conf >= 0.7 else 0.75), ("HIGH" if base_conf >= 0.7 else "MEDIUM")
    if len(q_fold) >= 4 and q_fold in c_fold:
        # Penalize if candidate has much more unrelated text
        ratio = len(q_fold) / max(1, len(c_fold))
        if ratio >= 0.45:
            return round(0.60 + 0.20 * ratio, 3), "MEDIUM"
    return 0.0, "UNKNOWN"


class DesktopActionBridge:
    """Safe, verified desktop interaction executor."""

    def __init__(
        self,
        *,
        observe_fn: Optional[Callable[[], Any]] = None,
        resolve_fn: Optional[Callable[[Any, str], Dict[str, Any]]] = None,
        driver_fn: Optional[Callable[[ActionRequest, Optional[Tuple[int, int]]], str]] = None,
    ):
        self._observe_fn = observe_fn
        self._resolve_fn = resolve_fn
        self._driver_fn = driver_fn

    def _observe(self) -> Any:
        if self._observe_fn is not None:
            return self._observe_fn()
        from core.perception import DesktopPerceptionEngine
        return DesktopPerceptionEngine().observe(capture_screen=True, include_rois=True)

    @staticmethod
    def _default_resolve_target(obs_before: Any, target_query: str) -> Dict[str, Any]:
        """Resolve `target_query` into an exact bounding box using accessibility and OCR."""
        q = (target_query or "").strip()
        if not q:
            return {"coordinates": None, "confidence": "UNKNOWN", "ambiguous": False}

        matches: List[Dict[str, Any]] = []
        mon_left, mon_top = 0, 0
        mon_w = int(getattr(obs_before, "screen_width", 0) or 0)
        mon_h = int(getattr(obs_before, "screen_height", 0) or 0)
        mon_idx = getattr(obs_before, "active_monitor_index", None)
        for m in (getattr(obs_before, "monitors", []) or []):
            if getattr(m, "index", None) == mon_idx:
                mon_left = int(getattr(m, "left", 0))
                mon_top = int(getattr(m, "top", 0))
                mon_w = int(getattr(m, "width", mon_w) or mon_w)
                mon_h = int(getattr(m, "height", mon_h) or mon_h)
                break

        # 1. Try accessibility elements (screenview) — already in logical desktop coords
        try:
            from core import screenview
            view = screenview.look(allow_ocr=False)
            for el in (view.elements or [])[:300]:
                if getattr(el, "enabled", True) is False:
                    continue
                name = str(getattr(el, "name", "") or "").strip()
                rect = getattr(el, "rect", None)
                if not name or not rect or len(rect) != 4:
                    continue
                x, y, w, h = int(rect[0]), int(rect[1]), int(rect[2]), int(rect[3])
                if w <= 0 or h <= 0:
                    continue
                score, conf = _score_label_match(q, name, 0.95)
                if score > 0.0:
                    matches.append({
                        "label": name,
                        "rect": (x, y, w, h),
                        "bbox": {"x_min": x, "y_min": y, "x_max": x + w, "y_max": y + h},
                        "coordinates": (x + w // 2, y + h // 2),
                        "confidence": conf,
                        "score": score,
                        "source": "accessibility",
                        "transform": {"scale_x": 1.0, "scale_y": 1.0, "mon_left": mon_left, "mon_top": mon_top},
                    })
        except Exception:
            pass

        # 2. Spatial OCR — prefer full-resolution raw_screenshot_bytes if available
        raw_shot = getattr(obs_before, "raw_screenshot_bytes", None)
        proc_shot = getattr(obs_before, "screenshot_bytes", None)
        ocr_shot = raw_shot or proc_shot
        img_w, img_h = _image_dimensions(ocr_shot)
        if not img_w or not img_h:
            if raw_shot:
                img_w = int(getattr(obs_before, "raw_image_width", 0) or 0)
                img_h = int(getattr(obs_before, "raw_image_height", 0) or 0)
            else:
                img_w = int(getattr(obs_before, "processed_image_width", 0) or 0)
                img_h = int(getattr(obs_before, "processed_image_height", 0) or 0)

        scale_x = (mon_w / img_w) if (mon_w > 0 and img_w > 0) else 1.0
        scale_y = (mon_h / img_h) if (mon_h > 0 and img_h > 0) else 1.0

        if not matches and ocr_shot:
            try:
                from core.screen_intelligence import OCREngine
                boxes, _, _ = OCREngine().extract(ocr_shot)

                # Group boxes by line_id so multi-word targets ("API Key Management")
                # resolve to the exact union bounding box of the matched line/span.
                lines_by_id: Dict[int, List[Any]] = {}
                for b in boxes:
                    lines_by_id.setdefault(int(getattr(b, "line_id", -1)), []).append(b)

                def _to_desktop_rect(bx: int, by: int, bw: int, bh: int) -> Tuple[int, int, int, int]:
                    gx = mon_left + int(round(bx * scale_x))
                    gy = mon_top + int(round(by * scale_y))
                    gw = max(1, int(round(bw * scale_x)))
                    gh = max(1, int(round(bh * scale_y)))
                    return gx, gy, gw, gh

                for line_boxes in lines_by_id.values():
                    line_boxes.sort(key=lambda item: item.x)
                    # Check contiguous word spans on this line (exact phrase span beats full line)
                    n = len(line_boxes)
                    for i in range(n):
                        for j in range(i, n):
                            span = line_boxes[i:j + 1]
                            span_text = " ".join(s.text.strip() for s in span if s.text.strip())
                            avg_conf = sum(float(getattr(s, "confidence", 0.8)) for s in span) / len(span)
                            score, conf = _score_label_match(q, span_text, avg_conf)
                            if score > 0.0:
                                x0 = min(s.x for s in span)
                                y0 = min(s.y for s in span)
                                x1 = max(s.x + s.w for s in span)
                                y1 = max(s.y + s.h for s in span)
                                gx, gy, gw, gh = _to_desktop_rect(x0, y0, x1 - x0, y1 - y0)
                                matches.append({
                                    "label": span_text,
                                    "rect": (gx, gy, gw, gh),
                                    "bbox": {"x_min": gx, "y_min": gy, "x_max": gx + gw, "y_max": gy + gh},
                                    "coordinates": (gx + gw // 2, gy + gh // 2),
                                    "confidence": conf,
                                    "score": score,
                                    "source": "ocr",
                                    "transform": {
                                        "scale_x": round(scale_x, 4),
                                        "scale_y": round(scale_y, 4),
                                        "mon_left": mon_left,
                                        "mon_top": mon_top,
                                        "img_size": (img_w, img_h),
                                        "mon_size": (mon_w, mon_h),
                                    },
                                })
            except Exception:
                pass

        if not matches:
            return {
                "coordinates": None,
                "confidence": "UNKNOWN",
                "ambiguous": False,
                "label": target_query,
                "candidates": [],
                "transform": {"scale_x": round(scale_x, 4), "scale_y": round(scale_y, 4), "mon_left": mon_left, "mon_top": mon_top},
            }

        # Deduplicate overlapping rects for the same target, keeping highest score & tightest span
        matches.sort(key=lambda m: (-m["score"], m["rect"][2] * m["rect"][3]))
        deduped: List[Dict[str, Any]] = []
        for m in matches:
            mx, my = m["coordinates"]
            overlaps_existing = False
            for d in deduped:
                dx, dy, dw, dh = d["rect"]
                if dx <= mx < dx + dw and dy <= my < dy + dh and d["score"] >= m["score"]:
                    overlaps_existing = True
                    break
            if not overlaps_existing:
                deduped.append(m)

        top_score = deduped[0]["score"]
        top_pool = [m for m in deduped if abs(m["score"] - top_score) <= 0.05]
        if len(top_pool) > 1:
            return {
                "coordinates": None,
                "rect": top_pool[0]["rect"],
                "bbox": top_pool[0]["bbox"],
                "label": top_pool[0]["label"],
                "confidence": "LOW",
                "ambiguous": True,
                "candidates": [{"label": c["label"], "rect": c["rect"], "score": c["score"]} for c in top_pool[:5]],
                "transform": top_pool[0].get("transform", {}),
            }

        best = deduped[0]
        return {
            "coordinates": best["coordinates"],
            "rect": best["rect"],
            "bbox": best["bbox"],
            "label": best["label"],
            "confidence": best["confidence"],
            "score": best["score"],
            "source": best["source"],
            "ambiguous": False,
            "candidates": [{"label": c["label"], "rect": c["rect"], "score": c["score"]} for c in deduped[:5]],
            "transform": best.get("transform", {}),
        }

    def _execute_driver(
        self,
        req: ActionRequest,
        coords: Optional[Tuple[int, int]],
    ) -> str:
        if self._driver_fn is not None:
            return self._driver_fn(req, coords)

        import actions.computer_control as cc
        act = req.action_type.lower()
        if act in ("click", "double_click", "right_click"):
            if coords is None:
                raise RuntimeError("Coordinates required for click action.")
            btn = "right" if act == "right_click" else "left"
            clicks = 2 if act == "double_click" else 1
            return cc._click(coords[0], coords[1], button=btn, clicks=clicks)
        if act == "move":
            if coords is None:
                raise RuntimeError("Coordinates required for move action.")
            return cc._move(coords[0], coords[1])
        if act == "scroll":
            return cc._scroll(req.scroll_direction, req.scroll_amount)
        if act == "type":
            return cc._type(req.text)
        if act == "hotkey":
            return cc._hotkey(*req.keys)
        if act == "press":
            return cc._press(req.keys[0] if req.keys else req.text)
        if act == "focus_window":
            return cc._focus_window(req.target_query)
        raise ValueError(f"Unsupported desktop action: {req.action_type}")

    def run(
        self,
        req: ActionRequest,
        *,
        cancel_event: Optional[threading.Event] = None,
    ) -> ActionResult:
        risk, risk_reason = RiskEvaluator.classify(req)

        # 1. Approval gate for HIGH risk
        if risk == RiskLevel.HIGH and not req.approval_granted:
            return ActionResult(
                requested_action=req.action_type,
                target=req.target_query or str(req.coordinates or ""),
                status=ActionStatus.ACTION_BLOCKED,
                risk_level=risk,
                confidence="HIGH",
                error=risk_reason,
            )

        # 2. Workspace validation if specified
        ws_err = validate_workspace_path(req.workspace)
        if ws_err:
            return ActionResult(
                requested_action=req.action_type,
                target=req.workspace,
                status=ActionStatus.ACTION_BLOCKED,
                risk_level=risk,
                confidence="HIGH",
                error=ws_err,
            )

        if cancel_event is not None and cancel_event.is_set():
            return ActionResult(
                requested_action=req.action_type,
                target=req.target_query,
                status=ActionStatus.ACTION_BLOCKED,
                risk_level=risk,
                error="Cancelled before execution.",
            )

        # 3. OBSERVE (before)
        try:
            obs_before = self._observe()
            obs_ts = time.monotonic()
        except Exception as exc:
            return ActionResult(
                requested_action=req.action_type,
                target=req.target_query,
                status=ActionStatus.ACTION_FAILED,
                risk_level=risk,
                error=f"Pre-action observation failed: {exc}",
            )

        # 4. IDENTIFY TARGET & CHECK CONFIDENCE
        coords = req.coordinates
        rect: Optional[Tuple[int, int, int, int]] = None
        resolved_meta: Dict[str, Any] = {}
        target_label = req.target_query or (f"({coords[0]}, {coords[1]})" if coords else "")
        target_conf = "HIGH" if coords is not None else "MEDIUM"
        desktop_bounds = _desktop_bounds_from_obs(obs_before)

        def _resolve_from_obs(obs_obj: Any, ts_mono: float) -> Tuple[Optional[Tuple[int, int]], Optional[Tuple[int, int, int, int]], bool, str, str, Dict[str, Any], Optional[str]]:
            resolver = self._resolve_fn or self._default_resolve_target
            res = resolver(obs_obj, req.target_query) or {}
            c = res.get("coordinates")
            r = res.get("rect")
            amb = bool(res.get("ambiguous", False))
            conf = str(res.get("confidence", "LOW"))
            lbl = str(res.get("label") or req.target_query)
            err = validate_target_safety(
                rect=r,
                ambiguous=amb,
                confidence=conf,
                observed_mono_ts=ts_mono,
                max_age_sec=req.max_target_age_sec,
                click_coords=c,
                desktop_bounds=_desktop_bounds_from_obs(obs_obj),
            )
            return c, r, amb, conf, lbl, res, err

        if req.action_type in ("click", "double_click", "right_click", "move") and coords is None:
            coords, rect, ambiguous, target_conf, target_label, resolved_meta, safety_err = _resolve_from_obs(obs_before, obs_ts)

            # Freshness / window-movement check: if active window moved or resized since obs_before,
            # re-observe and re-resolve once so stale coordinates are never clicked.
            win_b = getattr(obs_before, "active_window", None)
            if not safety_err and coords is not None and win_b is not None and self._observe_fn is None:
                try:
                    from core.perception.win32_probe import get_active_window
                    live_win = get_active_window()
                    if live_win is not None and (
                        (live_win.left, live_win.top, live_win.right, live_win.bottom)
                        != (win_b.left, win_b.top, win_b.right, win_b.bottom)
                    ):
                        obs_before = self._observe()
                        obs_ts = time.monotonic()
                        desktop_bounds = _desktop_bounds_from_obs(obs_before)
                        coords, rect, ambiguous, target_conf, target_label, resolved_meta, safety_err = _resolve_from_obs(obs_before, obs_ts)
                except Exception:
                    pass

            if safety_err or coords is None:
                return ActionResult(
                    requested_action=req.action_type,
                    target=target_label,
                    status=ActionStatus.ACTION_BLOCKED,
                    risk_level=risk,
                    confidence=target_conf,
                    evidence={
                        "diagnostics": {
                            "requested_target": req.target_query,
                            "candidates": resolved_meta.get("candidates", []),
                            "target_bbox": rect,
                            "coordinate_transform": resolved_meta.get("transform", {}),
                            "dpi_scale": getattr(obs_before, "dpi_scale", 1.0),
                        }
                    },
                    error=safety_err or f"Could not locate target '{req.target_query}'.",
                )

        if cancel_event is not None and cancel_event.is_set():
            return ActionResult(
                requested_action=req.action_type,
                target=target_label,
                status=ActionStatus.ACTION_BLOCKED,
                risk_level=risk,
                error="Cancelled before driver execution.",
            )

        mouse_before_click = None
        cursor_obj = getattr(obs_before, "cursor", None)
        if cursor_obj is not None:
            mouse_before_click = (getattr(cursor_obj, "x", None), getattr(cursor_obj, "y", None))

        click_inside_target = bool(
            rect is not None and coords is not None
            and rect[0] <= coords[0] < rect[0] + rect[2]
            and rect[1] <= coords[1] < rect[1] + rect[3]
        )

        # 5. EXECUTE
        try:
            driver_out = self._execute_driver(req, coords)
        except Exception as exc:
            return ActionResult(
                requested_action=req.action_type,
                target=target_label,
                status=ActionStatus.ACTION_FAILED,
                risk_level=risk,
                executed=False,
                confidence=target_conf,
                error=f"Execution failed: {exc}",
            )

        # 6. OBSERVE AGAIN (after)
        try:
            obs_after = self._observe()
        except Exception as exc:
            return ActionResult(
                requested_action=req.action_type,
                target=target_label,
                status=ActionStatus.ACTION_UNCERTAIN,
                risk_level=risk,
                executed=True,
                verified=False,
                confidence="LOW",
                evidence={
                    "driver_output": driver_out,
                    "recovery_hint": (
                        "Post-action observation failed — re-observe before the "
                        "next action to avoid acting on stale state."
                    ),
                },
                error=f"Post-action observation failed: {exc}",
            )

        # 7. VERIFY RESULT (never assume click == success)
        win_before = getattr(getattr(obs_before, "active_window", None), "title", "")
        win_after = getattr(getattr(obs_after, "active_window", None), "title", "")
        raw_w = getattr(obs_before, "raw_image_width", 0)
        raw_h = getattr(obs_before, "raw_image_height", 0)
        proc_w = getattr(obs_before, "processed_image_width", 0)
        proc_h = getattr(obs_before, "processed_image_height", 0)
        regions_before = getattr(obs_before, "regions", None) or {}
        roi_offsets = {
            k: (getattr(v, "left", 0), getattr(v, "top", 0), getattr(v, "width", 0), getattr(v, "height", 0))
            for k, v in regions_before.items()
        }
        diagnostics = {
            "requested_target": req.target_query,
            "detected_target_text": target_label,
            "candidates": resolved_meta.get("candidates", []),
            "confidence": target_conf,
            "orig_screenshot_size": (raw_w, raw_h),
            "processed_screenshot_size": (proc_w, proc_h),
            "monitor_bounds": desktop_bounds,
            "dpi_scale": getattr(obs_before, "dpi_scale", 1.0),
            "roi_offsets": roi_offsets,
            "target_bbox": rect,
            "click_coordinates": coords,
            "mouse_before_click": mouse_before_click,
            "coordinate_transform": resolved_meta.get("transform", {}),
            "click_inside_target": click_inside_target,
        }
        evidence = {
            "driver_output": driver_out,
            "window_before": win_before,
            "window_after": win_after,
            "coordinates": coords,
            "diagnostics": diagnostics,
        }

        verified: Optional[bool] = None
        if req.verify_fn is not None:
            try:
                verified = bool(req.verify_fn(obs_before, obs_after))
            except Exception:
                verified = False
        elif req.expected_window_title:
            verified = req.expected_window_title.lower() in (win_after or "").lower()
        elif req.expected_workspace:
            ws_p = Path(req.expected_workspace)
            verified = ws_p.exists() and ws_p.is_dir() and (
                ws_p.name.lower() in (win_after or "").lower() or req.action_type != "open_project"
            )

        if verified is True:
            return ActionResult(
                requested_action=req.action_type,
                target=target_label,
                status=ActionStatus.ACTION_VERIFIED,
                risk_level=risk,
                executed=True,
                verified=True,
                confidence="HIGH",
                evidence=evidence,
            )
        if verified is False:
            # Failure recovery: re-observe to get current window state
            recovery_hint = ""
            try:
                obs_recovery = self._observe()
                win_recovery = getattr(getattr(obs_recovery, "active_window", None), "title", "")
                if win_recovery and win_recovery != win_before:
                    recovery_hint = (
                        f"Active window changed to '{win_recovery}' — "
                        "re-observe before retrying the action."
                    )
                else:
                    recovery_hint = (
                        "Window unchanged after action. "
                        "Consider scrolling, waiting, or re-identifying the target."
                    )
            except Exception:
                recovery_hint = "Re-observe failed; retry with a fresh observation."
            evidence["recovery_hint"] = recovery_hint
            return ActionResult(
                requested_action=req.action_type,
                target=target_label,
                status=ActionStatus.ACTION_FAILED,
                risk_level=risk,
                executed=True,
                verified=False,
                confidence="MEDIUM",
                evidence=evidence,
                error="Post-action verification did not match expected state.",
            )

        return ActionResult(
            requested_action=req.action_type,
            target=target_label,
            status=ActionStatus.ACTION_EXECUTED,
            risk_level=risk,
            executed=True,
            verified=False,
            confidence=target_conf,
            evidence=evidence,
        )


class CapabilityBroker:
    """Unified registry view across coding executors, desktop interaction, and tasks."""

    def __init__(self, player=None):
        self.player = player

    def list_capabilities(self) -> List[Dict[str, Any]]:
        caps: List[Dict[str, Any]] = []
        try:
            from core.pm import ExecutorRegistry
            for item in ExecutorRegistry(player=self.player).summary():
                caps.append({
                    "name": item["name"],
                    "category": "coding_executor",
                    "available": bool(item.get("available")),
                    "workspace_support": True,
                    "supports_timeout": bool(item.get("supports_timeout", True)),
                    "supports_cancel": bool(item.get("supports_cancel", False)),
                    "verification_support": True,
                    "risk_level": "MEDIUM",
                })
        except Exception:
            pass

        try:
            import pyautogui  # noqa: F401
            desktop_avail = True
        except Exception:
            desktop_avail = False

        caps.append({
            "name": "open_app",
            "category": "application_launch",
            "available": True,
            "workspace_support": False,
            "supports_timeout": True,
            "supports_cancel": False,
            "verification_support": True,
            "risk_level": "LOW",
        })

        caps.append({
            "name": "desktop_interaction",
            "category": "gui_control",
            "available": desktop_avail,
            "workspace_support": False,
            "supports_timeout": True,
            "supports_cancel": True,
            "verification_support": True,
            "risk_level": "LOW_TO_HIGH",
        })
        return caps
