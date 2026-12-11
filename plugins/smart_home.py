"""
plugins/smart_home.py — JARVIS Smart Room & Home Automation Plugin.

Controls Wi-Fi Smart Plugs/Bulbs (Tuya / Smart Life via tinytuya),
IR/RF appliances (AC, TV, Projector via BroadLink or Home Assistant),
and room scenes ("Movie Mode", "Goodnight", etc.).
"""
from __future__ import annotations

import json
import threading
import time
from pathlib import Path
from typing import Any

import httpx

BASE_DIR = Path(__file__).resolve().parent.parent
SMART_CONFIG_PATH = BASE_DIR / "config" / "smart_home.json"

PLUGIN = {
    "name": "smart_home",
    "description": (
        "Control smart home / room devices (lights, smart plugs, geyser, AC, TV, projector) "
        "via Wi-Fi (Tuya/SmartLife), BroadLink IR, or Home Assistant, or scan/list devices."
    ),
    "parameters": {
        "type": "OBJECT",
        "properties": {
            "action": {
                "type": "STRING",
                "description": "turn_on | turn_off | toggle | set_temp | list | scan | scene",
            },
            "device": {
                "type": "STRING",
                "description": "Device name or alias, e.g. 'lights', 'geyser', 'ac', 'projector', 'tv'",
            },
            "value": {
                "type": "STRING",
                "description": "Optional value such as temperature (e.g. '22') or scene name",
            },
        },
        "required": ["action"],
    },
}


def _default_config() -> dict[str, Any]:
    return {
        "home_assistant": {"url": "", "token": ""},
        "devices": [
            {"name": "Room Lights", "alias": "lights", "type": "bulb", "driver": "tuya", "device_id": "", "ip": "", "local_key": "", "state": "off"},
            {"name": "Geyser", "alias": "geyser", "type": "plug", "driver": "tuya", "device_id": "", "ip": "", "local_key": "", "state": "off"},
            {"name": "Air Conditioner", "alias": "ac", "type": "ir_ac", "driver": "broadlink", "ip": "", "mac": "", "state": "off"},
            {"name": "Projector / TV", "alias": "projector", "type": "ir_tv", "driver": "broadlink", "ip": "", "mac": "", "state": "off"},
        ],
        "scenes": {
            "goodnight": [{"device": "lights", "action": "turn_off"}, {"device": "projector", "action": "turn_off"}],
            "movie": [{"device": "lights", "action": "turn_off"}, {"device": "projector", "action": "turn_on"}],
        },
    }


def load_smart_config() -> dict[str, Any]:
    cfg = _default_config()
    try:
        if SMART_CONFIG_PATH.exists():
            raw = json.loads(SMART_CONFIG_PATH.read_text(encoding="utf-8-sig"))
            if isinstance(raw, dict):
                cfg.update(raw)
    except Exception:
        pass
    return cfg


def save_smart_config(cfg: dict[str, Any]) -> None:
    SMART_CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
    SMART_CONFIG_PATH.write_text(json.dumps(cfg, indent=2), encoding="utf-8")


def list_devices_public() -> dict[str, Any]:
    """Return configured smart devices without exposing raw tokens/local_keys."""
    cfg = load_smart_config()
    devices = []
    for d in cfg.get("devices") or []:
        devices.append({
            "name": str(d.get("name") or ""),
            "alias": str(d.get("alias") or ""),
            "type": str(d.get("type") or "plug"),
            "driver": str(d.get("driver") or "tuya"),
            "ip": str(d.get("ip") or ""),
            "state": str(d.get("state") or "off"),
            "configured": bool(
                d.get("entity_id")
                or (d.get("device_id") and d.get("ip") and d.get("local_key"))
                or (d.get("driver") == "broadlink" and d.get("ip"))
            ),
        })
    ha = cfg.get("home_assistant") or {}
    return {
        "devices": devices,
        "scenes": list((cfg.get("scenes") or {}).keys()),
        "ha_configured": bool(ha.get("url") and ha.get("token")),
    }


