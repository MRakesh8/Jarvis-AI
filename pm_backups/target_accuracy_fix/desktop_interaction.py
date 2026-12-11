"""
actions/desktop_interaction.py — Controlled desktop interaction & capability tool.
"""
from __future__ import annotations

import json

from core.interaction import ActionRequest, CapabilityBroker, DesktopActionBridge


def desktop_interaction(parameters: dict, player=None) -> str:
    try:
        p = dict(parameters or {})
        action = str(p.get("action") or "capabilities").strip().lower()

        if action == "capabilities":
            caps = CapabilityBroker(player=player).list_capabilities()
            if player is not None:
                try:
                    player.show_content("Available Capabilities", json.dumps(caps, indent=2))
                except Exception:
                    pass
            avail = [c["name"] for c in caps if c.get("available")]
            return f"Sir, available execution capabilities: {', '.join(avail) if avail else 'none'}."

        coords = None
        if p.get("x") is not None and p.get("y") is not None:
            coords = (int(p["x"]), int(p["y"]))

        req = ActionRequest(
            action_type=action,
            target_query=str(p.get("target") or ""),
            coordinates=coords,
            text=str(p.get("text") or ""),
            keys=tuple(p.get("keys") or ()),
            scroll_direction=str(p.get("direction") or "down"),
            scroll_amount=int(p.get("amount") or 3),
            expected_window_title=str(p.get("expected_window_title") or ""),
            expected_workspace=str(p.get("expected_workspace") or ""),
            approval_granted=bool(p.get("approval_granted", False)),
            workspace=str(p.get("workspace") or ""),
        )
        res = DesktopActionBridge().run(req)
        if player is not None:
            try:
                player.write_log(f"JARVIS [Interaction]: {res.status.value} -> {res.target}")
            except Exception:
                pass
        if res.error:
            return f"Sir, {res.status.value}: {res.error}"
        return f"Sir, {res.requested_action} on '{res.target}' finished with status {res.status.value}."
    except Exception as exc:
        return f"Sir, desktop_interaction encountered an error: {exc}"


TOOL = {
    "name": "desktop_interaction",
    "description": (
        "Controlled desktop interaction with pre/post observation, risk classification, "
        "approval gates, and verification. Supports 'capabilities', 'click', 'double_click', "
        "'right_click', 'move', 'scroll', 'type', 'hotkey', 'press', and 'focus_window'."
    ),
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "action": {"type": "STRING"},
            "target": {"type": "STRING"},
            "x": {"type": "INTEGER"},
            "y": {"type": "INTEGER"},
            "text": {"type": "STRING"},
            "keys": {"type": "ARRAY", "items": {"type": "STRING"}},
            "expected_window_title": {"type": "STRING"},
            "workspace": {"type": "STRING"},
            "approval_granted": {"type": "BOOLEAN"},
        },
        "required": ["action"],
    },
    "handler": desktop_interaction,
}
