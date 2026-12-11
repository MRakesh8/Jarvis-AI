"""
tests/test_target_accuracy_matrix.py — Tests A-I for desktop UI target accuracy,
bounding-box resolution, coordinate scaling, freshness, ambiguity, and verification.
"""
from __future__ import annotations

import io
from pathlib import Path
import sys
import unittest
from unittest.mock import patch

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from PIL import Image

from core.interaction import ActionRequest, ActionStatus, DesktopActionBridge
from core.perception.models import CursorInfo, DesktopObservation, MonitorInfo, WindowInfo
from core.screen_intelligence.contracts import OCRBox


def _make_png(w: int, h: int) -> bytes:
    buf = io.BytesIO()
    Image.new("RGB", (w, h), color=(30, 30, 30)).save(buf, format="PNG")
    return buf.getvalue()


def _sidebar_obs(
    *,
    mon_left: int = 0,
    mon_top: int = 0,
    mon_w: int = 1920,
    mon_h: int = 1080,
    img_w: int = 1280,
    img_h: int = 720,
    dpi_scale: float = 1.0,
    win_title: str = "Antigravity",
    win_rect: tuple[int, int, int, int] = (0, 0, 1920, 1080),
) -> DesktopObservation:
    mon = MonitorInfo(index=1, left=mon_left, top=mon_top, width=mon_w, height=mon_h, is_primary=True, dpi_scale=dpi_scale)
    win = WindowInfo(
        hwnd=101,
        title=win_title,
        left=win_rect[0],
        top=win_rect[1],
        right=win_rect[2],
        bottom=win_rect[3],
        is_foreground=True,
    )
    return DesktopObservation(
        timestamp="2026-11-27T11:15:00",
        capture_status="OK",
        monitors=[mon],
        active_monitor_index=1,
        screen_width=mon_w,
        screen_height=mon_h,
        dpi_scale=dpi_scale,
        active_window=win,
        cursor=CursorInfo(x=mon_left + 100, y=mon_top + 100, monitor_index=1),
        screenshot_bytes=_make_png(img_w, img_h),
        processed_image_width=img_w,
        processed_image_height=img_h,
    )


class _EmptyScreenview:
    elements = []


