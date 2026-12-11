"""
core/interaction/bridge.py — Controlled Desktop Action & Capability Bridge.

Implements:
  OBSERVE -> IDENTIFY TARGET -> CHECK CONFIDENCE/RISK -> EXECUTE -> OBSERVE AGAIN -> VERIFY RESULT
"""
from __future__ import annotations

import threading
import time
from pathlib import Path
from typing import Any, Callable, Dict, List, Optional, Tuple

from core.interaction.models import ActionRequest, ActionResult, ActionStatus, RiskLevel
from core.interaction.safety import RiskEvaluator, validate_target_safety, validate_workspace_path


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
        """Resolve `target_query` using accessibility elements and OCR boxes from `obs_before`."""
        q = (target_query or "").strip().lower()
        if not q:
            return {"coordinates": None, "confidence": "UNKNOWN", "ambiguous": False}

        matches: List[Dict[str, Any]] = []

        # 1. Try accessibility elements (screenview)
        try:
            from core import screenview
            view = screenview.look(allow_ocr=False)
            for el in (view.elements or [])[:150]:
                name = str(getattr(el, "name", "") or "").strip()
                rect = getattr(el, "rect", None)
                if not name or not rect or len(rect) != 4:
                    continue
                if q in name.lower():
                    x, y, w, h = int(rect[0]), int(rect[1]), max(1, int(rect[2])), max(1, int(rect[3]))
                    matches.append({
                        "label": name,
                        "rect": (x, y, w, h),
                        "coordinates": (x + w // 2, y + h // 2),
                        "confidence": "HIGH" if name.lower() == q else "MEDIUM",
                        "source": "accessibility",
                    })
        except Exception:
            pass

        # 2. Fallback / supplement with Spatial OCR on obs_before.screenshot_bytes
        shot = getattr(obs_before, "screenshot_bytes", None)
        if not matches and shot:
            try:
                from core.screen_intelligence import OCREngine
                boxes, _, _ = OCREngine().extract(shot)
                # Map image coords to global monitor coords
                mon_left, mon_top = 0, 0
                mon_idx = getattr(obs_before, "active_monitor_index", None)
                for m in (getattr(obs_before, "monitors", []) or []):
                    if getattr(m, "index", None) == mon_idx:
                        mon_left = int(getattr(m, "left", 0))
                        mon_top = int(getattr(m, "top", 0))
                        break
                for b in boxes:
                    if q in b.text.lower():
                        gx = mon_left + int(b.x)
                        gy = mon_top + int(b.y)
                        matches.append({
                            "label": b.text,
                            "rect": (gx, gy, int(b.w), int(b.h)),
                            "coordinates": (gx + int(b.w) // 2, gy + int(b.h) // 2),
                            "confidence": "HIGH" if b.text.lower() == q and b.confidence >= 0.7 else "MEDIUM",
                            "source": "ocr",
                        })
            except Exception:
                pass

        if not matches:
            return {"coordinates": None, "confidence": "UNKNOWN", "ambiguous": False, "label": target_query}

        # Exact match beats partial match; multiple matches of equal rank are ambiguous
        exact = [m for m in matches if m["label"].lower() == q]
        pool = exact or matches
        if len(pool) > 1:
            return {
                "coordinates": pool[0]["coordinates"],
                "rect": pool[0]["rect"],
                "label": pool[0]["label"],
                "confidence": "LOW",
                "ambiguous": True,
            }
        best = pool[0]
        return {
            "coordinates": best["coordinates"],
            "rect": best["rect"],
            "label": best["label"],
            "confidence": best["confidence"],
            "ambiguous": False,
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
        target_label = req.target_query or (f"({coords[0]}, {coords[1]})" if coords else "")
        target_conf = "HIGH" if coords is not None else "MEDIUM"

        if req.action_type in ("click", "double_click", "right_click", "move") and coords is None:
            resolver = self._resolve_fn or self._default_resolve_target
            resolved = resolver(obs_before, req.target_query) or {}
            coords = resolved.get("coordinates")
            rect = resolved.get("rect")
            ambiguous = bool(resolved.get("ambiguous", False))
            target_conf = str(resolved.get("confidence", "LOW"))
            target_label = str(resolved.get("label") or req.target_query)

            safety_err = validate_target_safety(
                rect=rect,
                ambiguous=ambiguous,
                confidence=target_conf,
                observed_mono_ts=obs_ts,
                max_age_sec=req.max_target_age_sec,
            )
            if safety_err or coords is None:
                return ActionResult(
                    requested_action=req.action_type,
                    target=target_label,
                    status=ActionStatus.ACTION_BLOCKED,
                    risk_level=risk,
                    confidence=target_conf,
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
                evidence={"driver_output": driver_out},
                error=f"Post-action observation failed: {exc}",
            )

        # 7. VERIFY RESULT (never assume click == success)
        win_before = getattr(getattr(obs_before, "active_window", None), "title", "")
        win_after = getattr(getattr(obs_after, "active_window", None), "title", "")
        evidence = {
            "driver_output": driver_out,
            "window_before": win_before,
            "window_after": win_after,
            "coordinates": coords,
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
