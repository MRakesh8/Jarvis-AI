"""
tests/test_phase8_interaction.py — Phase 8 Controlled Desktop Interaction & Bridge tests.
"""
from __future__ import annotations

import sys
import tempfile
import threading
import time
import unittest
from pathlib import Path
from types import SimpleNamespace

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.action_loader import discover_actions
from core.interaction import (
    ActionRequest,
    ActionStatus,
    CapabilityBroker,
    DesktopActionBridge,
    RiskEvaluator,
    RiskLevel,
    validate_target_safety,
)


class TestPhase8Interaction(unittest.TestCase):
    def test_observe_click_observe_verify_success_and_mismatch(self):
        win_state = {"title": "Antigravity - Workspace"}
        calls = []

        def obs():
            return SimpleNamespace(active_window=SimpleNamespace(title=win_state["title"]))

        def resolve(o, q):
            return {"coordinates": (120, 220), "rect": (100, 205, 160, 30), "ambiguous": False, "confidence": "HIGH", "label": "Chat-bot"}

        def driver(req, coords):
            calls.append((req.action_type, coords))
            if req.target_query == "Chat-bot":
                win_state["title"] = "Antigravity - Chat-bot"
            return "clicked"

        bridge = DesktopActionBridge(observe_fn=obs, resolve_fn=resolve, driver_fn=driver)
        res = bridge.run(ActionRequest(action_type="click", target_query="Chat-bot", expected_window_title="Chat-bot"))
        self.assertEqual(res.status, ActionStatus.ACTION_VERIFIED)
        self.assertTrue(res.executed)
        self.assertTrue(res.verified)
        self.assertEqual(calls, [("click", (120, 220))])

        # Click alone without window change fails verification when expected_window_title is set
        win_state["title"] = "Antigravity - Workspace"
        res_fail = bridge.run(ActionRequest(action_type="click", target_query="Other", expected_window_title="Chat-bot"))
        self.assertEqual(res_fail.status, ActionStatus.ACTION_FAILED)
        self.assertTrue(res_fail.executed)
        self.assertFalse(res_fail.verified)

        # Without verification predicate, status is ACTION_EXECUTED (not ACTION_VERIFIED)
        res_exec = bridge.run(ActionRequest(action_type="type", text="hello"))
        self.assertEqual(res_exec.status, ActionStatus.ACTION_EXECUTED)
        self.assertFalse(res_exec.verified)

    def test_ambiguity_stale_container_and_low_confidence_blocked(self):
        bridge_amb = DesktopActionBridge(
            observe_fn=lambda: SimpleNamespace(active_window=SimpleNamespace(title="App")),
            resolve_fn=lambda o, q: {"coordinates": (10, 10), "rect": (0, 0, 50, 20), "ambiguous": True, "confidence": "LOW"},
            driver_fn=lambda r, c: "should not run",
        )
        r_amb = bridge_amb.run(ActionRequest(action_type="click", target_query="Save"))
        self.assertEqual(r_amb.status, ActionStatus.ACTION_BLOCKED)
        self.assertFalse(r_amb.executed)

        # Stale target check
        err_stale = validate_target_safety(
            rect=(0, 0, 50, 20),
            ambiguous=False,
            confidence="HIGH",
            observed_mono_ts=time.monotonic() - 10.0,
            max_age_sec=2.0,
        )
        self.assertIn("stale", err_stale.lower())

        # Huge enclosing panel rejected
        err_big = validate_target_safety(
            rect=(0, 0, 1000, 800),
            ambiguous=False,
            confidence="HIGH",
            observed_mono_ts=time.monotonic(),
        )
        self.assertIn("large enclosing container", err_big.lower())

    def test_risk_classification_approval_gates_workspace_and_cancel(self):
        risk, _ = RiskEvaluator.classify(ActionRequest(action_type="click", target_query="Delete database"))
        self.assertEqual(risk, RiskLevel.HIGH)

        bridge = DesktopActionBridge(
            observe_fn=lambda: SimpleNamespace(active_window=SimpleNamespace(title="App")),
            driver_fn=lambda r, c: "ok",
        )
        # Blocked without approval
        r_blk = bridge.run(ActionRequest(action_type="click", target_query="Delete database", coordinates=(10, 10)))
        self.assertEqual(r_blk.status, ActionStatus.ACTION_BLOCKED)

        # Allowed with approval
        r_ok = bridge.run(ActionRequest(action_type="click", target_query="Delete database", coordinates=(10, 10), approval_granted=True))
        self.assertEqual(r_ok.status, ActionStatus.ACTION_EXECUTED)

        # Missing workspace blocked
        with tempfile.TemporaryDirectory() as tmp:
            missing = str(Path(tmp) / "missing_ws")
            r_ws = bridge.run(ActionRequest(action_type="hotkey", keys=("ctrl", "s"), workspace=missing))
            self.assertEqual(r_ws.status, ActionStatus.ACTION_BLOCKED)
            self.assertFalse(Path(missing).exists())

        # Cancellation before execution
        ev = threading.Event()
        ev.set()
        r_can = bridge.run(ActionRequest(action_type="scroll"), cancel_event=ev)
        self.assertEqual(r_can.status, ActionStatus.ACTION_BLOCKED)

    def test_post_observation_failure_returns_uncertain_and_driver_failure_returns_failed(self):
        calls = {"n": 0}

        def obs_flaky():
            calls["n"] += 1
            if calls["n"] == 1:
                return SimpleNamespace(active_window=SimpleNamespace(title="App"))
            raise RuntimeError("BitBlt lost")

        b1 = DesktopActionBridge(observe_fn=obs_flaky, driver_fn=lambda r, c: "clicked")
        r1 = b1.run(ActionRequest(action_type="click", coordinates=(10, 10)))
        self.assertEqual(r1.status, ActionStatus.ACTION_UNCERTAIN)
        self.assertTrue(r1.executed)
        self.assertFalse(r1.verified)

        b2 = DesktopActionBridge(
            observe_fn=lambda: SimpleNamespace(active_window=SimpleNamespace(title="App")),
            driver_fn=lambda r, c: (_ for _ in ()).throw(RuntimeError("Click error")),
        )
        r2 = b2.run(ActionRequest(action_type="click", coordinates=(10, 10)))
        self.assertEqual(r2.status, ActionStatus.ACTION_FAILED)
        self.assertFalse(r2.executed)

    def test_capability_broker_and_action_discovery(self):
        caps = CapabilityBroker().list_capabilities()
        names = {c["name"] for c in caps}
        self.assertIn("agy_cli", names)
        self.assertIn("dev_agent", names)
        self.assertIn("desktop_interaction", names)

        reg = discover_actions(ROOT / "actions", logger=lambda *_: None)
        self.assertTrue(reg.has("desktop_interaction"))
        out = reg.run("desktop_interaction", {"action": "capabilities"})
        self.assertIn("available execution capabilities", out.lower())

    def test_default_ocr_target_resolution_and_ambiguity_blocking(self):
        from PIL import Image, ImageDraw
        import io
        from unittest.mock import patch

        img = Image.new("RGB", (400, 160), color=(255, 255, 255))
        d = ImageDraw.Draw(img)
        d.text((30, 40), "Chat-bot", fill=(0, 0, 0))
        buf = io.BytesIO()
        img.save(buf, format="PNG")
        png_bytes = buf.getvalue()

        obs = SimpleNamespace(
            active_window=SimpleNamespace(title="Antigravity"),
            screenshot_bytes=png_bytes,
            active_monitor_index=1,
            monitors=[SimpleNamespace(index=1, left=-1920, top=0)],
        )
        # Mock OCREngine.extract to return deterministic coordinates
        with patch("core.screen_intelligence.OCREngine.extract", return_value=(
            [SimpleNamespace(text="Chat-bot", x=30, y=40, w=80, h=20, confidence=0.92)],
            ["Chat-bot"],
            "mock",
        )):
            resolved = DesktopActionBridge._default_resolve_target(obs, "Chat-bot")
            self.assertFalse(resolved["ambiguous"])
            self.assertEqual(resolved["confidence"], "HIGH")
            # Global coordinates include monitor offset (-1920 + 30 + 40, 0 + 40 + 10)
            self.assertEqual(resolved["coordinates"], (-1850, 50))

        # Two matching OCR targets -> ambiguous -> blocked
        with patch("core.screen_intelligence.OCREngine.extract", return_value=(
            [
                SimpleNamespace(text="Save", x=10, y=10, w=40, h=20, confidence=0.9),
                SimpleNamespace(text="Save", x=100, y=10, w=40, h=20, confidence=0.9),
            ],
            ["Save Save"],
            "mock",
        )):
            res_amb = DesktopActionBridge._default_resolve_target(obs, "Save")
            self.assertTrue(res_amb["ambiguous"])
            self.assertEqual(res_amb["confidence"], "LOW")


if __name__ == "__main__":
    unittest.main()
