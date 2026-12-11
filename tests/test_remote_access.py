"""
tests/test_remote_access.py — Comprehensive Unit & Integration Tests for JARVIS Remote Access.

Tests:
1. Virtual interface and bad IP filtering.
2. Valid LAN IP determination.
3. Local IP address detection and routing.
4. DashboardServer initialization, status reporting, and dynamic IP updates.
5. QR-code URL and manual URL generation.
6. Auto-login session grace period (preventing camera prefetch race conditions).
7. Login HTML and App HTML client configuration.
8. RemoteKeyOverlay status, diagnostics, and dynamic network update handling.
"""
from __future__ import annotations

import os
import sys
import time
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from dashboard.server import (
    DashboardServer,
    _is_virtual_or_bad_ip,
    is_lan_ip,
    _local_ip,
    PORT,
    SECURE_PORT,
)


class TestRemoteAccessNetwork(unittest.TestCase):

    def test_virtual_and_bad_ip_filtering(self):
        # Local loopback & APIPA
        self.assertTrue(_is_virtual_or_bad_ip("Loopback", "127.0.0.1"))
        self.assertTrue(_is_virtual_or_bad_ip("Wi-Fi", "127.0.0.1"))
        self.assertTrue(_is_virtual_or_bad_ip("Ethernet", "169.254.78.249"))
        self.assertTrue(_is_virtual_or_bad_ip("Wi-Fi", ""))

        # VirtualBox host-only subnet
        self.assertTrue(_is_virtual_or_bad_ip("VirtualBox Adapter", "192.168.56.1"))
        self.assertTrue(_is_virtual_or_bad_ip("Ethernet 3", "192.168.56.1"))

        # Virtual adapter names
        self.assertTrue(_is_virtual_or_bad_ip("VirtualBox Host-Only Ethernet Adapter", "192.168.1.10"))
        self.assertTrue(_is_virtual_or_bad_ip("vEthernet (WSL)", "172.28.0.1"))
        self.assertTrue(_is_virtual_or_bad_ip("VMware Network Adapter VMnet1", "192.168.120.1"))
        self.assertTrue(_is_virtual_or_bad_ip("TAP-Windows Adapter V9", "10.8.0.1"))
        self.assertTrue(_is_virtual_or_bad_ip("Docker Desktop", "10.0.75.1"))

        # Real physical / Wi-Fi interfaces
        self.assertFalse(_is_virtual_or_bad_ip("Wi-Fi", "172.26.207.52"))
        self.assertFalse(_is_virtual_or_bad_ip("Realtek 8852BE Wireless LAN WiFi 6 PCI-E NIC", "172.26.207.52"))
        self.assertFalse(_is_virtual_or_bad_ip("Intel(R) Ethernet Connection (16) I219-V", "192.168.1.150"))
        self.assertFalse(_is_virtual_or_bad_ip("Ethernet", "10.0.0.42"))

    def test_is_lan_ip(self):
        self.assertTrue(is_lan_ip("172.26.207.52"))
        self.assertTrue(is_lan_ip("192.168.1.100"))
        self.assertTrue(is_lan_ip("10.0.0.15"))

        self.assertFalse(is_lan_ip("127.0.0.1"))
        self.assertFalse(is_lan_ip("169.254.12.34"))
        self.assertFalse(is_lan_ip("0.0.0.0"))
        self.assertFalse(is_lan_ip(""))
        self.assertFalse(is_lan_ip(None))

    def test_local_ip_detection(self):
        ip = _local_ip()
        self.assertIsInstance(ip, str)
        self.assertTrue(len(ip.split(".")) == 4)
        # Must never return VirtualBox host-only
        self.assertFalse(ip.startswith("192.168.56."))
        # Must never return APIPA
        self.assertFalse(ip.startswith("169.254."))


class TestDashboardServer(unittest.TestCase):

    def setUp(self):
        self.server = DashboardServer()

    def test_server_status_and_urls(self):
        st = self.server.get_status()
        self.assertIn("online", st)
        self.assertIn("ip", st)
        self.assertIn("port", st)
        self.assertIn("is_lan", st)
        self.assertIn("url", st)
        self.assertIn("manual_url", st)

        url = self.server.get_url()
        manual = self.server.get_manual_url()

        self.assertTrue(url.startswith("http://") or url.startswith("https://"))
        self.assertIn(str(PORT), manual)
        self.assertIn(self.server._ip, url)
        self.assertIn(self.server._ip, manual)

    def test_new_key_generation(self):
        key = self.server.new_key(expiry_secs=60)
        self.assertEqual(len(key), 8)
        self.assertIn(key, self.server._pending_keys)
        self.assertTrue(self.server._pending_keys[key] > time.time())

    def test_refresh_ip_updates_state(self):
        original_ip = self.server._ip
        refreshed = self.server.refresh_ip()
        self.assertEqual(refreshed, self.server._ip)

        # Simulate dynamic IP change
        self.server._ip = "10.254.254.254"
        self.server.refresh_ip()
        # Should have updated back to the active detected IP
        self.assertEqual(self.server._ip, original_ip)


