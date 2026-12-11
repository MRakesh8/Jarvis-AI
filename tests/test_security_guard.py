"""Tests for plugins/security_guard.py."""
from __future__ import annotations

import unittest
from unittest.mock import MagicMock, patch


class TestSecurityGuard(unittest.TestCase):
    def test_plugin_contract_and_fix_requires_confirm(self):
        import plugins.security_guard as sg

        self.assertEqual(sg.PLUGIN["name"], "security_guard")
        res = sg.run({"action": "fix", "confirm": False})
        self.assertIn("requires confirm=true", res)

    def test_network_and_startup_audits(self):
        import plugins.security_guard as sg

        player = MagicMock()
        with patch("core.gemini.text", return_value="No obvious suspicious connections."):
            res_net = sg.run({"action": "network_audit"}, player=player)
        self.assertIn("Network audit complete", res_net)
        player.show_content.assert_called()

        res_start = sg.run({"action": "startup_audit"}, player=player)
        self.assertIn("Startup audit found", res_start)

    def test_status_check(self):
        import plugins.security_guard as sg

        player = MagicMock()
        res = sg.run({"action": "status"}, player=player)
        self.assertIn("Real-time protection", res)


if __name__ == "__main__":
    unittest.main()
