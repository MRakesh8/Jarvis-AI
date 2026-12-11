"""Extra capabilities adapted from pranithvelar/Jarvis and jarvis_experiment.

Provides:
1. Obsidian / Markdown Knowledge Vault Notes (create, append, search, list).
2. n8n / External Webhook Automation Bridge (register, list, trigger).
3. Connectivity & Assistant Mode Manager + Adaptive Volume presets.
"""

from __future__ import annotations

import json
import re
import socket
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import httpx

ROOT_DIR = Path(__file__).resolve().parent.parent
CONFIG_DIR = ROOT_DIR / "config"
DEFAULT_VAULT_DIR = ROOT_DIR / "memory" / "vault"

VAULT_SETTINGS_PATH = CONFIG_DIR / "vault_settings.json"
WEBHOOKS_PATH = CONFIG_DIR / "webhooks.json"
ASSISTANT_MODE_PATH = CONFIG_DIR / "assistant_mode.json"

MODE_PRESETS: dict[str, dict[str, Any]] = {
    "normal": {"volume": 50, "muted": False, "description": "Balanced everyday volume"},
    "focus": {"volume": 15, "muted": False, "description": "Low distraction focus volume"},
    "work": {"volume": 35, "muted": False, "description": "Moderate office/work volume"},
    "study": {"volume": 25, "muted": False, "description": "Quiet study volume"},
    "meeting": {"volume": 60, "muted": False, "description": "Clear call/meeting volume"},
    "chill": {"volume": 55, "muted": False, "description": "Media and music volume"},
    "stealth": {"volume": 0, "muted": True, "description": "Silent muted stealth mode"},
}


def _read_json(path: Path, default: Any) -> Any:
    try:
        if path.exists():
            return json.loads(path.read_text(encoding="utf-8"))
    except Exception:
        pass
    return default


def _write_json(path: Path, data: Any) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(data, indent=2, ensure_ascii=False), encoding="utf-8")


def _slugify(name: str) -> str:
    cleaned = re.sub(r'[<>:"/\\|?*\x00-\x1f]+', "_", name.strip())
    cleaned = re.sub(r"\s+", "_", cleaned).strip("._")
    return cleaned or f"note_{datetime.now().strftime('%Y%m%d_%H%M%S')}"


# ── 1. Obsidian / Markdown Vault Notes ───────────────────────────────────────

def get_vault_dir(vault_path: Path | None = None) -> Path:
    if vault_path is not None:
        return Path(vault_path)
    cfg = _read_json(VAULT_SETTINGS_PATH, {})
    custom = str(cfg.get("vault_path") or "").strip()
    return Path(custom) if custom else DEFAULT_VAULT_DIR


def configure_vault_path(path_str: str) -> dict[str, Any]:
    target = Path(path_str).expanduser().resolve()
    target.mkdir(parents=True, exist_ok=True)
    _write_json(VAULT_SETTINGS_PATH, {"vault_path": str(target)})
    return {"ok": True, "vault_path": str(target)}


def create_vault_note(
    title: str,
    content: str,
    tags: list[str] | None = None,
    folder: str = "JARVIS_Notes",
    vault_path: Path | None = None,
) -> dict[str, Any]:
    title_clean = str(title or "").strip()
    if not title_clean:
        raise ValueError("Note title is required.")
    base_dir = get_vault_dir(vault_path)
    safe_folder = _slugify(folder) if folder else "JARVIS_Notes"
    target_dir = base_dir / safe_folder
    target_dir.mkdir(parents=True, exist_ok=True)

    filename = f"{_slugify(title_clean)}.md"
    note_file = target_dir / filename
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M")
    clean_tags = [re.sub(r"^#+", "", str(t).strip()) for t in (tags or ["jarvis"]) if str(t).strip()]
    tag_line = ", ".join(clean_tags)
    hash_tags = " ".join(f"#{t}" for t in clean_tags)

    md = (
        f"---\n"
        f"title: {title_clean}\n"
        f"created: {now_str}\n"
        f"tags: [{tag_line}]\n"
        f"source: jarvis\n"
        f"---\n\n"
        f"# {title_clean}\n\n"
        f"> Created by JARVIS on {now_str}\n\n"
        f"{str(content or '').strip()}\n\n"
        f"---\n"
        f"{hash_tags}\n"
    )
    note_file.write_text(md, encoding="utf-8")
    return {"ok": True, "title": title_clean, "path": str(note_file), "tags": clean_tags}


def append_vault_note(
    title: str,
    content: str,
    folder: str = "JARVIS_Notes",
    vault_path: Path | None = None,
) -> dict[str, Any]:
    title_clean = str(title or "").strip() or datetime.now().strftime("Daily_%Y-%m-%d")
    base_dir = get_vault_dir(vault_path)
    target_dir = base_dir / (_slugify(folder) if folder else "JARVIS_Notes")
    note_file = target_dir / f"{_slugify(title_clean)}.md"
    if not note_file.exists():
        return create_vault_note(title_clean, content, folder=folder, vault_path=base_dir)
    now_str = datetime.now().strftime("%Y-%m-%d %H:%M")
    addition = f"\n## {now_str}\n{str(content or '').strip()}\n"
    with note_file.open("a", encoding="utf-8") as fh:
        fh.write(addition)
    return {"ok": True, "title": title_clean, "path": str(note_file), "appended": True}


def search_vault_notes(
    query: str,
    limit: int = 10,
    vault_path: Path | None = None,
) -> list[dict[str, Any]]:
    base_dir = get_vault_dir(vault_path)
    if not base_dir.exists():
        return []
    q = str(query or "").strip().lower()
    matches: list[dict[str, Any]] = []
    for md_file in sorted(base_dir.rglob("*.md")):
        try:
            text = md_file.read_text(encoding="utf-8", errors="ignore")
        except Exception:
            continue
        if not q or q in md_file.name.lower() or q in text.lower():
            snippet = " ".join(text.splitlines()[:6])[:180]
            matches.append({"name": md_file.stem, "path": str(md_file), "snippet": snippet})
            if len(matches) >= max(1, min(limit, 50)):
                break
    return matches


