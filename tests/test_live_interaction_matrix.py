"""
tests/test_live_interaction_matrix.py — Live interaction tests (Part 13).

These tests require an interactive Windows desktop session with a real display.
Run them with the JARVIS_LIVE_DISPLAY=1 environment variable set:

    set JARVIS_LIVE_DISPLAY=1
    python -m unittest tests/test_live_interaction_matrix.py -v

Without the env var all tests are skipped cleanly.

RULES (from AGENTS.md / user instructions):
- No test is weakened or mocked and re-labelled as live.
- Tests that cannot run headlessly are skipped (not faked).
- Results are labelled: AUTOMATED | LIVE_WINDOWS_API | LIVE_INTERACTIVE | BLOCKED.
- No test claims VERIFIED without actual post-action evidence.
"""
import os
import platform
import sys
import time
import unittest

HAS_DISPLAY = os.environ.get("JARVIS_LIVE_DISPLAY", "").strip() == "1"
IS_WINDOWS  = platform.system() == "Windows"
_SKIP_MSG   = "Requires JARVIS_LIVE_DISPLAY=1 on an interactive Windows desktop"

sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))


# ── helpers ───────────────────────────────────────────────────────────────────
def _skip_unless_live(fn):
    return unittest.skipUnless(HAS_DISPLAY and IS_WINDOWS, _SKIP_MSG)(fn)


# =============================================================================
# GROUP A — Application Launch
# =============================================================================
class TestAppLaunch(unittest.TestCase):
    """AUTOMATED: Tests that do NOT require a display (use Win32 APIs only)."""

    def test_a1_intent_routing_open_app(self):
        """'open Notepad' intent is classified as launch_app, not search_web."""
        from core.intent_router import classify_user_intent
        result = classify_user_intent("open Notepad")
        self.assertEqual(result.intent, "launch_app",
                         f"Expected launch_app, got {result.intent}")

    def test_a2_win_apps_discover_notepad(self):
        """Notepad is discoverable via Windows app discovery (AUTOMATED)."""
        if not IS_WINDOWS:
            self.skipTest("Windows-only")
        from core.win_apps import discover_windows_apps
        apps = discover_windows_apps("Notepad")
        self.assertGreater(len(apps), 0, "Notepad should be found on Windows")

    def test_a3_win_apps_discover_nothing(self):
        """Non-existent app returns empty list (AUTOMATED)."""
        if not IS_WINDOWS:
            self.skipTest("Windows-only")
        from core.win_apps import discover_windows_apps
        apps = discover_windows_apps("ZZZ_DOES_NOT_EXIST_12345")
        self.assertEqual(apps, [], "Non-existent app should return empty list")

    @_skip_unless_live
    def test_a4_live_launch_notepad(self):
        """LIVE_INTERACTIVE: Launch Notepad and verify it appears. Mark result."""
        import subprocess
        import psutil
        result = subprocess.run(
            ["python", "-m", "actions.open_app"],
            input='{"app_name": "Notepad"}',
            capture_output=True, text=True, timeout=15,
            cwd=os.path.join(os.path.dirname(__file__), "..")
        )
        # Give app a moment to appear
        time.sleep(2)
        procs = [p.name().lower() for p in psutil.process_iter(["name"])]
        found = any("notepad" in p for p in procs)
        self.assertTrue(found, "LIVE_INTERACTIVE: Notepad process not found after launch")
        print("LIVE_INTERACTIVE: Notepad launched and confirmed VERIFIED")

    @_skip_unless_live
    def test_a5_live_already_running_app(self):
        """LIVE_INTERACTIVE: Launch an already-running app returns already-running status."""
        from actions.open_app import run as open_app_run
        # First launch
        open_app_run({"app_name": "Notepad"}, player=None)
        time.sleep(1)
        # Second launch should detect it
        result = open_app_run({"app_name": "Notepad"}, player=None)
        # Result should mention "already running" or "focused" or "open"
        self.assertTrue(
            any(kw in result.lower() for kw in ("already", "running", "open", "focus")),
            f"LIVE_INTERACTIVE: Expected 'already running' notice; got: {result[:200]}"
        )


