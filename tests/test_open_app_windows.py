"""
tests/test_open_app_windows.py — Tests for Windows application discovery,
intent routing, safe launching, ambiguity handling, and post-launch verification.
"""
from __future__ import annotations

from pathlib import Path
import sys
import types
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from actions import open_app as open_app_mod
from core import action_loader, appidentity, win_apps
from core.intent_router import (
    INTENT_FIND_INFO,
    INTENT_INTERACT_RUNNING_APP,
    INTENT_LAUNCH_APP,
    INTENT_OPEN_WEBSITE,
    INTENT_SEARCH_WEB,
    classify_user_intent,
)
from core.interaction.bridge import CapabilityBroker


class TestIntentRouting(unittest.TestCase):
    def test_open_antigravity_is_launch_app_not_web_search(self):
        for phrase in (
            "Open Antigravity",
            "Open Antigravity app.",
            "Jarvis, open Antigravity.",
            "Launch VS Code",
            "Start Notepad",
            "Open Settings",
        ):
            res = classify_user_intent(phrase)
            self.assertEqual(res.intent, INTENT_LAUNCH_APP, msg=phrase)
            self.assertEqual(res.preferred_tool, "open_app", msg=phrase)
            self.assertNotEqual(res.intent, INTENT_SEARCH_WEB, msg=phrase)

    def test_distinguishes_all_five_intents(self):
        self.assertEqual(classify_user_intent("search the web for Antigravity").intent, INTENT_SEARCH_WEB)
        self.assertEqual(classify_user_intent("what is Antigravity").intent, INTENT_FIND_INFO)
        self.assertEqual(classify_user_intent("open youtube.com").intent, INTENT_OPEN_WEBSITE)
        self.assertEqual(classify_user_intent("open Antigravity app").intent, INTENT_LAUNCH_APP)
        self.assertEqual(classify_user_intent("switch to Antigravity").intent, INTENT_INTERACT_RUNNING_APP)


class TestWindowsDiscoveryAndResolution(unittest.TestCase):
    def test_discovery_finds_valid_shortcut_and_normalizes_query(self):
        fake_shortcut = win_apps.InstalledApp(
            name="Antigravity",
            target=r"C:\Users\test\AppData\Roaming\Microsoft\Windows\Start Menu\Programs\Antigravity.lnk",
            launch_kind="shortcut",
            source="start_menu_user",
            exe_path=r"C:\Users\test\AppData\Local\Programs\antigravity\Antigravity.exe",
            score=100,
        )
        with patch.object(win_apps, "_scan_shortcuts", return_value=[fake_shortcut]), \
             patch.object(win_apps, "_scan_registry_app_paths", return_value=[]), \
             patch.object(win_apps, "_scan_registry_uninstall", return_value=[]), \
             patch.object(win_apps, "_scan_local_programs", return_value=[]), \
             patch.object(win_apps.shutil, "which", return_value=None):
            status, matches = win_apps.resolve_windows_app("Open Antigravity app.")
        self.assertEqual(status, win_apps.APPLICATION_FOUND)
        self.assertEqual(len(matches), 1)
        self.assertEqual(matches[0].name, "Antigravity")

    def test_discovery_handles_no_match(self):
        status, matches = win_apps.resolve_windows_app(
            "DefinitelyMissingApp999",
            discover_fn=lambda _q: [],
        )
        self.assertEqual(status, win_apps.APPLICATION_NOT_FOUND)
        self.assertEqual(matches, [])

    def test_discovery_handles_multiple_tied_matches(self):
        c1 = win_apps.InstalledApp(
            name="Antigravity Alpha",
            target=r"C:\Apps\Alpha\alpha.exe",
            launch_kind="exe",
            source="start_menu_user",
            exe_path=r"C:\Apps\Alpha\alpha.exe",
            score=60,
        )
        c2 = win_apps.InstalledApp(
            name="Antigravity Beta",
            target=r"C:\Apps\Beta\beta.exe",
            launch_kind="exe",
            source="start_menu_user",
            exe_path=r"C:\Apps\Beta\beta.exe",
            score=60,
        )
        status, matches = win_apps.resolve_windows_app(
            "Antigravity",
            discover_fn=lambda _q: [c1, c2],
        )
        self.assertEqual(status, win_apps.APPLICATION_AMBIGUOUS)
        self.assertEqual(len(matches), 2)