def upsert_device(payload: dict[str, Any]) -> dict[str, Any]:
    cfg = load_smart_config()
    devices = list(cfg.get("devices") or [])
    alias = str(payload.get("alias") or payload.get("name") or "").strip().lower().replace(" ", "_")
    if not alias:
        raise ValueError("Device name or alias is required")
    entry = {
        "name": str(payload.get("name") or alias).strip(),
        "alias": alias,
        "type": str(payload.get("type") or "plug").strip(),
        "driver": str(payload.get("driver") or "tuya").strip().lower(),
        "device_id": str(payload.get("device_id") or "").strip(),
        "ip": str(payload.get("ip") or "").strip(),
        "local_key": str(payload.get("local_key") or "").strip(),
        "entity_id": str(payload.get("entity_id") or "").strip(),
        "mac": str(payload.get("mac") or "").strip(),
        "ir_on": str(payload.get("ir_on") or "").strip(),
        "ir_off": str(payload.get("ir_off") or "").strip(),
        "state": "off",
    }
    replaced = False
    for idx, d in enumerate(devices):
        if str(d.get("alias") or "").lower() == alias:
            entry["state"] = d.get("state", "off")
            devices[idx] = entry
            replaced = True
            break
    if not replaced:
        devices.append(entry)
    cfg["devices"] = devices
    save_smart_config(cfg)
    return list_devices_public()


def _find_device(cfg: dict[str, Any], query: str) -> dict[str, Any] | None:
    q = query.strip().lower()
    if not q:
        return None
    for d in cfg.get("devices") or []:
        if q == str(d.get("alias") or "").lower() or q == str(d.get("name") or "").lower():
            return d
    for d in cfg.get("devices") or []:
        if q in str(d.get("alias") or "").lower() or q in str(d.get("name") or "").lower():
            return d
    return None


def _control_tuya(dev: dict[str, Any], turn_on: bool) -> tuple[bool, str]:
    try:
        import tinytuya
    except Exception:
        return False, "tinytuya not installed"
    did = str(dev.get("device_id") or "").strip()
    ip = str(dev.get("ip") or "").strip()
    lkey = str(dev.get("local_key") or "").strip()
    if not (did and ip and lkey):
        return False, f"{dev.get('name')} needs device_id, ip, and local_key in Smart Room setup."
    try:
        d = tinytuya.OutletDevice(did, ip, lkey)
        d.set_version(float(dev.get("version") or 3.3))
        d.set_socketTimeout(3)
        res = d.turn_on() if turn_on else d.turn_off()
        if isinstance(res, dict) and res.get("Error"):
            return False, str(res["Error"])
        return True, f"Turned {'on' if turn_on else 'off'} {dev.get('name')}."
    except Exception as exc:
        return False, f"Tuya error for {dev.get('name')}: {exc}"


def _control_home_assistant(cfg: dict[str, Any], dev: dict[str, Any], action: str, value: str = "") -> tuple[bool, str]:
    ha = cfg.get("home_assistant") or {}
    url = str(ha.get("url") or "").strip().rstrip("/")
    tok = str(ha.get("token") or "").strip()
    eid = str(dev.get("entity_id") or "").strip()
    if not (url and tok and eid):
        return False, "Home Assistant url/token/entity_id not configured."
    domain = eid.split(".", 1)[0] if "." in eid else "switch"
    svc = "turn_on" if action == "turn_on" else ("turn_off" if action == "turn_off" else "set_temperature")
    payload: dict[str, Any] = {"entity_id": eid}
    if svc == "set_temperature" and value:
        domain = "climate"
        payload["temperature"] = float(value)
    try:
        with httpx.Client(timeout=6.0) as client:
            r = client.post(
                f"{url}/api/services/{domain}/{svc}",
                headers={"Authorization": f"Bearer {tok}", "Content-Type": "application/json"},
                json=payload,
            )
            if r.status_code in (200, 201):
                return True, f"{dev.get('name')}: {svc} OK."
            return False, f"Home Assistant HTTP {r.status_code}"
    except Exception as exc:
        return False, f"Home Assistant error: {exc}"


