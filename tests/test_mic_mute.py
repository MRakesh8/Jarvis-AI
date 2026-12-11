"""
tests/test_mic_mute.py — Tests for Task 7A.1 True System Microphone Mute.

Separates mocked backend tests from real Windows pycaw microphone tests.
"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.audio.mic_mute import SystemMicController


class _FakeMicBackend:
    def __init__(self, initial_muted: bool = False, fail_get: bool = False, fail_set: bool = False, verify_ignores_set: bool = False):
        self.muted = initial_muted
        self.fail_get = fail_get
        self.fail_set = fail_set
        self.verify_ignores_set = verify_ignores_set
        self.set_calls = []

    def get_mute(self) -> bool:
        if self.fail_get:
            raise RuntimeError("Audio endpoint unavailable")
        return self.muted

    def set_mute(self, muted: bool) -> None:
        self.set_calls.append(muted)
        if self.fail_set:
            raise RuntimeError("SetMute failed")
        if not self.verify_ignores_set:
            self.muted = muted


class TestSystemMicControllerMocked(unittest.TestCase):
    def test_mute_and_restore_when_previously_unmuted(self):
        be = _FakeMicBackend(initial_muted=False)
        ctrl = SystemMicController(backend=be)

        res = ctrl.mute()
        self.assertTrue(res.jarvis_muted)
        self.assertTrue(res.system_muted)
        self.assertTrue(res.system_supported)
        self.assertEqual(res.label, "SYSTEM MIC MUTED")
        self.assertEqual(ctrl.ui_label(), "SYSTEM MIC MUTED")
        self.assertEqual(ctrl.strip_label(), "SYSTEM MIC MUTED")
        self.assertTrue(be.muted)

        res2 = ctrl.unmute()
        self.assertFalse(res2.jarvis_muted)
        self.assertFalse(res2.system_muted)
        self.assertTrue(res2.restored_previous)
        self.assertEqual(ctrl.ui_label(), "MIC ACTIVE")
        self.assertEqual(ctrl.strip_label(), "MIC · LIVE")
        self.assertFalse(be.muted)

    def test_preserves_prior_user_system_mute_on_unmute(self):
        be = _FakeMicBackend(initial_muted=True)
        ctrl = SystemMicController(backend=be)

        res = ctrl.mute()
        self.assertTrue(res.system_muted)
        self.assertTrue(res.previous_system_muted)

        # Unmuting JARVIS must NOT unmute the user's pre-muted system mic
        res2 = ctrl.unmute()
        self.assertFalse(res2.jarvis_muted)
        self.assertTrue(res2.system_muted)
        self.assertTrue(be.muted)
        self.assertEqual(be.set_calls, [True])  # never called set_mute(False)

    def test_api_unavailable_or_mute_failure_never_claims_system_muted(self):
        be_err = _FakeMicBackend(fail_get=True)
        ctrl = SystemMicController(backend=be_err)
        res = ctrl.mute()
        self.assertTrue(res.jarvis_muted)
        self.assertIsNone(res.system_muted)
        self.assertFalse(res.system_supported)
        self.assertEqual(ctrl.ui_label(), "MIC MUTED — JARVIS")
        self.assertEqual(ctrl.strip_label(), "SYSTEM MIC MUTE UNAVAILABLE")

        # Verify-ignores-set case: SetMute doesn't raise, but GetMute still returns False
        be_fake = _FakeMicBackend(initial_muted=False, verify_ignores_set=True)
        ctrl2 = SystemMicController(backend=be_fake)
        res2 = ctrl2.mute()
        self.assertTrue(res2.jarvis_muted)
        self.assertFalse(res2.system_muted)
        self.assertFalse(res2.system_supported)
        self.assertEqual(ctrl2.ui_label(), "MIC MUTED — JARVIS")


class TestSystemMicControllerLiveWindows(unittest.TestCase):
    def test_main_py_closes_mic_stream_on_mute(self):
        src = (ROOT / "main.py").read_text(encoding="utf-8")
        self.assertIn("if self.ui.muted:", src)
        self.assertIn("_mic_stream.stop()", src)
        self.assertIn("_mic_stream.close()", src)

    def test_real_windows_microphone_mute_and_safe_restore(self):
        ctrl = SystemMicController()
        # Probe current state first so we always restore it
        try:
            orig = ctrl._backend.get_mute()
        except Exception as exc:
            self.skipTest(f"Real Windows microphone endpoint unavailable: {exc}")

        try:
            res_mute = ctrl.mute()
            self.assertTrue(res_mute.jarvis_muted)
            self.assertTrue(res_mute.system_supported)
            self.assertTrue(res_mute.system_muted)
            self.assertTrue(ctrl._backend.get_mute())

            res_unmute = ctrl.unmute()
            self.assertFalse(res_unmute.jarvis_muted)
            self.assertEqual(ctrl._backend.get_mute(), orig)
        finally:
            try:
                ctrl._backend.set_mute(orig)
            except Exception:
                pass


if __name__ == "__main__":
    unittest.main()
