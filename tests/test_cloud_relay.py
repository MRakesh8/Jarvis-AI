"""
tests/test_cloud_relay.py — Integration tests for Render Cloud Relay & Laptop Watchdog.
"""
from __future__ import annotations

import os
import sys
import tempfile
import unittest
from pathlib import Path

from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

# Configure isolated test DB & secret before importing cloud_relay.app
_TMP_DB = Path(tempfile.gettempdir()) / "test_jarvis_relay.db"
if _TMP_DB.exists():
    _TMP_DB.unlink()
os.environ["RELAY_DB_PATH"] = str(_TMP_DB)
os.environ["RELAY_SECRET"] = "test-render-relay-secret-256"

import cloud_relay.app as relay_app  # noqa: E402
from scripts.laptop_watchdog import execute_relay_command, is_jarvis_running  # noqa: E402


class TestCloudRelayAndWatchdog(unittest.TestCase):

    def setUp(self):
        relay_app._init_db()
        self.headers = {"Authorization": "Bearer test-render-relay-secret-256"}
        self.client = TestClient(relay_app.app)

    def test_health_and_auth_enforced(self):
        r = self.client.get("/health")
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.json()["ok"])

        self.assertEqual(self.client.get("/api/relay/status").status_code, 401)
        self.assertEqual(
            self.client.post("/api/relay/commands", json={"kind": "PING"}).status_code,
            401,
        )

    def test_offline_queue_drain_on_laptop_online_signal(self):
        # 1. Mobile queues START_JARVIS & PING while laptop is offline
        r1 = self.client.post(
            "/api/relay/commands",
            headers=self.headers,
            json={"kind": "PING", "payload": {}},
        )
        self.assertEqual(r1.status_code, 200)
        cmd_id = r1.json()["id"]
        self.assertEqual(r1.json()["status"], "queued")

        # 2. Laptop connects to internet & sends heartbeat -> became_online=True + drains queue
        r_hb = self.client.post(
            "/api/relay/laptop/heartbeat",
            headers=self.headers,
            json={"jarvis_running": False, "hostname": "TEST-LAPTOP", "wifi_ssid": "HomeWiFi"},
        )
        self.assertEqual(r_hb.status_code, 200)
        hb_data = r_hb.json()
        self.assertTrue(hb_data["became_online"])
        cmds = hb_data["commands"]
        self.assertEqual(len(cmds), 1)
        self.assertEqual(cmds[0]["id"], cmd_id)

        # 3. Watchdog executes the command locally and posts result back
        ok, res = execute_relay_command(cmds[0])
        self.assertTrue(ok)
        self.assertTrue(res["pong"])

        r_res = self.client.post(
            "/api/relay/laptop/result",
            headers=self.headers,
            json={"id": cmd_id, "ok": ok, "result": res},
        )
        self.assertEqual(r_res.status_code, 200)

        # 4. Mobile checks /api/relay/status -> laptop online + command completed
        st = self.client.get("/api/relay/status", headers=self.headers).json()
        self.assertTrue(st["laptop"]["online"])
        self.assertEqual(st["laptop"]["hostname"], "TEST-LAPTOP")
        matched = [c for c in st["commands"] if c["id"] == cmd_id]
        self.assertEqual(matched[0]["status"], "completed")

    def test_watchdog_is_jarvis_running_returns_bool(self):
        self.assertIsInstance(is_jarvis_running(), bool)

    def test_persistent_zero_qr_auto_pairing_across_restart(self):
        from dashboard.server import DashboardServer
        s1 = DashboardServer()
        c1 = TestClient(s1.app)
        key = s1.new_key()
        r_login = c1.post("/login", json={"pin": key})
        self.assertEqual(r_login.status_code, 200)
        dev_tok = r_login.json().get("device_token")
        self.assertTrue(dev_tok)

        # Simulate full laptop/server restart with a brand new DashboardServer instance
        s2 = DashboardServer()
        c2 = TestClient(s2.app)
        r_auto = c2.post("/api/device-login", json={"device_token": dev_tok})
        self.assertEqual(r_auto.status_code, 200)
        self.assertTrue(r_auto.json()["ok"])
        new_tok = r_auto.json()["token"]

        # Verify the newly issued token works on protected remote endpoints
        r_tel = c2.get("/api/remote/telemetry", headers={"Authorization": f"Bearer {new_tok}"})
        self.assertEqual(r_tel.status_code, 200)

        # Clean up trusted devices test entry
        s2._clear_trusted_devices()


if __name__ == "__main__":
    unittest.main()