def _control_broadlink(dev: dict[str, Any], action: str) -> tuple[bool, str]:
    try:
        import broadlink
    except Exception:
        return False, f"BroadLink library not installed; configure Home Assistant or Tuya for {dev.get('name')}."
    ip = str(dev.get("ip") or "").strip()
    mac_hex = str(dev.get("mac") or "").replace(":", "").replace("-", "").strip()
    ir_hex = str(dev.get("ir_on") if action == "turn_on" else dev.get("ir_off") or "").strip()
    if not (ip and mac_hex and ir_hex):
        return False, f"{dev.get('name')} needs BroadLink IP, MAC, and learned IR hex code."
    try:
        mac_bytes = bytes.fromhex(mac_hex)
        bdev = broadlink.gendevice(0x2737, (ip, 80), mac_bytes)
        bdev.auth()
        bdev.send_data(bytes.fromhex(ir_hex))
        return True, f"Sent BroadLink IR ({action}) to {dev.get('name')}."
    except Exception as exc:
        return False, f"BroadLink error: {exc}"


def execute_smart_action(action: str, device: str = "", value: str = "") -> dict[str, Any]:
    """Execute a smart home action and return structured result."""
    act = str(action or "").strip().lower()
    cfg = load_smart_config()

    if act == "list":
        return {"ok": True, **list_devices_public()}

    if act == "scan":
        try:
            import tinytuya
            found = tinytuya.deviceScan(verbose=False, maxretry=1)
            devices = [
                {"ip": ip, "gwId": info.get("gwId"), "version": info.get("version")}
                for ip, info in (found or {}).items()
            ]
            return {"ok": True, "scanned": devices, "count": len(devices)}
        except Exception as exc:
            return {"ok": False, "error": str(exc), "scanned": []}

    if act == "scene":
        scene_name = (value or device).strip().lower()
        steps = (cfg.get("scenes") or {}).get(scene_name)
        if not steps:
            return {"ok": False, "error": f"Unknown scene '{scene_name}'"}
        results = [execute_smart_action(s["action"], s["device"]) for s in steps]
        return {"ok": True, "scene": scene_name, "results": results}

    dev = _find_device(cfg, device)
    if not dev:
        return {"ok": False, "error": f"Device '{device}' not found in config/smart_home.json"}

    if act == "toggle":
        act = "turn_off" if str(dev.get("state") or "off").lower() == "on" else "turn_on"

    driver = str(dev.get("driver") or "tuya").lower()
    if driver == "home_assistant" or dev.get("entity_id"):
        ok, msg = _control_home_assistant(cfg, dev, act, value)
    elif driver == "broadlink":
        ok, msg = _control_broadlink(dev, act)
    else:
        ok, msg = _control_tuya(dev, act == "turn_on")

    if ok:
        dev["state"] = "on" if act == "turn_on" else "off"
        save_smart_config(cfg)
    return {"ok": ok, "message": msg, "device": dev.get("name"), "state": dev.get("state")}


def run(parameters: dict, player=None, session_memory=None) -> str:
    try:
        act = str(parameters.get("action") or "list").strip().lower()
        dev = str(parameters.get("device") or "").strip()
        val = str(parameters.get("value") or "").strip()

        if act == "scan":
            def _bg():
                res = execute_smart_action("scan")
                if player:
                    player.write_log(f"[SmartHome] Scan found {res.get('count', 0)} Wi-Fi device(s).")
            threading.Thread(target=_bg, daemon=True).start()
            return "Scanning local Wi-Fi for smart devices in the background."

        res = execute_smart_action(act, dev, val)
        if act == "list":
            names = [f"{d['name']} ({d['state']})" for d in res.get("devices", [])]
            return "Smart room devices: " + (", ".join(names) if names else "none configured.")
        msg = res.get("message") or res.get("error") or "Done."
        if player:
            player.write_log(f"[SmartHome] {msg}")
        return str(msg)
    except Exception as exc:
        return f"Smart home error: {exc}"
