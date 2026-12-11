"""JARVIS Extras plugin: Obsidian/Markdown Vault Notes, n8n Webhooks, and Adaptive Modes."""

from __future__ import annotations

from typing import Any

from core import jarvis_extras

PLUGIN = {
    "name": "jarvis_extras",
    "description": (
        "Manage Obsidian/Markdown vault notes (create_note, append_note, search_notes, set_vault), "
        "n8n/external webhooks (register_webhook, list_webhooks, trigger_webhook), "
        "and connectivity + adaptive volume assistant modes (set_mode, get_mode, check_connectivity)."
    ),
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "action": {
                "type": "STRING",
                "description": (
                    "Action to run: create_note, append_note, search_notes, set_vault, "
                    "register_webhook, list_webhooks, trigger_webhook, "
                    "set_mode, get_mode, check_connectivity, set_opacity."
                ),
            },
            "opacity": {"type": "NUMBER", "description": "Window opacity between 0.35 and 1.0 (for set_opacity)."},
            "title": {"type": "STRING", "description": "Note title (for note actions)."},
            "content": {"type": "STRING", "description": "Markdown note body (for create_note / append_note)."},
            "tags": {"type": "ARRAY", "items": {"type": "STRING"}, "description": "Optional tags for note."},
            "folder": {"type": "STRING", "description": "Optional vault subfolder (default JARVIS_Notes)."},
            "query": {"type": "STRING", "description": "Search text (for search_notes)."},
            "vault_path": {"type": "STRING", "description": "Folder path for Obsidian/Markdown vault."},
            "name": {"type": "STRING", "description": "Webhook friendly name or target URL."},
            "url": {"type": "STRING", "description": "Webhook URL (for register_webhook)."},
            "payload": {"type": "OBJECT", "description": "JSON payload (for trigger_webhook)."},
            "mode": {
                "type": "STRING",
                "description": "Assistant mode: normal, focus, work, study, meeting, chill, stealth.",
            },
        },
        "required": ["action"],
    },
}


def _log(player: Any, msg: str) -> None:
    if player is not None:
        try:
            player.write_log(msg)
        except Exception:
            pass


def run(parameters: dict, player=None, session_memory=None) -> str:
    try:
        params = parameters or {}
        action = str(params.get("action") or "").strip().lower()

        if action == "create_note":
            res = jarvis_extras.create_vault_note(
                title=str(params.get("title") or ""),
                content=str(params.get("content") or ""),
                tags=params.get("tags"),
                folder=str(params.get("folder") or "JARVIS_Notes"),
            )
            _log(player, f"Vault note saved: {res['path']}")
            if player is not None:
                try:
                    player.show_content(f"Note: {res['title']}", str(params.get("content") or ""))
                except Exception:
                    pass
            return f"Saved note '{res['title']}' to your vault."

        if action == "append_note":
            res = jarvis_extras.append_vault_note(
                title=str(params.get("title") or ""),
                content=str(params.get("content") or ""),
                folder=str(params.get("folder") or "JARVIS_Notes"),
            )
            _log(player, f"Vault note updated: {res['path']}")
            return f"Updated note '{res['title']}' in your vault."

        if action == "search_notes":
            hits = jarvis_extras.search_vault_notes(str(params.get("query") or ""))
            if not hits:
                return "No matching notes found in your vault."
            summary = "\n".join(f"- {h['name']}: {h['snippet']}" for h in hits[:8])
            if player is not None:
                try:
                    player.show_content("Vault Search Results", summary)
                except Exception:
                    pass
            return f"Found {len(hits)} matching note(s): {', '.join(h['name'] for h in hits[:5])}."

        if action == "set_vault":
            res = jarvis_extras.configure_vault_path(str(params.get("vault_path") or ""))
            return f"Vault path configured to {res['vault_path']}."

        if action == "register_webhook":
            res = jarvis_extras.register_webhook(
                name=str(params.get("name") or ""),
                url=str(params.get("url") or ""),
                description=str(params.get("content") or ""),
            )
            return f"Webhook '{res['key']}' registered."

        if action == "list_webhooks":
            res = jarvis_extras.list_webhooks()
            names = list(res.get("endpoints", {}).keys())
            return f"Registered webhooks: {', '.join(names)}." if names else "No webhooks registered yet."

        if action == "trigger_webhook":
            res = jarvis_extras.trigger_webhook(
                name_or_url=str(params.get("name") or params.get("url") or ""),
                payload=params.get("payload") if isinstance(params.get("payload"), dict) else {},
            )
            _log(player, f"Webhook triggered ({res['status_code']}): {res['url']}")
            if res["ok"]:
                return f"Webhook triggered successfully (HTTP {res['status_code']})."
            return f"Webhook returned HTTP {res['status_code']}."

        if action == "set_mode":
            res = jarvis_extras.set_assistant_mode(str(params.get("mode") or "normal"))
            _log(player, f"Assistant mode -> {res['mode']} (vol {res['volume']}%)")
            return f"Switched to {res['mode']} mode ({res['description']}, volume {res['volume']}%)."

        if action == "get_mode":
            res = jarvis_extras.get_assistant_mode()
            conn = res["connectivity"]["mode"]
            return f"Current mode is {res['mode']} ({res['preset']['volume']}% volume), connectivity is {conn}."

        if action == "check_connectivity":
            res = jarvis_extras.check_connectivity_mode()
            return f"Connectivity mode is {res['mode']} using {res['brain_provider']}."

        if action == "set_opacity":
            level = float(params.get("opacity") if params.get("opacity") is not None else 0.92)
            clamped = max(0.35, min(1.0, level))
            if player is not None and hasattr(player, "set_opacity"):
                player.set_opacity(clamped)
                return f"Set JARVIS window opacity to {int(clamped * 100)}%."
            return "Window opacity control is only available when the desktop HUD is running."

        return (
            "Unknown jarvis_extras action. Use create_note, append_note, search_notes, set_vault, "
            "register_webhook, list_webhooks, trigger_webhook, set_mode, get_mode, check_connectivity, or set_opacity."
        )
    except Exception as exc:
        return f"Jarvis extras error: {exc}"
