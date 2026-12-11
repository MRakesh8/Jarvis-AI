"""Tests for core/jarvis_extras.py, plugins/jarvis_extras.py, and remote mode/webhook routes."""

from __future__ import annotations

import json
import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from core import jarvis_extras
from dashboard.remote_control import register_remote_routes
from plugins import jarvis_extras as jarvis_extras_plugin


class TestJarvisExtras(unittest.TestCase):
    def test_vault_create_append_and_search(self):
        with tempfile.TemporaryDirectory() as tmp:
            vault = Path(tmp)
            created = jarvis_extras.create_vault_note(
                title="Meeting Notes",
                content="Discussed JARVIS v2 architecture.",
                tags=["work", "ai"],
                vault_path=vault,
            )
            self.assertTrue(created["ok"])
            note_path = Path(created["path"])
            self.assertTrue(note_path.exists())
            text = note_path.read_text(encoding="utf-8")
            self.assertIn("# Meeting Notes", text)
            self.assertIn("#work #ai", text)

            appended = jarvis_extras.append_vault_note(
                title="Meeting Notes",
                content="Follow-up action item: ship tests.",
                vault_path=vault,
            )
            self.assertTrue(appended["appended"])
            self.assertIn("ship tests", note_path.read_text(encoding="utf-8"))

            hits = jarvis_extras.search_vault_notes("architecture", vault_path=vault)
            self.assertEqual(len(hits), 1)
            self.assertEqual(hits[0]["name"], "Meeting_Notes")

    def test_webhook_register_list_and_trigger(self):
        with tempfile.TemporaryDirectory() as tmp:
            wh_path = Path(tmp) / "webhooks.json"
            reg = jarvis_extras.register_webhook(
                name="n8n Daily",
                url="https://example.com/webhook/daily",
                description="Daily summary flow",
                webhooks_path=wh_path,
            )
            self.assertTrue(reg["ok"])
            self.assertEqual(reg["key"], "n8n_daily")

            listed = jarvis_extras.list_webhooks(webhooks_path=wh_path)
            self.assertIn("n8n_daily", listed["endpoints"])

            mock_resp = MagicMock()
            mock_resp.status_code = 200
            mock_resp.text = '{"status":"ok"}'
            with patch("core.jarvis_extras.httpx.post", return_value=mock_resp) as post_mock:
                res = jarvis_extras.trigger_webhook(
                    "n8n Daily",
                    payload={"event": "ping"},
                    webhooks_path=wh_path,
                )
            self.assertTrue(res["ok"])
            self.assertEqual(res["status_code"], 200)
            post_mock.assert_called_once()

    def test_assistant_mode_and_plugin_contract(self):
        with tempfile.TemporaryDirectory() as tmp:
            mode_path = Path(tmp) / "assistant_mode.json"
            with patch("core.jarvis_extras._apply_system_volume", return_value={"applied": True, "volume": 15, "muted": False}):
                res = jarvis_extras.set_assistant_mode("focus", apply_volume=True, mode_path=mode_path)
            self.assertTrue(res["ok"])
            self.assertEqual(res["mode"], "focus")
            self.assertEqual(res["volume"], 15)

            got = jarvis_extras.get_assistant_mode(mode_path=mode_path)
            self.assertEqual(got["mode"], "focus")

        self.assertEqual(jarvis_extras_plugin.PLUGIN["name"], "jarvis_extras")
        msg = jarvis_extras_plugin.run({"action": "unknown_action"}, player=None)
        self.assertIsInstance(msg, str)
        self.assertIn("Unknown jarvis_extras action", msg)

    def test_remote_mode_and_inbound_webhook_routes(self):
        app = FastAPI()
        register_remote_routes(
            app,
            auth_fn=lambda req: req.headers.get("Authorization") == "Bearer test-token",
            valid_token_fn=lambda tok: tok == "test-token",
            who_fn=lambda req: "tester",
            get_lan_ip_fn=lambda: "127.0.0.1",
            get_port_fn=lambda: 8000,
            use_ssl_fn=lambda: False,
            broadcast_fn=lambda *a, **kw: None,
        )
        client = TestClient(app)

        unauth = client.get("/api/remote/mode")
        self.assertEqual(unauth.status_code, 401)

        with tempfile.TemporaryDirectory() as tmp:
            mode_path = Path(tmp) / "assistant_mode.json"
            wh_path = Path(tmp) / "webhooks.json"
            wh_path.write_text(json.dumps({"inbound_secret": "hook-secret-123", "endpoints": {}}), encoding="utf-8")

            with patch.object(jarvis_extras, "ASSISTANT_MODE_PATH", mode_path), \
                 patch.object(jarvis_extras, "WEBHOOKS_PATH", wh_path), \
                 patch("core.jarvis_extras._apply_system_volume", return_value={"applied": True, "volume": 25, "muted": False}):
                post_mode = client.post(
                    "/api/remote/mode",
                    headers={"Authorization": "Bearer test-token"},
                    json={"mode": "study", "apply_volume": True},
                )
                self.assertEqual(post_mode.status_code, 200)
                self.assertEqual(post_mode.json()["mode"], "study")

                get_mode = client.get("/api/remote/mode", headers={"Authorization": "Bearer test-token"})
                self.assertEqual(get_mode.status_code, 200)
                self.assertEqual(get_mode.json()["mode"], "study")

                bad_hook = client.post("/api/webhooks/trigger", json={"command": "hello"})
                self.assertEqual(bad_hook.status_code, 401)

                with patch("core.tasks.brain.ask", return_value={"text": "Done", "calls": []}):
                    good_hook = client.post(
                        "/api/webhooks/trigger",
                        headers={"X-Webhook-Secret": "hook-secret-123"},
                        json={"command": "check status"},
                    )
                self.assertEqual(good_hook.status_code, 200)
                self.assertEqual(good_hook.json()["reply"], "Done")


if __name__ == "__main__":
    unittest.main()