# ── 2. n8n / External Webhook Automation Bridge ──────────────────────────────

def _load_webhooks(webhooks_path: Path | None = None) -> dict[str, Any]:
    path = webhooks_path or WEBHOOKS_PATH
    data = _read_json(path, {})
    if not isinstance(data, dict):
        data = {}
    data.setdefault("endpoints", {})
    return data


def register_webhook(
    name: str,
    url: str,
    description: str = "",
    webhooks_path: Path | None = None,
) -> dict[str, Any]:
    path = webhooks_path or WEBHOOKS_PATH
    key = _slugify(name).lower()
    clean_url = str(url or "").strip()
    if not (clean_url.startswith("http://") or clean_url.startswith("https://")):
        raise ValueError("Webhook URL must start with http:// or https://")
    data = _load_webhooks(path)
    data["endpoints"][key] = {
        "name": name.strip() or key,
        "url": clean_url,
        "description": str(description or "").strip(),
        "updated_at": datetime.now(timezone.utc).isoformat(),
    }
    _write_json(path, data)
    return {"ok": True, "key": key, "endpoint": data["endpoints"][key]}


def list_webhooks(webhooks_path: Path | None = None) -> dict[str, Any]:
    data = _load_webhooks(webhooks_path)
    return {"endpoints": data.get("endpoints", {}), "has_inbound_secret": bool(data.get("inbound_secret"))}


def verify_inbound_webhook_secret(secret: str, webhooks_path: Path | None = None) -> bool:
    data = _load_webhooks(webhooks_path)
    expected = str(data.get("inbound_secret") or "").strip()
    if not expected:
        return False
    import hmac
    return hmac.compare_digest(expected, str(secret or "").strip())


def trigger_webhook(
    name_or_url: str,
    payload: dict[str, Any] | None = None,
    timeout_s: float = 10.0,
    webhooks_path: Path | None = None,
) -> dict[str, Any]:
    target = str(name_or_url or "").strip()
    if not target:
        raise ValueError("Webhook name or URL is required.")
    if target.startswith("http://") or target.startswith("https://"):
        url = target
    else:
        data = _load_webhooks(webhooks_path)
        entry = data.get("endpoints", {}).get(_slugify(target).lower())
        if not entry:
            raise ValueError(f"Webhook '{target}' is not registered.")
        url = entry["url"]

    body = payload if isinstance(payload, dict) else {}
    resp = httpx.post(url, json=body, timeout=timeout_s, follow_redirects=True)
    return {
        "ok": 200 <= resp.status_code < 300,
        "status_code": resp.status_code,
        "url": url,
        "response_preview": resp.text[:300],
    }


# ── 3. Connectivity & Assistant Mode Manager + Adaptive Volume ───────────────

def check_connectivity_mode(timeout_s: float = 2.0) -> dict[str, Any]:
    internet_ok = False
    try:
        with socket.create_connection(("8.8.8.8", 53), timeout=timeout_s):
            internet_ok = True
    except Exception:
        internet_ok = False

    api_keys_path = CONFIG_DIR / "api_keys.json"
    keys = _read_json(api_keys_path, {})
    has_gemini = bool(str(keys.get("gemini_api_key") or "").strip())
    online_brain = internet_ok and has_gemini

    return {
        "internet": internet_ok,
        "gemini_configured": has_gemini,
        "mode": "online" if online_brain else ("internet_only" if internet_ok else "offline"),
        "brain_provider": "gemini" if online_brain else "local_fallback",
        "checked_at": datetime.now(timezone.utc).isoformat(),
    }


def _apply_system_volume(volume: int, muted: bool) -> dict[str, Any]:
    try:
        from actions.computer_settings import mute_set, volume_set

        mute_set(bool(muted))
        if not muted:
            volume_set(int(volume))
        return {"applied": True, "volume": int(volume), "muted": bool(muted)}
    except Exception as exc:
        return {"applied": False, "reason": str(exc), "volume": int(volume), "muted": bool(muted)}


def get_assistant_mode(mode_path: Path | None = None) -> dict[str, Any]:
    saved = _read_json(mode_path or ASSISTANT_MODE_PATH, {})
    current = str(saved.get("mode") or "normal").lower()
    if current not in MODE_PRESETS:
        current = "normal"
    return {
        "mode": current,
        "preset": MODE_PRESETS[current],
        "presets": MODE_PRESETS,
        "updated_at": saved.get("updated_at"),
        "connectivity": check_connectivity_mode(timeout_s=1.0),
    }


def set_assistant_mode(
    mode: str,
    apply_volume: bool = True,
    mode_path: Path | None = None,
) -> dict[str, Any]:
    path = mode_path or ASSISTANT_MODE_PATH
    key = str(mode or "").strip().lower()
    if key not in MODE_PRESETS:
        valid = ", ".join(MODE_PRESETS.keys())
        raise ValueError(f"Unknown mode '{mode}'. Choose one of: {valid}")
    preset = MODE_PRESETS[key]
    volume_result = (
        _apply_system_volume(preset["volume"], preset["muted"])
        if apply_volume
        else {"applied": False, "skipped": True}
    )
    record = {
        "mode": key,
        "volume": preset["volume"],
        "muted": preset["muted"],
        "updated_at": datetime.now(timezone.utc).isoformat(),
    }
    _write_json(path, record)
    return {"ok": True, **record, "description": preset["description"], "volume_result": volume_result}
