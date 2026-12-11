"""Tests for Mark-XXXIX-OR upgrades: OpenRouter client, Autonomous Planner, Opacity, Remote API."""

from __future__ import annotations

import json
import tempfile
import time
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from core import autonomous_agent, openrouter_client
from dashboard.remote_control import register_remote_routes
from plugins import autonomous_planner, jarvis_extras as jarvis_extras_plugin


class TestMark39Upgrades(unittest.TestCase):
    def test_openrouter_rotation_and_vision(self):
        with tempfile.TemporaryDirectory() as tmp:
            key_file = Path(tmp) / "api_keys.json"
            key_file.write_text(json.dumps({"openrouter_api_key": "sk-or-test"}), encoding="utf-8")

            r429 = MagicMock(status_code=429)
            r200 = MagicMock(status_code=200)
            r200.json.return_value = {"choices": [{"message": {"content": "Hello from fallback!"}}]}

            with patch("core.openrouter_client.httpx.post", side_effect=[r429, r200]) as post_mock:
                res = openrouter_client.chat("Hi", api_key_path=key_file)
            self.assertTrue(res["ok"])
            self.assertEqual(res["text"], "Hello from fallback!")
            self.assertEqual(res["model"], openrouter_client.TEXT_MODELS[1])
            self.assertEqual(post_mock.call_count, 2)

            v200 = MagicMock(status_code=200)
            v200.json.return_value = {"choices": [{"message": {"content": "A laptop screen."}}]}
            with patch("core.openrouter_client.httpx.post", return_value=v200):
                vres = openrouter_client.analyze_image(b"fakejpeg", api_key_path=key_file)
            self.assertTrue(vres["ok"])
            self.assertEqual(vres["text"], "A laptop screen.")

    def test_autonomous_priority_queue_retry_and_skip(self):
        calls = {"count": 0}

        def runner(step, goal):
            calls["count"] += 1
            if step["step"] == 1 and calls["count"] == 1:
                raise RuntimeError("429 temporary rate limit")
            if step["step"] == 2:
                raise RuntimeError("non-critical failure")
            return f"ok:{step['step']}"

        q = autonomous_agent.PriorityTaskQueue(step_runner=runner)
        try:
            task = q.submit(
                "Test Goal",
                priority=autonomous_agent.TaskPriority.HIGH,
                steps=[
                    {"step": 1, "description": "step one", "optional": False},
                    {"step": 2, "description": "step two", "optional": True},
                ],
            )
            deadline = time.time() + 3.0
            while time.time() < deadline:
                snap = q.get_task(task.task_id)
                if snap and snap["status"] in ("completed", "failed", "cancelled"):
                    break
                time.sleep(0.05)

            snap = q.get_task(task.task_id)
            self.assertIsNotNone(snap)
            self.assertEqual(snap["status"], "completed")
            self.assertEqual(len(snap["results"]), 2)
            self.assertEqual(snap["results"][0]["status"], "ok")
            self.assertEqual(snap["results"][1]["status"], "skipped")
        finally:
            q.stop()

    def test_plugins_and_opacity_and_remote_autonomous(self):
        self.assertEqual(autonomous_planner.PLUGIN["name"], "autonomous_planner")
        player = MagicMock()
        msg = jarvis_extras_plugin.run({"action": "set_opacity", "opacity": 0.75}, player=player)
        self.assertIn("75%", msg)
        player.set_opacity.assert_called_once_with(0.75)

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

        unauth = client.get("/api/remote/autonomous")
        self.assertEqual(unauth.status_code, 401)

        with patch.object(autonomous_agent, "_GLOBAL_QUEUE", autonomous_agent.PriorityTaskQueue(step_runner=lambda s, g: "done")):
            post_res = client.post(
                "/api/remote/autonomous",
                headers={"Authorization": "Bearer test-token"},
                json={"goal": "Check system", "priority": "high"},
            )
            self.assertEqual(post_res.status_code, 200)
            tid = post_res.json()["task"]["task_id"]

            list_res = client.get("/api/remote/autonomous", headers={"Authorization": "Bearer test-token"})
            self.assertEqual(list_res.status_code, 200)
            self.assertTrue(any(t["task_id"] == tid for t in list_res.json()["tasks"]))

            cancel_res = client.post(
                "/api/remote/autonomous",
                headers={"Authorization": "Bearer test-token"},
                json={"action": "cancel", "task_id": tid},
            )
            self.assertEqual(cancel_res.status_code, 200)
            autonomous_agent._GLOBAL_QUEUE.stop()

    def test_browser_native_outcome_and_browse_task_and_real_executor(self):
        from actions import browser_control

        with patch("actions.browser_control.appidentity.running", return_value=["chrome.exe"]):
            res = browser_control._native_outcome("chrome", "https://flipkart.com")
        self.assertIn("status=done", res)
        self.assertIn("verified=true", res)

        fake_sess = MagicMock()
        fake_sess.run.return_value = "status=done tool=browser_control verified=True url=https://www.flipkart.com/search?q=shoes"
        with patch.object(browser_control._registry, "get", return_value=fake_sess):
            out = browser_control.browser_control(
                {"action": "browse_task", "url": "flipkart.com", "query": "running shoes"}
            )
        self.assertIn("status=done", out)
        self.assertIn("verified=True", out)

        q = autonomous_agent.PriorityTaskQueue()
        ask_seq = [
            {"text": "", "calls": [{"name": "jarvis_extras", "args": {"action": "check_connectivity"}}]},
            {"text": "Connectivity verified and step completed.", "calls": []},
        ]
        with patch("core.tasks.brain.ask", side_effect=ask_seq):
            step_out = q._default_step_runner({"step": 1, "description": "Check connectivity"}, "Verify connectivity")
        self.assertEqual(step_out, "Connectivity verified and step completed.")


if __name__ == "__main__":
    unittest.main()
