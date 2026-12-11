"""
tests/test_laptop_security_and_updates.py — Tests for Laptop Security, Find-My-Laptop, and Mobile Updates.
"""
from __future__ import annotations

import sys
import unittest
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from dashboard.laptop_security import (
    _build_alarm_wav_bytes,
    get_live_location,
    get_security_posture,
    is_alarm_active,
    start_alarm,
    stop_alarm,
)
from dashboard.remote_control import register_remote_routes


def _make_test_app() -> FastAPI:
    app = FastAPI()

    def _auth(req: Request) -> bool:
        return req.headers.get("authorization") == "Bearer valid-test-token"

    def _valid_tok(tok: str) -> bool:
        return tok == "valid-test-token"

    register_remote_routes(
        app,
        auth_fn=_auth,
        valid_token_fn=_valid_tok,
        who_fn=lambda req: "test-phone",
        get_lan_ip_fn=lambda: "192.168.1.50",
        get_port_fn=lambda: 8001,
        use_ssl_fn=lambda: True,
    )
    return app


class TestLaptopSecurityAndUpdates(unittest.TestCase):

    def setUp(self):
        self.client = TestClient(_make_test_app())
        self.headers = {"Authorization": "Bearer valid-test-token"}

    def test_alarm_wav_and_lifecycle(self):
        wav_bytes = _build_alarm_wav_bytes()
        self.assertTrue(wav_bytes.startswith(b"RIFF"))
        self.assertGreater(len(wav_bytes), 10000)

        res = start_alarm(duration_sec=10)
        self.assertTrue(res["ok"])
        self.assertTrue(res["active"])
        self.assertTrue(is_alarm_active())

        stopped = stop_alarm()
        self.assertTrue(stopped["ok"])
        self.assertFalse(stopped["active"])
        self.assertFalse(is_alarm_active())

    def test_live_location_returns_coordinates_or_status(self):
        loc = get_live_location(auto_enable=True)
        self.assertIn("location_enabled", loc)
        self.assertIn("source", loc)
        self.assertIn("timestamp", loc)
        if loc["ok"]:
            self.assertIsNotNone(loc["lat"])
            self.assertIsNotNone(loc["lon"])
            self.assertTrue(str(loc["maps_url"]).startswith("https://maps.google.com/?q="))

    def test_security_posture(self):
        posture = get_security_posture(
            pin_enabled=False,
            audit_log_path=ROOT / "reports" / "remote_audit.log",
        )
        self.assertIn("location_enabled", posture)
        self.assertIn("alarm_active", posture)
        self.assertIn("defender_realtime", posture)
        self.assertIn("firewall_enabled", posture)

    def test_auth_required_on_all_new_endpoints(self):
        self.assertEqual(self.client.get("/api/remote/updates/status").status_code, 401)
        self.assertEqual(self.client.get("/api/remote/security/status").status_code, 401)
        self.assertEqual(self.client.post("/api/remote/security/location", json={}).status_code, 401)
        self.assertEqual(
            self.client.post("/api/remote/security/alarm", json={"action": "start", "confirm": True}).status_code,
            401,
        )
        self.assertEqual(self.client.get("/api/remote/app-apk").status_code, 401)

    def test_updates_status_endpoint(self):
        r = self.client.get("/api/remote/updates/status", headers=self.headers)
        self.assertEqual(r.status_code, 200)
        data = r.json()
        self.assertTrue(data["ok"])
        self.assertIn("mobile_app", data)
        self.assertIn("laptop_core", data)
        app_info = data["mobile_app"]
        if app_info.get("available"):
            self.assertIn("sha256", app_info)
            self.assertIn("version_code", app_info)
            self.assertIn("version_name", app_info)
            self.assertIsInstance(app_info.get("release_notes"), list)

    def test_security_alarm_requires_confirm(self):
        r = self.client.post(
            "/api/remote/security/alarm",
            headers=self.headers,
            json={"action": "start", "confirm": False},
        )
        self.assertEqual(r.status_code, 400)

        r_start = self.client.post(
            "/api/remote/security/alarm",
            headers=self.headers,
            json={"action": "start", "confirm": True, "duration_sec": 5},
        )
        self.assertEqual(r_start.status_code, 200)
        self.assertTrue(r_start.json()["active"])

        r_stop = self.client.post(
            "/api/remote/security/alarm",
            headers=self.headers,
            json={"action": "stop"},
        )
        self.assertEqual(r_stop.status_code, 200)
        self.assertFalse(r_stop.json()["active"])

    def test_alerts_channels_and_lost_mode_endpoints(self):
        # Auth required
        self.assertEqual(self.client.get("/api/remote/security/alerts").status_code, 401)
        self.assertEqual(self.client.get("/api/remote/security/alert-channels").status_code, 401)
        self.assertEqual(self.client.post("/api/remote/security/lost-mode", json={"active": True}).status_code, 401)

        # Alerts list
        r_alerts = self.client.get("/api/remote/security/alerts", headers=self.headers)
        self.assertEqual(r_alerts.status_code, 200)
        self.assertTrue(r_alerts.json()["ok"])
        self.assertIsInstance(r_alerts.json()["alerts"], list)

        # Alert channels config (masked)
        r_cfg = self.client.get("/api/remote/security/alert-channels", headers=self.headers)
        self.assertEqual(r_cfg.status_code, 200)
        self.assertIn("telegram_configured", r_cfg.json()["config"])
        self.assertIn("whatsapp_configured", r_cfg.json()["config"])

        # Lost mode toggle (without locking test machine)
        r_on = self.client.post(
            "/api/remote/security/lost-mode",
            headers=self.headers,
            json={"active": True, "lock_now": False, "message": "Test lost mode"},
        )
        self.assertEqual(r_on.status_code, 200)
        self.assertTrue(r_on.json()["lost_mode_active"])

        r_off = self.client.post(
            "/api/remote/security/lost-mode",
            headers=self.headers,
            json={"active": False},
        )
        self.assertEqual(r_off.status_code, 200)
        self.assertFalse(r_off.json()["lost_mode_active"])

        # Path traversal blocked on alert photo endpoint
        r_trav = self.client.get(
            "/api/remote/security/alerts/photo?name=../../config/api_keys.json",
            headers=self.headers,
        )
        self.assertEqual(r_trav.status_code, 404)

    def test_screenshot_requires_auth_and_returns_jpeg(self):
        self.assertEqual(self.client.get("/api/remote/screenshot").status_code, 401)
        r = self.client.get("/api/remote/screenshot", headers=self.headers)
        self.assertIn(r.status_code, (200, 503))
        if r.status_code == 200:
            self.assertEqual(r.headers["content-type"], "image/jpeg")
            self.assertTrue(r.content.startswith(b"\xff\xd8"))

    def test_wifi_guard_and_webcam_endpoints(self):
        self.assertEqual(self.client.get("/api/remote/security/wifi-guard").status_code, 401)
        self.assertEqual(self.client.get("/api/remote/security/webcam").status_code, 401)

        r_wg = self.client.get("/api/remote/security/wifi-guard", headers=self.headers)
        self.assertEqual(r_wg.status_code, 200)
        self.assertIn("wifi_guard_enabled", r_wg.json())
        self.assertIn("battery_guard_enabled", r_wg.json())

        r_cam = self.client.get("/api/remote/security/webcam", headers=self.headers)
        self.assertIn(r_cam.status_code, (200, 503))

    def test_smart_home_plugin_and_endpoints(self):
        self.assertEqual(self.client.get("/api/remote/smart-home").status_code, 401)
        r_list = self.client.get("/api/remote/smart-home", headers=self.headers)
        self.assertEqual(r_list.status_code, 200)
        data = r_list.json()
        self.assertTrue(data["ok"])
        self.assertIsInstance(data["devices"], list)
        self.assertIn("goodnight", data["scenes"])

        from plugins.smart_home import run as smart_run
        out = smart_run({"action": "list"})
        self.assertIn("Smart room devices:", out)


if __name__ == "__main__":
    unittest.main()
