"""
tests/test_friday_intelligence.py — Tests for Friday Mark 2 Cognitive Features.
"""
from __future__ import annotations

import sys
import tempfile
import time
import unittest
from datetime import datetime
from pathlib import Path

from fastapi import FastAPI, Request
from fastapi.testclient import TestClient

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.friday_intelligence import (
    apply_memory_decay,
    extract_and_save_events,
    get_brain_context_block,
    get_relevant_lessons,
    is_user_correction,
    on_tool_failure,
    record_lesson,
    upsert_semantic_fact,
)
from dashboard.remote_control import register_remote_routes
from plugins.friday_brain import run as friday_brain_run


class TestFridayIntelligence(unittest.TestCase):

    def setUp(self):
        self.tmp_dir = tempfile.TemporaryDirectory()
        self.db_path = Path(self.tmp_dir.name) / "test_brain.db"

    def tearDown(self):
        self.tmp_dir.cleanup()

    def test_correction_gate_and_reflection_lessons(self):
        self.assertTrue(is_user_correction("That's wrong, I meant open Chrome"))
        self.assertTrue(is_user_correction("அது இல்ல, தவறு"))
        self.assertFalse(is_user_correction("What is the weather today?"))

        record_lesson("open_app", "Verify process name before launching", db_path=self.db_path)
        on_tool_failure("smart_home", "Device IP unreachable", db_path=self.db_path)

        lessons = get_relevant_lessons(limit=5, db_path=self.db_path)
        self.assertEqual(len(lessons), 2)
        self.assertIn("smart_home", lessons[0]["trigger"])

    def test_event_extraction_and_conflict_detection(self):
        now = datetime(2026, 12, 11, 10, 0)
        ev1 = extract_and_save_events("Team meeting tomorrow at 3pm", now=now, db_path=self.db_path)
        self.assertIsNotNone(ev1)
        self.assertEqual(ev1["conflicts"], [])

        # Overlapping event at 3:30pm tomorrow must trigger mathematical conflict
        ev2 = extract_and_save_events("Dentist appointment tomorrow at 3:30pm", now=now, db_path=self.db_path)
        self.assertIsNotNone(ev2)
        self.assertEqual(len(ev2["conflicts"]), 1)

    def test_temporal_memory_decay_immunity(self):
        upsert_semantic_fact("User likes dark mode", stated=True, confidence=0.90, db_path=self.db_path)
        upsert_semantic_fact("User might be testing audio", stated=False, confidence=0.80, db_path=self.db_path)

        # Simulate 90 days passing (2 half-lives -> 0.80 * 0.25 = 0.20 < 0.25)
        future_ts = time.time() + (90 * 86400)
        res = apply_memory_decay(half_life_days=45.0, min_visible_confidence=0.25, now_ts=future_ts, db_path=self.db_path)
        self.assertEqual(res["decayed"], 1)
        self.assertEqual(res["active_facts"], 1)

    def test_context_block_and_plugin_and_remote_endpoint(self):
        record_lesson("test_trig", "Always double-check", db_path=self.db_path)
        block = get_brain_context_block(db_path=self.db_path)
        self.assertIn("[SELF-LEARNED LESSONS]", block)

        out = friday_brain_run({"action": "itinerary"})
        self.assertIsInstance(out, str)

        app = FastAPI()
        register_remote_routes(
            app,
            auth_fn=lambda req: req.headers.get("authorization") == "Bearer ok",
            valid_token_fn=lambda tok: tok == "ok",
            who_fn=lambda req: "phone",
            get_lan_ip_fn=lambda: "127.0.0.1",
            get_port_fn=lambda: 8001,
            use_ssl_fn=lambda: True,
        )
        client = TestClient(app)
        self.assertEqual(client.get("/api/remote/brain").status_code, 401)
        r = client.get("/api/remote/brain", headers={"Authorization": "Bearer ok"})
        self.assertEqual(r.status_code, 200)
        self.assertIn("events", r.json())
        self.assertIn("lessons", r.json())


if __name__ == "__main__":
    unittest.main()
