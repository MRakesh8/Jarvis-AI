"""
scripts/validate_live_desktop.py — Safe Interactive Windows Desktop Validation.

Run inside an interactive Windows user session:
    .venv\\Scripts\\python.exe scripts\\validate_live_desktop.py
"""
from __future__ import annotations

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from core.context import DesktopContextEngine
from core.interaction import ActionRequest, DesktopActionBridge
from core.perception import DesktopPerceptionEngine
from core.screen_intelligence import PerceptionSnapshot, ScreenIntelligenceEngine


def main() -> int:
    print("=== 1. Desktop Perception ===")
    obs = DesktopPerceptionEngine().observe(capture_screen=True, include_rois=True)
    print(f"Status: {obs.capture_status} | Monitors: {len(obs.monitors)} | Active: {obs.screen_width}x{obs.screen_height} @ {obs.dpi_scale}x")
    print(f"Window: {obs.active_window.title if obs.active_window else None} ({obs.active_window.process_name if obs.active_window else None})")
    print(f"Cursor: {obs.cursor}")
    if obs.errors:
        print("Errors:", obs.errors)
        return 1

    print("\n=== 2. Screen Intelligence & OCR ===")
    snap = PerceptionSnapshot.from_observation(obs)
    intel = ScreenIntelligenceEngine().analyze(snap, "What is on my screen?")
    print(f"App: {intel.app_name} | OCR lines: {len(intel.ocr_lines)} | Timings: {intel.timing_ms}")

    print("\n=== 3. Context Engine ===")
    ctx_eng = DesktopContextEngine()
    print(ctx_eng.answer_query("Which application is open?")["answer"])

    print("\n=== 4. Safe Non-Destructive Interaction (Scroll Check) ===")
    bridge = DesktopActionBridge()
    res = bridge.run(ActionRequest(action_type="scroll", scroll_direction="down", scroll_amount=0))
    print(f"Action Result: {res.status.value} | Executed: {res.executed} | Error: {res.error}")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