class TestTargetAccuracyMatrix(unittest.TestCase):
    def _sidebar_ocr_boxes(self, scale_from_1920: float = 1280 / 1920) -> list[OCRBox]:
        # Sidebar items stacked vertically in 1920x1080 space, scaled to image space:
        #   y=200..224: "Jarvis AI"
        #   y=232..256: "API Key Management" (3 word boxes on same line_id=2)
        #   y=264..288: "CLI Project"
        s = scale_from_1920
        return [
            OCRBox(text="Jarvis", x=int(round(40 * s)), y=int(round(200 * s)), w=int(round(45 * s)), h=int(round(24 * s)), confidence=0.95, line_id=1),
            OCRBox(text="AI", x=int(round(90 * s)), y=int(round(200 * s)), w=int(round(20 * s)), h=int(round(24 * s)), confidence=0.95, line_id=1),
            OCRBox(text="API", x=int(round(40 * s)), y=int(round(232 * s)), w=int(round(28 * s)), h=int(round(24 * s)), confidence=0.96, line_id=2),
            OCRBox(text="Key", x=int(round(72 * s)), y=int(round(232 * s)), w=int(round(30 * s)), h=int(round(24 * s)), confidence=0.96, line_id=2),
            OCRBox(text="Management", x=int(round(106 * s)), y=int(round(232 * s)), w=int(round(94 * s)), h=int(round(24 * s)), confidence=0.96, line_id=2),
            OCRBox(text="CLI", x=int(round(40 * s)), y=int(round(264 * s)), w=int(round(28 * s)), h=int(round(24 * s)), confidence=0.95, line_id=3),
            OCRBox(text="Project", x=int(round(72 * s)), y=int(round(264 * s)), w=int(round(58 * s)), h=int(round(24 * s)), confidence=0.95, line_id=3),
        ]

    def _run_ocr_click(self, target: str, obs_before: DesktopObservation, obs_after: DesktopObservation, boxes: list[OCRBox], expected_title: str = ""):
        clicked: list[tuple[int, int]] = []
        calls = {"n": 0}

        def observe():
            calls["n"] += 1
            return obs_before if calls["n"] == 1 else obs_after

        def driver(_req, coords):
            clicked.append(coords)
            return f"Clicked {coords}"

        bridge = DesktopActionBridge(observe_fn=observe, driver_fn=driver)
        with patch("core.screenview.look", return_value=_EmptyScreenview()), \
             patch("core.screen_intelligence.OCREngine.extract", return_value=(boxes, [], "mock")):
            res = bridge.run(
                ActionRequest(
                    action_type="click",
                    target_query=target,
                    expected_window_title=expected_title,
                )
            )
        return res, clicked

    def test_a_jarvis_ai_folder(self):
        obs1 = _sidebar_obs()
        obs2 = _sidebar_obs(win_title="Jarvis AI - Antigravity")
        res, clicked = self._run_ocr_click("Jarvis AI", obs1, obs2, self._sidebar_ocr_boxes(), expected_title="Jarvis AI")
        self.assertEqual(res.status, ActionStatus.ACTION_VERIFIED)
        cx, cy = clicked[0]
        self.assertTrue(40 <= cx <= 110 and 200 <= cy <= 224, msg=f"Clicked {clicked[0]}")
        self.assertTrue(res.evidence["diagnostics"]["click_inside_target"])

    def test_b_api_key_management_not_jarvis_ai_on_downscaled_screenshot(self):
        # Critical regression test: 1280x720 compressed screenshot on 1920x1080 monitor.
        # Previously clicked y ~= 162 (hitting Jarvis AI above) instead of y ~= 244!
        obs1 = _sidebar_obs(mon_w=1920, mon_h=1080, img_w=1280, img_h=720)
        obs2 = _sidebar_obs(mon_w=1920, mon_h=1080, img_w=1280, img_h=720, win_title="API Key Management - Antigravity")
        res, clicked = self._run_ocr_click("API Key Management", obs1, obs2, self._sidebar_ocr_boxes(), expected_title="API Key Management")
        self.assertEqual(res.status, ActionStatus.ACTION_VERIFIED)
        cx, cy = clicked[0]
        self.assertTrue(40 <= cx <= 200 and 232 <= cy <= 256, msg=f"Clicked {clicked[0]} instead of API Key Management (y=232..256)")
        self.assertEqual(res.evidence["diagnostics"]["coordinate_transform"]["scale_x"], 1.5)
        self.assertEqual(res.evidence["diagnostics"]["coordinate_transform"]["scale_y"], 1.5)

    def test_c_cli_project_folder(self):
        obs1 = _sidebar_obs()
        obs2 = _sidebar_obs(win_title="CLI Project - Antigravity")
        res, clicked = self._run_ocr_click("CLI Project", obs1, obs2, self._sidebar_ocr_boxes(), expected_title="CLI Project")
        self.assertEqual(res.status, ActionStatus.ACTION_VERIFIED)
        cx, cy = clicked[0]
        self.assertTrue(40 <= cx <= 130 and 264 <= cy <= 288, msg=f"Clicked {clicked[0]}")

    def test_d_and_e_adjacent_above_and_below_items(self):
        obs1 = _sidebar_obs()
        obs_above = _sidebar_obs(win_title="Jarvis AI - Antigravity")
        obs_below = _sidebar_obs(win_title="CLI Project - Antigravity")
        res_above, click_above = self._run_ocr_click("Jarvis AI", obs1, obs_above, self._sidebar_ocr_boxes(), expected_title="Jarvis AI")
        res_below, click_below = self._run_ocr_click("CLI Project", obs1, obs_below, self._sidebar_ocr_boxes(), expected_title="CLI Project")
        self.assertEqual(res_above.status, ActionStatus.ACTION_VERIFIED)
        self.assertEqual(res_below.status, ActionStatus.ACTION_VERIFIED)
        self.assertLess(click_above[0][1], 230)
        self.assertGreater(click_below[0][1], 260)

    def test_f_ambiguous_similar_labels_blocked(self):
        boxes = [
            OCRBox(text="API", x=40, y=100, w=28, h=20, confidence=0.95, line_id=1),
            OCRBox(text="Key", x=72, y=100, w=30, h=20, confidence=0.95, line_id=1),
            OCRBox(text="API", x=40, y=140, w=28, h=20, confidence=0.95, line_id=2),
            OCRBox(text="Key", x=72, y=140, w=30, h=20, confidence=0.95, line_id=2),
        ]
        obs1 = _sidebar_obs(img_w=1920, img_h=1080)
        res, clicked = self._run_ocr_click("API Key", obs1, obs1, boxes)
        self.assertEqual(res.status, ActionStatus.ACTION_BLOCKED)
        self.assertEqual(clicked, [])

    def test_g_scrolled_sidebar_uses_fresh_coordinates(self):
        # First observation had item at y=400; after scroll, fresh observation has it at y=160
        boxes_scrolled = [
            OCRBox(text="API", x=40, y=160, w=28, h=20, confidence=0.95, line_id=1),
            OCRBox(text="Key", x=72, y=160, w=30, h=20, confidence=0.95, line_id=1),
            OCRBox(text="Management", x=106, y=160, w=94, h=20, confidence=0.95, line_id=1),
        ]
        obs1 = _sidebar_obs(img_w=1920, img_h=1080)
        obs2 = _sidebar_obs(img_w=1920, img_h=1080, win_title="API Key Management")
        res, clicked = self._run_ocr_click("API Key Management", obs1, obs2, boxes_scrolled, expected_title="API Key Management")
        self.assertEqual(res.status, ActionStatus.ACTION_VERIFIED)
        self.assertTrue(160 <= clicked[0][1] <= 180)

    def test_h_window_moved_recalculates_coordinates(self):
        obs1 = _sidebar_obs(img_w=1920, img_h=1080, win_rect=(0, 0, 1000, 800))
        obs2 = _sidebar_obs(img_w=1920, img_h=1080, win_rect=(400, 100, 1400, 900), win_title="API Key Management")
        boxes_moved = [
            OCRBox(text="API", x=440, y=300, w=28, h=20, confidence=0.95, line_id=1),
            OCRBox(text="Key", x=472, y=300, w=30, h=20, confidence=0.95, line_id=1),
            OCRBox(text="Management", x=506, y=300, w=94, h=20, confidence=0.95, line_id=1),
        ]
        res, clicked = self._run_ocr_click("API Key Management", obs2, obs2, boxes_moved, expected_title="API Key Management")
        self.assertEqual(res.status, ActionStatus.ACTION_VERIFIED)
        self.assertTrue(440 <= clicked[0][0] <= 600 and 300 <= clicked[0][1] <= 320)

    def test_i_negative_monitor_offset_and_dpi_scaling(self):
        obs1 = _sidebar_obs(mon_left=-1920, mon_top=0, mon_w=1920, mon_h=1080, img_w=1280, img_h=720, dpi_scale=1.5)
        obs2 = _sidebar_obs(mon_left=-1920, mon_top=0, mon_w=1920, mon_h=1080, img_w=1280, img_h=720, dpi_scale=1.5, win_title="API Key Management")
        res, clicked = self._run_ocr_click("API Key Management", obs1, obs2, self._sidebar_ocr_boxes(), expected_title="API Key Management")
        self.assertEqual(res.status, ActionStatus.ACTION_VERIFIED)
        cx, cy = clicked[0]
        self.assertTrue(-1920 <= cx < 0 and 232 <= cy <= 256, msg=f"Clicked {clicked[0]}")

    def test_post_click_mismatch_reports_failed(self):
        obs1 = _sidebar_obs()
        obs_wrong = _sidebar_obs(win_title="Jarvis AI - Antigravity")
        res, _ = self._run_ocr_click("API Key Management", obs1, obs_wrong, self._sidebar_ocr_boxes(), expected_title="API Key Management")
        self.assertEqual(res.status, ActionStatus.ACTION_FAILED)
        self.assertFalse(res.verified)


if __name__ == "__main__":
    unittest.main()