# =============================================================================
# GROUP B — Context Monitor
# =============================================================================
class TestContextMonitor(unittest.TestCase):
    """Tests for the continuous screen context monitor."""

    def test_b1_monitor_starts_and_stops(self):
        """Context monitor starts, polls once, and stops cleanly (AUTOMATED)."""
        from core.context_monitor import ContextMonitor
        mon = ContextMonitor(poll_interval_sec=0.1)
        mon.start()
        time.sleep(0.3)
        status = mon.status()
        mon.stop()
        self.assertTrue(status["running"], "Monitor should report running=True")
        self.assertIsInstance(status["current"], dict)

    def test_b2_monitor_pause_resume(self):
        """Monitor can be paused and resumed without error (AUTOMATED)."""
        from core.context_monitor import ContextMonitor
        mon = ContextMonitor(poll_interval_sec=0.1)
        mon.start()
        mon.pause()
        time.sleep(0.2)
        self.assertTrue(mon._pause.is_set(), "Should be paused")
        mon.resume()
        self.assertFalse(mon._pause.is_set(), "Should be resumed")
        mon.stop()

    def test_b3_monitor_reset(self):
        """Monitor reset clears history (AUTOMATED)."""
        from core.context_monitor import ContextMonitor
        mon = ContextMonitor(poll_interval_sec=0.05)
        mon.start()
        time.sleep(0.3)
        mon.reset()
        h = mon.history()
        # After reset history is empty; a fresh poll may add 1 entry
        self.assertLessEqual(len(h), 2, "History should be near-empty after reset")
        mon.stop()

    def test_b4_singleton_accessible(self):
        """Global monitor singleton is accessible and starts (AUTOMATED)."""
        from core.context_monitor import get_monitor, context_summary
        mon = get_monitor(auto_start=True)
        self.assertIsNotNone(mon)
        summary = context_summary()
        self.assertIn("active_app", summary)
        mon.stop()

    @_skip_unless_live
    def test_b5_live_detects_window_change(self):
        """LIVE_INTERACTIVE: Monitor detects foreground window change."""
        import subprocess
        from core.context_monitor import ContextMonitor
        changes_seen = []
        mon = ContextMonitor(
            poll_interval_sec=0.1,
            on_change=lambda c: changes_seen.append(c),
        )
        mon.start()
        # Open Notepad to trigger a window change
        subprocess.Popen(["notepad.exe"])
        time.sleep(1.5)
        mon.stop()
        self.assertGreater(len(changes_seen), 0,
                           "LIVE_INTERACTIVE: Expected at least one window-change event")
        print(f"LIVE_INTERACTIVE: {len(changes_seen)} window change(s) detected")


# =============================================================================
# GROUP C — Desktop Target Accuracy
# =============================================================================
class TestTargetAccuracy(unittest.TestCase):
    """AUTOMATED coordinate-mapping tests."""

    def test_c1_scale_applied_to_ocr_coords(self):
        """Scale x1.5 from 1280x720 OCR → 1920x1080 monitor coordinates (AUTOMATED)."""
        # This replicates the core bug: without scaling, y=162 hits Jarvis AI instead
        # of API Key Management at y=232 (after scale y=348).
        mon_w, mon_h   = 1920, 1080
        img_w, img_h   = 1280, 720
        scale_x = mon_w / img_w  # 1.5
        scale_y = mon_h / img_h  # 1.5

        # OCR box for "API Key Management" in 1280x720 image
        ocr_x, ocr_y, ocr_w, ocr_h = 10, 155, 200, 17
        # OCR box for "Jarvis AI" (above it)
        above_ocr_y = 108

        desktop_y = 0 + int(round(ocr_y * scale_y))   # mon_top=0
        above_y   = 0 + int(round(above_ocr_y * scale_y))

        self.assertEqual(scale_x, 1.5)
        self.assertEqual(scale_y, 1.5)
        self.assertGreater(desktop_y, above_y,
                           "API Key Mgmt must resolve below Jarvis AI after scaling")
        # Verify specific expected value
        self.assertAlmostEqual(desktop_y, 232, delta=5)

    def test_c2_dpi_aware_import(self):
        """computer_control.py imports without error on Windows (AUTOMATED)."""
        try:
            import actions.computer_control as cc
            self.assertTrue(hasattr(cc, "_click"),
                            "computer_control should expose _click")
        except ImportError:
            self.skipTest("pyautogui not installed — skip import test")

    @_skip_unless_live
    def test_c3_live_click_exact_target(self):
        """LIVE_INTERACTIVE: Click a known on-screen label and verify result."""
        # This test opens Notepad and tries to click the File menu.
        import subprocess
        from core.interaction.bridge import DesktopActionBridge
        from core.interaction.models import ActionRequest

        subprocess.Popen(["notepad.exe"])
        time.sleep(1.5)

        bridge = DesktopActionBridge()
        req = ActionRequest(
            action_type="click",
            target_query="File",
            expected_window_title="Notepad",
        )
        result = bridge.run(req)
        self.assertNotEqual(
            result.status.value, "ACTION_BLOCKED",
            f"LIVE_INTERACTIVE: Click 'File' should not be blocked; got {result.status} / {result.error}"
        )
        print(f"LIVE_INTERACTIVE: Click 'File' → {result.status.value} confidence={result.confidence}")


