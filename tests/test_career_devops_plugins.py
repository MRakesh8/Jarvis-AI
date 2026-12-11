"""Unit tests for github_manager, deploy_monitor, and career_coach plugins."""
from __future__ import annotations

import tempfile
import unittest
from pathlib import Path
from unittest.mock import MagicMock, patch


class TestCareerDevopsPlugins(unittest.TestCase):
    def test_github_manager_slug_parsing_and_status(self):
        import plugins.github_manager as gm

        self.assertEqual(gm.PLUGIN["name"], "github_manager")
        self.assertEqual(gm._parse_slug("https://github.com/octocat/Hello-World.git"), "octocat/Hello-World")
        self.assertEqual(gm._parse_slug("octocat/Hello-World"), "octocat/Hello-World")

        with tempfile.TemporaryDirectory() as td:
            res = gm.run({"action": "status", "repo_path": td})
            self.assertIn("not a git repository", res)

    def test_deploy_monitor_contract_and_unconfigured_status(self):
        import plugins.deploy_monitor as dm

        self.assertEqual(dm.PLUGIN["name"], "deploy_monitor")
        player = MagicMock()
        with patch.object(dm, "_cfg", return_value={}):
            res = dm.run({"action": "status"}, player=player)
            self.assertIn("Vercel and Render status", res)
            player.show_content.assert_called()

    def test_career_coach_application_tracking_and_post(self):
        import plugins.career_coach as cc

        self.assertEqual(cc.PLUGIN["name"], "career_coach")
        with tempfile.TemporaryDirectory() as td:
            apps_file = Path(td) / "job_applications.json"
            with patch.object(cc, "_apps_path", return_value=apps_file):
                player = MagicMock()
                r1 = cc.run({
                    "action": "track_application",
                    "company": "Acme AI",
                    "target_role": "AI Engineer",
                    "status": "applied",
                }, player=player)
                self.assertIn("Acme AI", r1)

                r2 = cc.run({"action": "list_applications"}, player=player)
                self.assertIn("1 tracked job application", r2)
                player.show_content.assert_called()

    def test_agy_autopilot_security_and_remote_build_gate(self):
        import plugins.agy_autopilot as agy
        from fastapi import FastAPI
        from fastapi.testclient import TestClient
        import dashboard.remote_control as rc

        self.assertEqual(agy.PLUGIN["name"], "agy_autopilot")
        self.assertFalse(agy.is_safe_workspace(Path("C:/Windows/System32")))
        self.assertFalse(agy.is_safe_workspace(Path.home()))
        self.assertTrue(agy.is_safe_workspace(Path.home() / "Desktop" / "JarvisProjects" / "demo"))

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
        # Unauthorized must be 401
        self.assertEqual(client.post("/api/remote/build", json={"instruction": "test"}).status_code, 401)
        # Missing confirm=true must be 400
        r = client.post(
            "/api/remote/build",
            headers={"Authorization": "Bearer valid-tok"},
            json={"instruction": "add dark mode", "confirm": False},
        )
        self.assertEqual(r.status_code, 400)

    def test_github_profile_and_my_repos_uses_saved_token(self):
        import plugins.github_manager as gm

        player = MagicMock()
        fake_user = MagicMock(status_code=200)
        fake_user.json.return_value = {
            "login": "rakes-dev",
            "name": "Rakes",
            "bio": "AI Builder",
            "public_repos": 12,
            "followers": 40,
            "following": 10,
            "html_url": "https://github.com/rakes-dev",
        }
        with patch.object(gm, "_cfg", return_value={"github_token": "ghp_test123"}), \
             patch("requests.get", return_value=fake_user) as mock_get:
            res = gm.run({"action": "profile"}, player=player)
        self.assertIn("@rakes-dev", res)
        self.assertIn("Bearer ghp_test123", mock_get.call_args.kwargs["headers"]["Authorization"])

    def test_agy_job_edit_and_list(self):
        import plugins.agy_autopilot as agy

        with agy._LOCK:
            agy._JOBS["agy-test1"] = {
                "job_id": "agy-test1",
                "action": "add_feature",
                "instruction": "Initial task",
                "workspace": str(Path.home() / "Desktop" / "JarvisProjects" / "demo"),
                "push_to_github": False,
                "status": "done",
            }
        updated = agy.update_job("agy-test1", instruction="Updated feature", push_to_github=True, rerun=False)
        self.assertEqual(updated["instruction"], "Updated feature")
        self.assertTrue(updated["push_to_github"])
        self.assertTrue(any(j["job_id"] == "agy-test1" for j in agy.list_jobs(10)))


if __name__ == "__main__":
    unittest.main()
