"""Tests for WhatsApp Microsoft-Store guard and live_screen_operator."""

from __future__ import annotations

import unittest
from unittest.mock import MagicMock, patch

from actions import live_screen_operator, send_message


class TestLiveScreenAndWhatsAppGuard(unittest.TestCase):
    def test_send_message_aborts_if_microsoft_store_opens(self):
        with patch("actions.send_message._find_and_focus_window", return_value=None), \
             patch("actions.send_message._open_app", return_value=True), \
             patch("actions.send_message._get_foreground_title", return_value="Microsoft Store"), \
             patch("actions.send_message._search_in_app") as search_mock, \
             patch("actions.send_message._paste_text") as paste_mock:
            res = send_message._desktop_send("WhatsApp", "Rakesh", "Hi")

        self.assertIn("status=failed", res)
        self.assertIn("Microsoft Store", res)
        search_mock.assert_not_called()
        paste_mock.assert_not_called()

    def test_live_screen_operator_observe_click_and_store_guard(self):
        fake_obs = {
            "ok": True,
            "foreground": "WhatsApp - Google Chrome",
            "windows": ["WhatsApp - Google Chrome"],
            "elements": [{"id": 1, "role": "listitem", "name": "Rakesh", "x": 220, "y": 310, "focused": False}],
        }
        with patch("actions.live_screen_operator.observe_screen", return_value=fake_obs), \
             patch("actions.live_screen_operator._foreground_title", return_value="WhatsApp - Google Chrome"), \
             patch("actions.live_screen_operator.pyautogui") as pg_mock:
            clk = live_screen_operator.live_screen_operator({"action": "click", "target": "Rakesh"})
        self.assertIn("status=done", clk)
        pg_mock.moveTo.assert_called_once_with(220, 310, duration=0.2)
        pg_mock.click.assert_called_once_with(220, 310)

        with patch("actions.live_screen_operator._foreground_title", return_value="Microsoft Store"):
            refused = live_screen_operator.type_in_element("", "Rakesh")
        self.assertIn("status=failed", refused)
        self.assertIn("Microsoft Store", refused)

    def test_live_screen_perform_task_loop(self):
        ask_turns = [
            {"text": "", "calls": [{"id": "c1", "name": "focus_window", "args": {"target": "WhatsApp"}}]},
            {"text": "Focused WhatsApp in Chrome and verified on live screen.", "calls": []},
        ]
        with patch("actions.live_screen_operator.observe_screen", return_value={"ok": True, "foreground": "Desktop", "windows": ["WhatsApp - Google Chrome"], "elements": []}), \
             patch("actions.live_screen_operator.focus_window", return_value={"ok": True, "window": "WhatsApp - Google Chrome"}), \
             patch("core.tasks.brain.ask", side_effect=ask_turns):
            out = live_screen_operator.live_screen_operator({"action": "perform_task", "goal": "Focus WhatsApp"})
        self.assertIn("Focused WhatsApp", out)


if __name__ == "__main__":
    unittest.main()