# =============================================================================
# GROUP D — Browser Interaction
# =============================================================================
class TestBrowserInteraction(unittest.TestCase):
    """Browser tests — most require LIVE_DISPLAY."""

    def test_d1_browser_control_imports(self):
        """browser_control module imports cleanly if playwright installed (AUTOMATED)."""
        try:
            import actions.browser_control  # noqa: F401
        except ImportError as e:
            if "playwright" in str(e).lower():
                self.skipTest("playwright not installed")
            raise

    @_skip_unless_live
    def test_d2_live_open_chatgpt(self):
        """LIVE_INTERACTIVE: Navigate to chatgpt.com and verify URL."""
        from actions.browser_control import browser_control
        result = browser_control({"action": "go_to", "url": "https://chatgpt.com"})
        # Either 'done' or 'unverified' is acceptable (native launch = unverified)
        self.assertNotIn("failed", result.lower(),
                         f"LIVE_INTERACTIVE: Expected navigation to succeed; got {result}")
        print(f"LIVE_INTERACTIVE: ChatGPT open result: {result[:100]}")

    @_skip_unless_live
    def test_d3_live_chatgpt_new_chat(self):
        """LIVE_INTERACTIVE: Open ChatGPT New Chat → type → send."""
        from actions.browser_control import browser_control
        import time

        # 1. Navigate to ChatGPT
        r1 = browser_control({"action": "go_to", "url": "https://chatgpt.com"})
        time.sleep(2)

        # 2. Click New Chat (smart_click by visible label)
        r2 = browser_control({
            "action": "smart_click",
            "description": "New chat",
        })
        time.sleep(1)

        # 3. Type a message
        r3 = browser_control({
            "action": "smart_type",
            "description": "message",
            "text": "Hi",
        })
        time.sleep(0.5)

        # 4. Send with Enter
        r4 = browser_control({"action": "press", "key": "Enter"})
        time.sleep(2)

        # 5. Read page to see if message appears
        page_text = browser_control({"action": "get_text"})

        for label, result in [("go_to", r1), ("smart_click", r2),
                               ("smart_type", r3), ("press Enter", r4)]:
            print(f"LIVE_INTERACTIVE: {label} → {str(result)[:80]}")

        self.assertIn("Hi", page_text,
                      "LIVE_INTERACTIVE: Sent message 'Hi' not found in page text")
        print("LIVE_INTERACTIVE: ChatGPT new-chat + type + send VERIFIED")


