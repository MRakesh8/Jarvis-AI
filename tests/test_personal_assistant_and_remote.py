"""Tests for tutor plugin, work_manager plugin, and remote_control security/endpoints."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch


class TestPersonalAssistantAndRemote(unittest.TestCase):
    def test_tutor_plugin_contract_and_progress(self):
        import plugins.tutor as tutor

        self.assertEqual(tutor.PLUGIN["name"], "tutor")
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "learning_progress.json"
            with patch.object(tutor, "_data_path", return_value=p):
                player = MagicMock()
                res = tutor.run({"action": "progress"}, player=player)
                self.assertIn("not started", res.lower())

                tutor._record_topic("Python Asyncio", "intermediate", "teach", "Event loop basics")
                res2 = tutor.run({"action": "progress"}, player=player)
                self.assertIn("1 learning topic", res2)
                player.show_content.assert_called()

    def test_work_manager_crud_and_board(self):
        import plugins.work_manager as wm

        self.assertEqual(wm.PLUGIN["name"], "work_manager")
        with tempfile.TemporaryDirectory() as td:
            p = Path(td) / "work_manager.json"
            with patch.object(wm, "_store_path", return_value=p):
                player = MagicMock()
                add_res = wm.run({"action": "add_task", "title": "Study PyTorch", "priority": "high"}, player=player)
                self.assertIn("Study PyTorch", add_res)
                self.assertIn("high-priority", add_res)

                goal_res = wm.run({"action": "add_goal", "title": "Build AI Assistant"}, player=player)
                self.assertIn("Build AI Assistant", goal_res)

                list_res = wm.run({"action": "list"}, player=player)
                self.assertIn("1 pending task", list_res)
                self.assertIn("1 active goal", list_res)

                done_res = wm.run({"action": "complete_task", "title": "PyTorch"}, player=player)
                self.assertIn("completed", done_res.lower())

    def test_remote_control_path_sandboxing_and_pin(self):
        import dashboard.remote_control as rc

        with tempfile.TemporaryDirectory() as td:
            pin_file = Path(td) / "remote_pin.json"
            with patch.object(rc, "PIN_FILE", pin_file):
                self.assertTrue(rc._verify_pin(""))
                rc._set_pin("2580")
                self.assertTrue(rc._verify_pin("2580"))
                self.assertFalse(rc._verify_pin("0000"))

        self.assertFalse(rc._is_safe_path(rc.BASE_DIR / "config" / "api_keys.json"))
        self.assertFalse(rc._is_safe_path(rc.BASE_DIR / "config" / "certs" / "jarvis.key"))
        self.assertFalse(rc._is_safe_path(Path.home() / ".ssh" / "id_rsa"))
        self.assertTrue(rc._is_safe_path(rc.BASE_DIR / "readme.md"))

    def test_remote_control_routes_auth_and_telemetry(self):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        import dashboard.remote_control as rc

        app = FastAPI()
        rc.register_remote_routes(
            app,
            auth_fn=lambda req: req.headers.get("authorization") == "Bearer valid-tok",
            valid_token_fn=lambda tok: tok == "valid-tok",
            who_fn=lambda _req: "127.0.0.1",
            get_lan_ip_fn=lambda: "192.168.1.10",
            get_port_fn=lambda: 8001,
            use_ssl_fn=lambda: True,
        )

        client = TestClient(app)
        self.assertEqual(client.get("/api/remote/telemetry").status_code, 401)

        r = client.get("/api/remote/telemetry", headers={"Authorization": "Bearer valid-tok"})
        self.assertEqual(r.status_code, 200)
        body = r.json()
        self.assertIn("cpu_percent", body)
        self.assertIn("ram_percent", body)

        r2 = client.post(
            "/api/remote/system",
            headers={"Authorization": "Bearer valid-tok"},
            json={"action": "shutdown"},
        )
        assert_code = r2.status_code
        self.assertEqual(assert_code, 400)

    def test_bluetooth_server_auth_and_command_dispatch(self):
        import socket
        from dashboard.bluetooth_server import BluetoothControlServer

        received_cmds = []
        srv = BluetoothControlServer(
            valid_token_fn=lambda tok: tok == "tok-123",
            on_command_fn=lambda cmd: received_cmds.append(cmd),
            on_input_fn=lambda payload: {"ok": True, "echo": payload},
        )
        c1, c2 = socket.socketpair()
        try:
            import threading
            t = threading.Thread(target=srv._handle_client, args=(c1, "test"), daemon=True)
            t.start()
            c2.sendall(b'{"auth":"tok-123"}\n')
            resp1 = c2.recv(1024).decode()
            self.assertIn('"ok":true', resp1)
            c2.sendall(b'{"type":"command","text":"open chrome"}\n')
            resp2 = c2.recv(1024).decode()
            self.assertIn('"queued":true', resp2)
            self.assertEqual(received_cmds, ["open chrome"])
        finally:
            srv.stop()
            c2.close()

    def test_remote_chat_executes_tool_and_returns_reply(self):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        import dashboard.remote_control as rc

        app = FastAPI()
        rc.register_remote_routes(
            app,
            auth_fn=lambda req: req.headers.get("authorization") == "Bearer valid-tok",
            valid_token_fn=lambda tok: tok == "valid-tok",
            who_fn=lambda _req: "127.0.0.1",
            get_lan_ip_fn=lambda: "192.168.1.10",
            get_port_fn=lambda: 8001,
            use_ssl_fn=lambda: True,
        )
        client = TestClient(app)
        with patch("core.tasks.brain.ask", return_value={"text": "Opened Chrome on your laptop.", "calls": []}):
            r = client.post(
                "/api/remote/chat",
                headers={"Authorization": "Bearer valid-tok"},
                json={"text": "open chrome"},
            )
        self.assertEqual(r.status_code, 200)
        self.assertEqual(r.json()["reply"], "Opened Chrome on your laptop.")

    def test_remote_ota_app_version_and_apk_auth(self):
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        import dashboard.remote_control as rc

        app = FastAPI()
        rc.register_remote_routes(
            app,
            auth_fn=lambda req: req.headers.get("authorization") == "Bearer valid-tok",
            valid_token_fn=lambda tok: tok == "valid-tok",
            who_fn=lambda _req: "127.0.0.1",
            get_lan_ip_fn=lambda: "192.168.1.10",
            get_port_fn=lambda: 8001,
            use_ssl_fn=lambda: True,
        )
        client = TestClient(app)
        self.assertEqual(client.get("/api/remote/app-version").status_code, 401)
        self.assertEqual(client.get("/api/remote/app-apk").status_code, 401)

        r = client.get("/api/remote/app-version", headers={"Authorization": "Bearer valid-tok"})
        self.assertEqual(r.status_code, 200)
        self.assertIn("available", r.json())


if __name__ == "__main__":
    unittest.main()
