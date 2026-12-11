"""Tests for browser extract_reviews/new-tab tracking and Antigravity-grade agentic brain."""

from __future__ import annotations

import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch

from fastapi import FastAPI
from fastapi.testclient import TestClient

from actions import browser_control
from core import agentic_brain
from dashboard.remote_control import register_remote_routes
from plugins import antigravity_clone


class TestAntigravityCloneAndReviews(unittest.TestCase):
    def test_extract_reviews_action_and_new_tab_support(self):
        fake_sess = MagicMock()
        fake_sess.run.return_value = (
            "status=done action=browser_control verified=true "
            "url=https://www.flipkart.com/shoe-x/p/123 title='Shoe X' "
            "reviews='Ratings & Reviews 4.4★ Very comfortable running shoe.'"
        )
        with patch.object(browser_control._registry, "get", return_value=fake_sess):
            out = browser_control.browser_control(
                {"action": "extract_reviews", "description": "Campus Running Shoe"}
            )
        self.assertIn("status=done", out)
        self.assertIn("Ratings & Reviews", out)

    def test_agentic_builtin_tools_and_multi_turn_loop(self):
        root = Path(__file__).resolve().parent.parent
        read_res = agentic_brain._run_builtin("ag_read_file", {"path": "core/agentic_brain.py", "start_line": 1, "end_line": 10}, root)
        self.assertIn("Antigravity-Grade Agentic Engine", read_res)

        search_res = agentic_brain._run_builtin("ag_search_code", {"pattern": "extract_reviews", "directory": "actions"}, root)
        self.assertIn("browser_control.py", search_res)

        ask_turns = [
            {"text": "", "calls": [{"id": "c1", "name": "ag_read_file", "args": {"path": "core/agentic_brain.py", "start_line": 1, "end_line": 5}}]},
            {"text": "Verified agentic brain file and completed goal.", "calls": []},
        ]
        with patch("core.autonomous_agent.plan_goal_steps", return_value=[{"step": 1, "description": "Read file", "optional": False}]), \
             patch("core.tasks.brain.ask", side_effect=ask_turns):
            res = agentic_brain.run_agentic_task("Inspect core/agentic_brain.py", workspace=root)
        self.assertEqual(res["status"], "completed")
        self.assertIn("ag_read_file", res["tools_used"])
        self.assertIn("Verified", res["reply"])

    def test_antigravity_plugin_and_remote_endpoint(self):
        self.assertEqual(antigravity_clone.PLUGIN["name"], "antigravity_clone")
        with patch("core.agentic_brain.run_agentic_task", return_value={"status": "completed", "reply": "Done!"}):
            out = antigravity_clone.run({"action": "run_task", "goal": "Check shoe reviews"})
        self.assertEqual(out, "Done!")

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
        with patch("core.agentic_brain.run_agentic_task", return_value={"status": "completed", "reply": "4.5 stars!", "run_id": "abc123"}):
            r = client.post(
                "/api/remote/agentic",
                headers={"Authorization": "Bearer test-token"},
                json={"goal": "Check Flipkart shoe reviews", "background": False},
            )
        self.assertEqual(r.status_code, 200)
        self.assertTrue(r.json()["ok"])
        self.assertEqual(r.json()["reply"], "4.5 stars!")

    def test_dom_snapshot_click_id_inspect_screen_and_workspace_edit(self):
        import tempfile

        fake_sess = MagicMock()
        fake_sess.run.side_effect = [
            "status=done action=browser_control verified=true elements='[1] <a> Campus Shoe'",
            "status=done action=browser_control verified=true clicked_id=1",
            "status=done action=browser_control verified=true visual_summary='Flipkart product page'",
        ]
        with patch.object(browser_control._registry, "get", return_value=fake_sess):
            snap = browser_control.browser_control({"action": "dom_snapshot"})
            clk = browser_control.browser_control({"action": "click_id", "element_id": 1})
            vis = browser_control.browser_control({"action": "inspect_screen"})
        self.assertIn("[1] <a> Campus Shoe", snap)
        self.assertIn("clicked_id=1", clk)
        self.assertIn("visual_summary", vis)

        with tempfile.TemporaryDirectory() as tmp:
            ws = Path(tmp)
            w_out = agentic_brain._run_builtin("ag_write_file", {"path": "notes/demo.txt", "content": "hello world"}, ws)
            self.assertIn("Wrote", w_out)
            e_out = agentic_brain._run_builtin(
                "ag_edit_file", {"path": "notes/demo.txt", "target": "world", "replacement": "jarvis"}, ws
            )
            self.assertIn("Edited", e_out)
            l_out = agentic_brain._run_builtin("ag_list_dir", {"directory": "notes"}, ws)
            self.assertIn("demo.txt", l_out)
            self.assertEqual((ws / "notes" / "demo.txt").read_text(encoding="utf-8"), "hello jarvis")


if __name__ == "__main__":
    unittest.main()