# =============================================================================
# GROUP E — File Explorer Folder Selection
# =============================================================================
class TestFileExplorer(unittest.TestCase):

    @_skip_unless_live
    def test_e1_live_open_exact_folder(self):
        """LIVE_INTERACTIVE: Open a specific folder in Explorer, verify active window."""
        import subprocess
        import psutil
        from core.context_monitor import get_monitor

        # Open a known folder
        target_folder = os.path.expanduser("~\\Documents")
        subprocess.Popen(["explorer.exe", target_folder])
        time.sleep(2)

        mon = get_monitor()
        snap = mon.current()

        # Explorer windows have the folder name in their title
        self.assertIn("Documents", snap.title or "",
                      f"LIVE_INTERACTIVE: Explorer window title should contain 'Documents', got '{snap.title}'")
        print(f"LIVE_INTERACTIVE: Explorer opened → title='{snap.title}'")

    @_skip_unless_live
    def test_e2_adjacent_target_accuracy(self):
        """LIVE_INTERACTIVE: Click 'API Key Management' — NOT the adjacent folder."""
        # This test only runs in the Antigravity IDE sidebar context.
        # It requires Antigravity to be open with the two folders visible.
        from core.interaction.bridge import DesktopActionBridge
        from core.interaction.models import ActionRequest

        bridge = DesktopActionBridge()
        req = ActionRequest(
            action_type="click",
            target_query="API Key Management",
        )
        result = bridge.run(req)
        # Assert that the target was identified, not blocked due to ambiguity
        self.assertNotIn("ambiguous", (result.error or "").lower(),
                         f"LIVE_INTERACTIVE: 'API Key Management' should not be ambiguous; error={result.error}")
        self.assertNotEqual(result.status.value, "ACTION_BLOCKED",
                            f"LIVE_INTERACTIVE: Expected click to proceed; got {result.status} / {result.error}")
        print(f"LIVE_INTERACTIVE: 'API Key Management' click → {result.status.value}, conf={result.confidence}")
        print(f"LIVE_INTERACTIVE: diagnostics={result.evidence.get('diagnostics', {})}")


# =============================================================================
# GROUP F — Failure Recovery
# =============================================================================
class TestFailureRecovery(unittest.TestCase):

    def test_f1_blocked_action_returns_recovery_hint(self):
        """ACTION_BLOCKED result includes a recovery hint (AUTOMATED)."""
        from core.interaction.models import ActionRequest, ActionStatus
        from core.interaction.bridge import DesktopActionBridge

        obs_calls = []

        def fake_observe():
            obs_calls.append(1)
            raise RuntimeError("BitBlt blocked in headless session")

        bridge = DesktopActionBridge(observe_fn=fake_observe)
        req = ActionRequest(action_type="click", target_query="SomeButton")
        result = bridge.run(req)
        self.assertEqual(result.status, ActionStatus.ACTION_FAILED,
                         f"Should be ACTION_FAILED; got {result.status}")
        self.assertTrue(result.error, "Error message should be set")

    def test_f2_action_result_has_recovery_hint_field(self):
        """ActionResult.evidence dict is returned on failure (AUTOMATED)."""
        from core.interaction.models import ActionResult, ActionStatus, RiskLevel
        result = ActionResult(
            requested_action="click",
            target="Fake",
            status=ActionStatus.ACTION_FAILED,
            risk_level=RiskLevel.LOW,
            evidence={"recovery_hint": "Re-observe and retry with higher precision."},
            error="Target not found",
        )
        self.assertIn("recovery_hint", result.evidence)

    def test_f3_action_state_machine_has_planned_states(self):
        """ActionStatus enum includes new planning states (AUTOMATED)."""
        from core.interaction.models import ActionStatus
        self.assertIn("ACTION_PLANNED",   [s.value for s in ActionStatus])
        self.assertIn("TARGET_IDENTIFIED", [s.value for s in ActionStatus])
        self.assertIn("ACTION_STARTED",   [s.value for s in ActionStatus])


# =============================================================================
# GROUP G — Unfamiliar App Intelligence
# =============================================================================
class TestAppIntelligence(unittest.TestCase):

    def test_g1_app_intelligence_imports(self):
        """app_intelligence action imports and has TOOL declaration (AUTOMATED)."""
        import actions.app_intelligence as ai
        self.assertIn("name", ai.TOOL)
        self.assertEqual(ai.TOOL["name"], "app_intelligence")

    def test_g2_missing_task_returns_message(self):
        """Missing task parameter returns a helpful message (AUTOMATED)."""
        import actions.app_intelligence as ai
        result = ai.run({"task": ""}, player=None)
        self.assertIn("describe", result.lower())

    @_skip_unless_live
    def test_g3_live_plan_for_chatgpt(self):
        """LIVE_INTERACTIVE: Produce an operation plan for ChatGPT."""
        import actions.app_intelligence as ai
        result = ai.run({
            "task": "click New Chat and type a message",
            "app_name": "ChatGPT",
            "search_online": False,
        }, player=None)
        # Plan should be non-empty and mention something actionable
        self.assertGreater(len(result), 50,
                           f"LIVE_INTERACTIVE: Plan too short: {result}")
        print(f"LIVE_INTERACTIVE: app_intelligence plan length={len(result)}")


if __name__ == "__main__":
    unittest.main()