class TestClientTemplates(unittest.TestCase):

    def test_login_html_allows_8_char_keys(self):
        login_html_path = ROOT / "dashboard" / "static" / "login.html"
        self.assertTrue(login_html_path.exists())
        content = login_html_path.read_text(encoding="utf-8")

        # Must not restrict input to 6 characters
        self.assertNotIn('maxlength="6"', content)
        self.assertTrue('maxlength="12"' in content or 'maxlength="8"' in content)
        # Must handle 8-char keys
        self.assertIn('8', content)

    def test_app_html_has_auto_reconnect(self):
        app_html_path = ROOT / "dashboard" / "static" / "app.html"
        self.assertTrue(app_html_path.exists())
        content = app_html_path.read_text(encoding="utf-8")

        # Must contain reconnection logic
        self.assertIn('_scheduleReconnect', content)
        self.assertIn('_connectWs', content)
        self.assertIn('window.addEventListener(\'online\'', content)


class TestAutoLoginGracePeriod(unittest.TestCase):

    def setUp(self):
        self.server = DashboardServer()

    def test_auto_login_endpoint_grace_period(self):
        if not self.server.app:
            self.skipTest("FastAPI not installed")

        from starlette.testclient import TestClient
        client = TestClient(self.server.app)

        key = self.server.new_key(expiry_secs=120)

        # 1. First GET (e.g. Android Camera scanner prefetch)
        r1 = client.get(f"/auto-login?key={key}")
        self.assertEqual(r1.status_code, 200)
        self.assertIn("sessionStorage.setItem('jarvis_token'", r1.text)
        self.assertIn(key, r1.text)

        # Extract issued token from HTML
        import re
        m1 = re.search(r"sessionStorage\.setItem\('jarvis_token','([^']+)'\)", r1.text)
        self.assertIsNotNone(m1)
        token1 = m1.group(1)

        # Key is removed from _pending_keys
        self.assertNotIn(key, self.server._pending_keys)
        # But preserved in _key_sessions for the grace window
        self.assertIn(key, self.server._key_sessions)

        # 2. Second GET within grace window (e.g. Browser actually navigating / retry)
        r2 = client.get(f"/auto-login?key={key}")
        self.assertEqual(r2.status_code, 200)
        self.assertIn("sessionStorage.setItem('jarvis_token'", r2.text)

        m2 = re.search(r"sessionStorage\.setItem\('jarvis_token','([^']+)'\)", r2.text)
        self.assertIsNotNone(m2)
        token2 = m2.group(1)

        # Tokens must match seamlessly
        self.assertEqual(token1, token2)

        # 3. Invalid or expired key
        r3 = client.get("/auto-login?key=EXPIRED9")
        self.assertEqual(r3.status_code, 200)
        self.assertIn("Link Expired or Invalid", r3.text)


class TestRemoteKeyOverlayWidget(unittest.TestCase):

    @classmethod
    def setUpClass(cls):
        from PyQt6.QtWidgets import QApplication
        cls.app = QApplication.instance() or QApplication(sys.argv)

    def test_overlay_creation_and_status(self):
        from gui.overlays import RemoteKeyOverlay

        ov = RemoteKeyOverlay(
            url="http://172.26.207.52:8000",
            key="ABCDEF12",
            auto_login_url="http://172.26.207.52:8000/auto-login?key=ABCDEF12",
            manual_url="172.26.207.52:8000",
            status_info={"online": True, "is_lan": True, "ip": "172.26.207.52"},
        )
        self.assertIn("ONLINE", ov._status_badge.text())
        self.assertIn("172.26.207.52", ov._status_badge.text())
        self.assertIsNotNone(ov._qr_label.pixmap())
        ov._do_close()

    def test_overlay_no_lan_handling(self):
        from gui.overlays import RemoteKeyOverlay

        ov = RemoteKeyOverlay(
            url="http://127.0.0.1:8000",
            key="ABCDEF12",
            status_info={"online": True, "is_lan": False, "ip": "127.0.0.1"},
        )
        self.assertIn("NO LOCAL WI-FI DETECTED", ov._status_badge.text())
        self.assertIn("NO WI-FI", ov._qr_label.text())
        ov._do_close()

    def test_overlay_dynamic_ip_change(self):
        from gui.overlays import RemoteKeyOverlay

        state = {
            "ip": "192.168.1.100",
            "online": True,
            "is_lan": True,
            "manual_url": "192.168.1.100:8000",
            "url": "http://192.168.1.100:8000",
        }
        ov = RemoteKeyOverlay(
            url=state["url"],
            key="ABCDEF12",
            auto_login_url=state["url"] + "/auto-login?key=ABCDEF12",
            manual_url=state["manual_url"],
            status_info=state,
            status_cb=lambda: state,
        )
        self.assertIn("192.168.1.100", ov._url_lbl.text())

        # Simulate IP change on the machine
        state["ip"] = "172.26.207.52"
        state["manual_url"] = "172.26.207.52:8000"
        state["url"] = "http://172.26.207.52:8000"

        # Trigger periodic ticks (tick_count % 2 == 0)
        ov._tick()
        ov._tick()

        self.assertIn("172.26.207.52", ov._url_lbl.text())
        self.assertIn("172.26.207.52", ov._status_badge.text())
        ov._do_close()


if __name__ == "__main__":
    unittest.main()