class TestLaunchAndVerification(unittest.TestCase):
    def test_already_running_app_detected_and_focused(self):
        match = appidentity.Match(
            pid=4321,
            name="Antigravity.exe",
            score=105,
            is_self=False,
            titles=["Antigravity"],
        )
        with patch.object(appidentity, "running", return_value=[match]), \
             patch.object(appidentity, "focus", return_value=True):
            res = open_app_mod.launch_windows_application("Antigravity")
        self.assertEqual(res.status, win_apps.APPLICATION_ALREADY_RUNNING)
        self.assertTrue(res.verified)
        self.assertEqual(res.pid, 4321)

    def test_launch_error_handled_without_false_success(self):
        app = win_apps.InstalledApp(
            name="Antigravity",
            target=r"C:\missing\Antigravity.exe",
            launch_kind="exe",
            source="start_menu_user",
            exe_path=r"C:\missing\Antigravity.exe",
            score=100,
        )
        with patch.object(appidentity, "running", return_value=[]):
            res = open_app_mod.launch_windows_application(
                "Antigravity",
                discover_fn=lambda _q: [app],
                launch_fn=lambda _a: (False, None, "FileNotFoundError: missing"),
            )
        self.assertEqual(res.status, win_apps.APPLICATION_LAUNCH_FAILED)
        self.assertFalse(res.verified)

    def test_launch_verification_succeeds_only_when_window_observed(self):
        app = win_apps.InstalledApp(
            name="Antigravity",
            target=r"C:\Apps\Antigravity\Antigravity.exe",
            launch_kind="exe",
            source="start_menu_user",
            exe_path=r"C:\Apps\Antigravity\Antigravity.exe",
            score=100,
        )
        with patch.object(appidentity, "running", return_value=[]):
            res = open_app_mod.launch_windows_application(
                "Antigravity",
                discover_fn=lambda _q: [app],
                launch_fn=lambda _a: (True, 9999, ""),
                verify_fn=lambda _a, _b, launched_pid=None, timeout=6.0: (
                    win_apps.APPLICATION_VERIFIED_OPEN,
                    9999,
                    ["Antigravity"],
                    "Antigravity",
                ),
            )
        self.assertEqual(res.status, win_apps.APPLICATION_VERIFIED_OPEN)
        self.assertTrue(res.verified)

    def test_false_success_prevented_when_no_window_appears(self):
        app = win_apps.InstalledApp(
            name="Antigravity",
            target=r"C:\Apps\Antigravity\Antigravity.exe",
            launch_kind="exe",
            source="start_menu_user",
            exe_path=r"C:\Apps\Antigravity\Antigravity.exe",
            score=100,
        )
        with patch.object(appidentity, "running", return_value=[]), \
             patch.object(open_app_mod, "_SYSTEM", "Windows"):
            with patch.object(
                open_app_mod,
                "launch_windows_application",
                return_value=win_apps.AppLaunchResult(
                    status=win_apps.APPLICATION_LAUNCHED,
                    requested_name="Antigravity",
                    matched_app=app,
                    pid=9999,
                    verified=False,
                    reason="No visible window appeared.",
                ),
            ):
                out = open_app_mod.open_app({"app_name": "Antigravity"})
        self.assertIn("status=unverified", out)
        self.assertIn("APPLICATION_LAUNCHED", out)
        self.assertNotIn("status=done", out)

    def test_safety_no_shell_execution_on_malicious_input(self):
        with patch.object(appidentity, "running", return_value=[]), \
             patch.object(win_apps, "discover_windows_apps", return_value=[]), \
             patch.object(win_apps.subprocess, "Popen") as mock_popen:
            res = open_app_mod.launch_windows_application("notepad.exe & whoami")
        self.assertEqual(res.status, win_apps.APPLICATION_NOT_FOUND)
        mock_popen.assert_not_called()

    def test_action_discovery_and_capability_broker_include_open_app(self):
        reg = action_loader.discover_actions(ROOT / "actions")
        self.assertTrue(reg.has("open_app"))
        caps = CapabilityBroker().list_capabilities()
        names = {c["name"] for c in caps}
        self.assertIn("open_app", names)


if __name__ == "__main__":
    unittest.main()
