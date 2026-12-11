"""
dashboard/remote_control.py — High-tech, security-gated Laptop Remote Control.

Provides:
  - Live system telemetry (CPU, RAM, battery, disk, active window, network/Tailscale)
  - Live JPEG screen streaming over WebSocket (/ws/screen) using mss + Pillow
  - Remote touchpad, tap-to-click (normalized coords), keyboard & media control
  - Safe system power/app/process/clipboard control with confirmation + audit log
  - Sandboxed file browser & download (blocking private keys / certs / credentials)
"""
from __future__ import annotations

import asyncio
import ctypes
import hashlib
import io
import json
import os
import secrets
import shutil
import subprocess
import time
from datetime import datetime
from pathlib import Path
from typing import Any, Callable

import psutil
from fastapi import FastAPI, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse

BASE_DIR = Path(__file__).resolve().parent.parent
AUDIT_LOG = BASE_DIR / "reports" / "remote_audit.log"
PIN_FILE = BASE_DIR / "config" / "remote_pin.json"
ANDROID_APK_DIR = BASE_DIR / "Android App APK"
_LEGACY_APK_DIR = BASE_DIR / "mobile_app" / "app" / "build" / "outputs" / "apk" / "debug"
APK_PATH = ANDROID_APK_DIR / "app-debug.apk"
APK_META_PATH = ANDROID_APK_DIR / "output-metadata.json"
RELEASE_NOTES_PATH = ANDROID_APK_DIR / "release_notes.json"
_APK_CACHE: dict[str, Any] = {"sig": None, "info": None}


def _resolve_apk_file(primary: Path, fallback: Path) -> Path:
    return primary if primary.exists() and primary.is_file() else fallback

# Sensitive paths that must NEVER be browsed or downloaded remotely
_BLOCKED_NAMES = {
    "api_keys.json",
    "remote_pin.json",
    "jarvis.key",
    "jarvis.crt",
    ".env",
    "id_rsa",
    "id_ed25519",
}
_BLOCKED_PARTS = {"certs", ".ssh", ".gnupg", ".aws", ".kube"}


def _audit(who: str, action: str, detail: str = "", ok: bool = True) -> None:
    try:
        AUDIT_LOG.parent.mkdir(parents=True, exist_ok=True)
        ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
        line = f"[{ts}] who={who} ok={ok} action={action} {detail}\n"
        with open(AUDIT_LOG, "a", encoding="utf-8") as f:
            f.write(line)
    except Exception:
        pass


def _is_safe_path(target: Path) -> bool:
    try:
        resolved = target.resolve()
    except Exception:
        return False
    home = Path.home().resolve()
    base = BASE_DIR.resolve()
    in_home = resolved == home or home in resolved.parents
    in_base = resolved == base or base in resolved.parents
    if not (in_home or in_base):
        return False
    if resolved.name.lower() in _BLOCKED_NAMES:
        return False
    for part in resolved.parts:
        if part.lower() in _BLOCKED_PARTS:
            return False
    return True


def _get_pin_hash() -> tuple[str, str] | None:
    try:
        if not PIN_FILE.exists():
            return None
        data = json.loads(PIN_FILE.read_text(encoding="utf-8"))
        salt = data.get("salt", "")
        h = data.get("hash", "")
        return (salt, h) if (salt and h) else None
    except Exception:
        return None


def _verify_pin(pin: str) -> bool:
    stored = _get_pin_hash()
    if stored is None:
        return True  # No PIN configured yet
    salt, expected = stored
    got = hashlib.sha256(f"{salt}:{pin}".encode("utf-8")).hexdigest()
    return secrets.compare_digest(got, expected)


def _set_pin(new_pin: str) -> None:
    PIN_FILE.parent.mkdir(parents=True, exist_ok=True)
    salt = secrets.token_hex(8)
    h = hashlib.sha256(f"{salt}:{new_pin}".encode("utf-8")).hexdigest()
    PIN_FILE.write_text(json.dumps({"salt": salt, "hash": h}, indent=2), encoding="utf-8")


def _active_window_title() -> str:
    if os.name != "nt":
        return ""
    try:
        hwnd = ctypes.windll.user32.GetForegroundWindow()
        length = ctypes.windll.user32.GetWindowTextLengthW(hwnd)
        if length <= 0:
            return ""
        buf = ctypes.create_unicode_buffer(length + 1)
        ctypes.windll.user32.GetWindowTextW(hwnd, buf, length + 1)
        return buf.value
    except Exception:
        return ""


def _tailscale_ip() -> str:
    ts = shutil.which("tailscale")
    if not ts:
        return ""
    try:
        res = subprocess.run(
            [ts, "ip", "-4"],
            capture_output=True,
            text=True,
            timeout=2,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        if res.returncode == 0:
            return (res.stdout or "").strip().splitlines()[0].strip()
    except Exception:
        pass
    return ""


def _collect_telemetry() -> dict[str, Any]:
    vm = psutil.virtual_memory()
    disk = psutil.disk_usage(str(Path.home()))
    bat = psutil.sensors_battery()
    return {
        "cpu_percent": psutil.cpu_percent(interval=None),
        "ram_percent": vm.percent,
        "ram_used_gb": round(vm.used / (1024 ** 3), 2),
        "ram_total_gb": round(vm.total / (1024 ** 3), 2),
        "disk_percent": disk.percent,
        "battery_percent": round(bat.percent, 1) if bat else None,
        "battery_plugged": bool(bat.power_plugged) if bat else None,
        "active_window": _active_window_title(),
        "uptime_minutes": int((time.time() - psutil.boot_time()) / 60),
    }


def _execute_input(payload: dict[str, Any]) -> dict[str, Any]:
    import pyautogui

    pyautogui.FAILSAFE = False
    kind = str(payload.get("kind") or "").strip().lower()

    if kind == "move_rel":
        dx = int(float(payload.get("dx", 0)))
        dy = int(float(payload.get("dy", 0)))
        pyautogui.moveRel(dx, dy, _pause=False)
        return {"ok": True}

    if kind == "move_abs":
        nx = max(0.0, min(1.0, float(payload.get("nx", 0.5))))
        ny = max(0.0, min(1.0, float(payload.get("ny", 0.5))))
        sw, sh = pyautogui.size()
        pyautogui.moveTo(int(nx * sw), int(ny * sh), _pause=False)
        return {"ok": True}

    if kind == "click":
        btn = str(payload.get("button") or "left").lower()
        if btn not in ("left", "right", "middle"):
            btn = "left"
        if payload.get("nx") is not None and payload.get("ny") is not None:
            nx = max(0.0, min(1.0, float(payload["nx"])))
            ny = max(0.0, min(1.0, float(payload["ny"])))
            sw, sh = pyautogui.size()
            pyautogui.moveTo(int(nx * sw), int(ny * sh), _pause=False)
        clicks = 2 if payload.get("double") else 1
        pyautogui.click(button=btn, clicks=clicks, _pause=False)
        return {"ok": True}

    if kind == "scroll":
        dy = int(float(payload.get("dy", 0)))
        pyautogui.scroll(dy, _pause=False)
        return {"ok": True}

    if kind == "type_text":
        text = str(payload.get("text") or "")
        if len(text) > 2000:
            return {"ok": False, "error": "Text too long (max 2000 chars)"}
        pyautogui.write(text, interval=0.01)
        return {"ok": True}

    if kind == "key_press":
        key = str(payload.get("key") or "").strip().lower()
        if not key:
            return {"ok": False, "error": "Missing key"}
        pyautogui.press(key, _pause=False)
        return {"ok": True}

    if kind == "hotkey":
        keys = [str(k).strip().lower() for k in (payload.get("keys") or []) if str(k).strip()]
        if not keys or len(keys) > 4:
            return {"ok": False, "error": "Provide 1-4 keys"}
        pyautogui.hotkey(*keys, _pause=False)
        return {"ok": True}

    if kind == "media":
        act = str(payload.get("action") or "").strip().lower()
        key_map = {
            "play_pause": "playpause",
            "next": "nexttrack",
            "prev": "prevtrack",
            "vol_up": "volumeup",
            "vol_down": "volumedown",
            "mute": "volumemute",
        }
        mapped = key_map.get(act)
        if not mapped:
            return {"ok": False, "error": f"Unknown media action '{act}'"}
        pyautogui.press(mapped, _pause=False)
        return {"ok": True}

    return {"ok": False, "error": f"Unknown input kind '{kind}'"}


def register_remote_routes(
    app: FastAPI,
    *,
    auth_fn: Callable[[Request], bool],
    valid_token_fn: Callable[[str], bool],
    who_fn: Callable[[Request], str],
    get_lan_ip_fn: Callable[[], str],
    get_port_fn: Callable[[], int],
    use_ssl_fn: Callable[[], bool],
    broadcast_fn: Callable[[dict], Any] | None = None,
) -> None:
    """Attach advanced remote control REST + WebSocket routes to FastAPI."""

    @app.get("/api/remote/info")
    async def remote_info(req: Request):
        if not auth_fn(req):
            return JSONResponse({"error": "Unauthorized"}, status_code=401)
        scheme = "https" if use_ssl_fn() else "http"
        port = get_port_fn()
        lan_ip = get_lan_ip_fn()
        ts_ip = await asyncio.get_running_loop().run_in_executor(None, _tailscale_ip)
        return JSONResponse({
            "lan_url": f"{scheme}://{lan_ip}:{port}",
            "tailscale_url": f"{scheme}://{ts_ip}:{port}" if ts_ip else None,
            "pin_enabled": _get_pin_hash() is not None,
            "capabilities": [
                "telemetry", "screen_stream", "mouse_keyboard",
                "media", "apps", "power", "clipboard", "file_browser",
            ],
        })

    @app.get("/api/remote/telemetry")
    async def remote_telemetry(req: Request):
        if not auth_fn(req):
            return JSONResponse({"error": "Unauthorized"}, status_code=401)
        data = await asyncio.get_running_loop().run_in_executor(None, _collect_telemetry)
        return JSONResponse(data)

    @app.get("/api/remote/screenshot")
    async def remote_screenshot(req: Request):
        if not auth_fn(req):
            return JSONResponse({"error": "Unauthorized"}, status_code=401)

        def _snap() -> bytes:
            import mss
            from PIL import Image
            with mss.mss() as sct:
                mon = sct.monitors[1] if len(sct.monitors) > 1 else sct.monitors[0]
                raw = sct.grab(mon)
                img = Image.frombytes("RGB", raw.size, raw.bgra, "raw", "BGRX")
                buf = io.BytesIO()
                img.save(buf, format="JPEG", quality=88)
                return buf.getvalue()

        from fastapi.responses import Response
        try:
            jpg = await asyncio.get_running_loop().run_in_executor(None, _snap)
            return Response(content=jpg, media_type="image/jpeg")
        except Exception as exc:
            return JSONResponse({"error": f"Screenshot unavailable: {exc}"}, status_code=503)

    @app.post("/api/remote/security")
    async def remote_security(req: Request):
        if not auth_fn(req):
            return JSONResponse({"error": "Unauthorized"}, status_code=401)
        body = await req.json()
        current_pin = str(body.get("current_pin") or "")
        new_pin = str(body.get("new_pin") or "").strip()
        if not _verify_pin(current_pin):
            _audit(who_fn(req), "set_pin", "wrong current pin", ok=False)
            return JSONResponse({"error": "Invalid current PIN"}, status_code=403)
        if not new_pin.isdigit() or not (4 <= len(new_pin) <= 8):
            return JSONResponse({"error": "PIN must be 4-8 digits"}, status_code=400)
        _set_pin(new_pin)
        _audit(who_fn(req), "set_pin", "updated", ok=True)
        return JSONResponse({"ok": True, "pin_enabled": True})

    @app.get("/api/remote/security/status")
    async def remote_security_status(req: Request):
        if not auth_fn(req):
            return JSONResponse({"error": "Unauthorized"}, status_code=401)
        from dashboard.laptop_security import get_security_posture
        data = await asyncio.get_running_loop().run_in_executor(
            None,
            lambda: get_security_posture(
                pin_enabled=_get_pin_hash() is not None,
                audit_log_path=AUDIT_LOG,
            ),
        )
        return JSONResponse(data)

    @app.post("/api/remote/security/location")
    async def remote_security_location(req: Request):
        if not auth_fn(req):
            return JSONResponse({"error": "Unauthorized"}, status_code=401)
        try:
            body = await req.json()
        except Exception:
            body = {}
        auto_enable = bool(body.get("auto_enable", True))
        from dashboard.laptop_security import get_live_location
        data = await asyncio.get_running_loop().run_in_executor(
            None, get_live_location, auto_enable
        )
        _audit(
            who_fn(req),
            "security:location",
            f"ok={data.get('ok')} src={data.get('source')} enabled={data.get('location_enabled')}",
            ok=bool(data.get("ok")),
        )
        return JSONResponse(data)

    @app.post("/api/remote/security/alarm")
    async def remote_security_alarm(req: Request):
        if not auth_fn(req):
            return JSONResponse({"error": "Unauthorized"}, status_code=401)
        body = await req.json()
        action = str(body.get("action") or "start").strip().lower()
        confirm = bool(body.get("confirm", False))
        who = who_fn(req)
        if action == "start":
            if not confirm:
                return JSONResponse({"error": "Alarm requires confirm=true"}, status_code=400)
            duration_sec = int(body.get("duration_sec") or 60)
            from dashboard.laptop_security import start_alarm
            res = await asyncio.get_running_loop().run_in_executor(
                None, start_alarm, duration_sec
            )
            _audit(who, "security:alarm_start", f"dur={res.get('duration_sec')}")
            return JSONResponse(res)
        if action == "stop":
            from dashboard.laptop_security import stop_alarm
            res = await asyncio.get_running_loop().run_in_executor(None, stop_alarm)
            _audit(who, "security:alarm_stop", f"was_active={res.get('was_active')}")
            return JSONResponse(res)
        return JSONResponse({"error": "action must be 'start' or 'stop'"}, status_code=400)

    @app.get("/api/remote/security/alerts")
    async def remote_security_alerts(req: Request, limit: int = 20):
        if not auth_fn(req):
            return JSONResponse({"error": "Unauthorized"}, status_code=401)
        from dashboard.laptop_security import list_security_alerts
        alerts = await asyncio.get_running_loop().run_in_executor(
            None, list_security_alerts, max(1, min(50, int(limit)))
        )
        return JSONResponse({"ok": True, "alerts": alerts})

    @app.get("/api/remote/security/alerts/photo")
    async def remote_security_alert_photo(req: Request, name: str = "", token: str = ""):
        hdr_tok = req.headers.get("authorization", "").removeprefix("Bearer ").strip()
        tok = hdr_tok or token.strip()
        if not (auth_fn(req) or valid_token_fn(tok)):
            return JSONResponse({"error": "Unauthorized"}, status_code=401)
        from dashboard.laptop_security import get_alert_photo_path
        p = get_alert_photo_path(name)
        if not p:
            return JSONResponse({"error": "Alert photo not found"}, status_code=404)
        return FileResponse(str(p), media_type="image/jpeg", filename=p.name)

    @app.get("/api/remote/security/alert-channels")
    async def remote_get_alert_channels(req: Request):
        if not auth_fn(req):
            return JSONResponse({"error": "Unauthorized"}, status_code=401)
        from dashboard.laptop_security import get_alert_config
        return JSONResponse({"ok": True, "config": get_alert_config(masked=True)})

    @app.post("/api/remote/security/alert-channels")
    async def remote_save_alert_channels(req: Request):
        if not auth_fn(req):
            return JSONResponse({"error": "Unauthorized"}, status_code=401)
        body = await req.json()
        from dashboard.laptop_security import save_alert_config
        cfg = await asyncio.get_running_loop().run_in_executor(None, save_alert_config, body)
        _audit(who_fn(req), "security:alert_channels", f"tg={cfg['telegram_configured']} wa={cfg['whatsapp_configured']}")
        return JSONResponse({"ok": True, "config": cfg})

    @app.post("/api/remote/security/intruder-test")
    async def remote_intruder_test(req: Request):
        if not auth_fn(req):
            return JSONResponse({"error": "Unauthorized"}, status_code=401)
        loop = asyncio.get_running_loop()

        def _thread_bcast(msg: dict) -> None:
            if broadcast_fn is not None:
                try:
                    asyncio.run_coroutine_threadsafe(broadcast_fn(msg), loop)
                except Exception:
                    pass

        from dashboard.laptop_security import trigger_intruder_alert
        rec = await loop.run_in_executor(
            None,
            lambda: trigger_intruder_alert(
                "Manual Security Test",
                who_fn(req),
                "Triggered from Mobile App",
                capture_photo=True,
                broadcast_fn=_thread_bcast,
            ),
        )
        _audit(who_fn(req), "security:intruder_test", f"id={rec.get('id')}")
        return JSONResponse({"ok": True, "alert": rec})

    @app.post("/api/remote/security/lost-mode")
    async def remote_lost_mode(req: Request):
        if not auth_fn(req):
            return JSONResponse({"error": "Unauthorized"}, status_code=401)
        body = await req.json()
        active = bool(body.get("active", True))
        who = who_fn(req)
        if active:
            msg = str(body.get("message") or "").strip()
            lock_now = bool(body.get("lock_now", True))
            from dashboard.laptop_security import activate_lost_mode
            res = await asyncio.get_running_loop().run_in_executor(
                None, activate_lost_mode, msg, lock_now
            )
            _audit(who, "security:lost_mode_on", f"locked={lock_now}")
            return JSONResponse(res)
        from dashboard.laptop_security import deactivate_lost_mode
        res = await asyncio.get_running_loop().run_in_executor(None, deactivate_lost_mode)
        _audit(who, "security:lost_mode_off")
        return JSONResponse(res)

    @app.get("/api/remote/cloud-relay")
    async def remote_get_cloud_relay(req: Request):
        if not auth_fn(req):
            return JSONResponse({"error": "Unauthorized"}, status_code=401)
        cfg_path = BASE_DIR / "config" / "cloud_relay.json"
        url = ""
        has_secret = False
        try:
            if cfg_path.exists():
                d = json.loads(cfg_path.read_text(encoding="utf-8-sig"))
                url = str(d.get("relay_url") or "")
                has_secret = bool(d.get("relay_secret"))
        except Exception:
            pass
        return JSONResponse({"ok": True, "relay_url": url, "configured": bool(url and has_secret)})

    @app.post("/api/remote/cloud-relay")
    async def remote_save_cloud_relay(req: Request):
        if not auth_fn(req):
            return JSONResponse({"error": "Unauthorized"}, status_code=401)
        body = await req.json()
        cfg_path = BASE_DIR / "config" / "cloud_relay.json"
        cur = {}
        try:
            if cfg_path.exists():
                cur = json.loads(cfg_path.read_text(encoding="utf-8"))
        except Exception:
            cur = {}
        url = str(body.get("relay_url") or cur.get("relay_url") or "").strip().rstrip("/")
        sec = str(body.get("relay_secret") or "").strip() or str(cur.get("relay_secret") or "").strip()
        cfg_path.parent.mkdir(parents=True, exist_ok=True)
        cfg_path.write_text(json.dumps({"relay_url": url, "relay_secret": sec}, indent=2), encoding="utf-8")
        _audit(who_fn(req), "cloud_relay:config", f"url={url}")
        return JSONResponse({"ok": True, "relay_url": url, "configured": bool(url and sec)})

    @app.get("/api/remote/security/wifi-guard")
    async def remote_get_wifi_guard(req: Request):
        if not auth_fn(req):
            return JSONResponse({"error": "Unauthorized"}, status_code=401)
        from dashboard.laptop_security import get_wifi_guard_config
        cfg = await asyncio.get_running_loop().run_in_executor(None, get_wifi_guard_config)
        return JSONResponse({"ok": True, **cfg})

    @app.post("/api/remote/security/wifi-guard")
    async def remote_save_wifi_guard(req: Request):
        if not auth_fn(req):
            return JSONResponse({"error": "Unauthorized"}, status_code=401)
        body = await req.json()
        from dashboard.laptop_security import save_wifi_guard_config
        cfg = await asyncio.get_running_loop().run_in_executor(None, save_wifi_guard_config, body)
        _audit(who_fn(req), "security:wifi_guard", f"enabled={cfg['wifi_guard_enabled']} trusted={len(cfg['trusted_ssids'])}")
        return JSONResponse({"ok": True, **cfg})

    @app.get("/api/remote/security/webcam")
    async def remote_security_webcam(req: Request):
        if not auth_fn(req):
            return JSONResponse({"error": "Unauthorized"}, status_code=401)
        from dashboard.laptop_security import capture_webcam_jpeg_bytes
        from fastapi.responses import Response
        jpg = await asyncio.get_running_loop().run_in_executor(None, capture_webcam_jpeg_bytes)
        if not jpg:
            return JSONResponse({"error": "Webcam unavailable"}, status_code=503)
        _audit(who_fn(req), "security:webcam_snap")
        return Response(content=jpg, media_type="image/jpeg")

    @app.get("/api/remote/smart-home")
    async def remote_smart_home_list(req: Request):
        if not auth_fn(req):
            return JSONResponse({"error": "Unauthorized"}, status_code=401)
        from plugins.smart_home import list_devices_public
        data = await asyncio.get_running_loop().run_in_executor(None, list_devices_public)
        return JSONResponse({"ok": True, **data})

    @app.post("/api/remote/smart-home")
    async def remote_smart_home_action(req: Request):
        if not auth_fn(req):
            return JSONResponse({"error": "Unauthorized"}, status_code=401)
        body = await req.json()
        action = str(body.get("action") or "").strip().lower()
        if action == "add_device":
            from plugins.smart_home import upsert_device
            try:
                res = await asyncio.get_running_loop().run_in_executor(None, upsert_device, body)
                _audit(who_fn(req), "smart_home:add", str(body.get("name") or body.get("alias") or ""))
                return JSONResponse({"ok": True, **res})
            except ValueError as exc:
                return JSONResponse({"error": str(exc)}, status_code=400)
        from plugins.smart_home import execute_smart_action
        res = await asyncio.get_running_loop().run_in_executor(
            None,
            execute_smart_action,
            action,
            str(body.get("device") or ""),
            str(body.get("value") or ""),
        )
        _audit(who_fn(req), f"smart_home:{action}", str(body.get("device") or ""), ok=bool(res.get("ok")))
        return JSONResponse(res, status_code=200 if res.get("ok") else 400)

    @app.post("/api/remote/input")
    async def remote_input(req: Request):
        if not auth_fn(req):
            return JSONResponse({"error": "Unauthorized"}, status_code=401)
        body = await req.json()
        res = await asyncio.get_running_loop().run_in_executor(None, _execute_input, body)
        status = 200 if res.get("ok") else 400
        return JSONResponse(res, status_code=status)

    @app.post("/api/remote/system")
    async def remote_system(req: Request):
        if not auth_fn(req):
            return JSONResponse({"error": "Unauthorized"}, status_code=401)
        body = await req.json()
        action = str(body.get("action") or "").strip().lower()
        pin = str(body.get("pin") or "")
        confirm = bool(body.get("confirm", False))
        who = who_fn(req)

        # Privileged actions require PIN (if set) + explicit confirm flag
        if action in ("sleep", "restart", "shutdown", "kill_process"):
            if not confirm:
                return JSONResponse({"error": f"'{action}' requires confirm=true"}, status_code=400)
            if not _verify_pin(pin):
                _audit(who, f"system:{action}", "invalid pin", ok=False)
                try:
                    from dashboard.laptop_security import record_failed_attempt
                    loop = asyncio.get_running_loop()
                    record_failed_attempt(
                        "security_pin",
                        who,
                        f"action={action}",
                        broadcast_fn=(
                            (lambda m: asyncio.run_coroutine_threadsafe(broadcast_fn(m), loop))
                            if broadcast_fn is not None
                            else None
                        ),
                    )
                except Exception:
                    pass
                return JSONResponse({"error": "Invalid security PIN"}, status_code=403)

        if action == "lock":
            if os.name == "nt":
                ctypes.windll.user32.LockWorkStation()
                _audit(who, "system:lock")
                return JSONResponse({"ok": True, "status": "locked"})
            return JSONResponse({"error": "Lock only supported on Windows"}, status_code=400)

        if action == "sleep":
            _audit(who, "system:sleep")
            if os.name == "nt":
                subprocess.Popen(["rundll32.exe", "powrprof.dll,SetSuspendState", "0,1,0"])
                return JSONResponse({"ok": True, "status": "sleeping"})
            return JSONResponse({"error": "Unsupported OS"}, status_code=400)

        if action == "restart":
            _audit(who, "system:restart")
            if os.name == "nt":
                subprocess.Popen(["shutdown", "/r", "/t", "5"])
                return JSONResponse({"ok": True, "status": "restarting_in_5s"})
            return JSONResponse({"error": "Unsupported OS"}, status_code=400)

        if action == "shutdown":
            _audit(who, "system:shutdown")
            if os.name == "nt":
                subprocess.Popen(["shutdown", "/s", "/t", "5"])
                return JSONResponse({"ok": True, "status": "shutting_down_in_5s"})
            return JSONResponse({"error": "Unsupported OS"}, status_code=400)

        if action == "set_volume":
            level = max(0, min(100, int(body.get("level") or 50)))
            def _set_vol() -> dict[str, Any]:
                if os.name != "nt":
                    return {"ok": False, "error": "Windows only"}
                try:
                    import comtypes
                    from pycaw.pycaw import AudioUtilities
                    comtypes.CoInitialize()
                    try:
                        ep = AudioUtilities.GetSpeakers().EndpointVolume
                        ep.SetMute(0 if level > 0 else 1, None)
                        ep.SetMasterVolumeLevelScalar(level / 100.0, None)
                    finally:
                        comtypes.CoUninitialize()
                    return {"ok": True, "level": level}
                except Exception as exc:
                    return {"ok": False, "error": str(exc)}
            res = await asyncio.get_running_loop().run_in_executor(None, _set_vol)
            return JSONResponse(res, status_code=200 if res.get("ok") else 400)

        if action == "set_brightness":
            level = max(0, min(100, int(body.get("level") or 50)))
            def _set_bright() -> dict[str, Any]:
                if os.name != "nt":
                    return {"ok": False, "error": "Windows only"}
                try:
                    ps = (
                        f"(Get-WmiObject -Namespace root/WMI -Class WmiMonitorBrightnessMethods)"
                        f".WmiSetBrightness(1,{level})"
                    )
                    subprocess.run(
                        ["powershell", "-NoProfile", "-Command", ps],
                        capture_output=True,
                        timeout=4,
                        creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
                    )
                    return {"ok": True, "level": level}
                except Exception as exc:
                    return {"ok": False, "error": str(exc)}
            res = await asyncio.get_running_loop().run_in_executor(None, _set_bright)
            return JSONResponse(res, status_code=200 if res.get("ok") else 400)

        if action == "apps_list":
            procs = []
            for p in psutil.process_iter(["pid", "name", "memory_percent"]):
                try:
                    info = p.info
                    if info["name"] and (info["memory_percent"] or 0) > 0.2:
                        procs.append({
                            "pid": info["pid"],
                            "name": info["name"],
                            "mem_pct": round(info["memory_percent"] or 0, 2),
                        })
                except Exception:
                    pass
            procs.sort(key=lambda x: x["mem_pct"], reverse=True)
            return JSONResponse({"processes": procs[:30]})

        if action == "kill_process":
            pid = int(body.get("pid") or 0)
            if pid <= 4 or pid == os.getpid():
                return JSONResponse({"error": "Refusing to terminate protected PID"}, status_code=400)
            try:
                psutil.Process(pid).terminate()
                _audit(who, "system:kill_process", f"pid={pid}")
                return JSONResponse({"ok": True, "pid": pid})
            except Exception as exc:
                return JSONResponse({"error": str(exc)}, status_code=400)

        if action == "open_app":
            app_name = str(body.get("app_name") or "").strip()
            if not app_name:
                return JSONResponse({"error": "Missing app_name"}, status_code=400)
            from actions.open_app import open_app
            res = await asyncio.get_running_loop().run_in_executor(
                None, open_app, {"app_name": app_name}
            )
            _audit(who, "system:open_app", f"app={app_name}")
            return JSONResponse({"ok": True, "result": res})

        if action == "clipboard_get":
            import pyperclip
            return JSONResponse({"text": pyperclip.paste()})

        if action == "clipboard_set":
            import pyperclip
            txt = str(body.get("text") or "")
            pyperclip.copy(txt)
            _audit(who, "system:clipboard_set", f"len={len(txt)}")
            return JSONResponse({"ok": True})

        return JSONResponse({"error": f"Unknown system action '{action}'"}, status_code=400)

    @app.get("/api/remote/browse")
    async def remote_browse(req: Request, path: str = ""):
        if not auth_fn(req):
            return JSONResponse({"error": "Unauthorized"}, status_code=401)
        target = Path(path) if path.strip() else Path.home()
        if not _is_safe_path(target) or not target.exists() or not target.is_dir():
            return JSONResponse({"error": "Access denied or folder not found"}, status_code=403)
        items = []
        try:
            for entry in sorted(target.iterdir(), key=lambda e: (not e.is_dir(), e.name.lower()))[:150]:
                if not _is_safe_path(entry):
                    continue
                try:
                    st = entry.stat()
                    items.append({
                        "name": entry.name,
                        "path": str(entry),
                        "is_dir": entry.is_dir(),
                        "size": st.st_size if entry.is_file() else 0,
                    })
                except Exception:
                    pass
        except Exception as exc:
            return JSONResponse({"error": str(exc)}, status_code=500)
        parent = str(target.parent) if _is_safe_path(target.parent) and target.parent != target else None
        return JSONResponse({"cwd": str(target), "parent": parent, "items": items})

    @app.get("/api/remote/download")
    async def remote_download(path: str, token: str = ""):
        if not valid_token_fn(token.strip()):
            return JSONResponse({"error": "Unauthorized"}, status_code=401)
        target = Path(path)
        if not _is_safe_path(target) or not target.exists() or not target.is_file():
            return JSONResponse({"error": "Access denied or file not found"}, status_code=403)
        if target.stat().st_size > 100 * 1024 * 1024:
            return JSONResponse({"error": "File exceeds 100 MB remote download limit"}, status_code=413)
        return FileResponse(str(target), filename=target.name)

    @app.post("/api/remote/build")
    async def remote_build(req: Request):
        if not auth_fn(req):
            return JSONResponse({"error": "Unauthorized"}, status_code=401)
        body = await req.json()
        action = str(body.get("action") or "add_feature").strip().lower()
        if action not in ("add_feature", "build_project"):
            return JSONResponse({"error": "action must be add_feature or build_project"}, status_code=400)
        instruction = str(body.get("instruction") or "").strip()
        if not instruction:
            return JSONResponse({"error": "instruction is required"}, status_code=400)

        pin = str(body.get("pin") or "")
        confirm = bool(body.get("confirm", False))
        who = who_fn(req)
        if not confirm:
            return JSONResponse({"error": "Remote build requires confirm=true"}, status_code=400)
        if not _verify_pin(pin):
            _audit(who, "remote:build", "invalid pin", ok=False)
            return JSONResponse({"error": "Invalid security PIN"}, status_code=403)

        loop = asyncio.get_running_loop()

        def _thread_broadcast(msg: dict) -> None:
            if broadcast_fn is not None:
                try:
                    asyncio.run_coroutine_threadsafe(broadcast_fn(msg), loop)
                except Exception:
                    pass

        from plugins.agy_autopilot import start_autopilot_job
        try:
            job = start_autopilot_job(
                action=action,
                instruction=instruction,
                project_path=str(body.get("project_path") or ""),
                project_name=str(body.get("project_name") or ""),
                push_to_github=bool(body.get("push_to_github", False)),
                confirm=True,
                broadcast_fn=_thread_broadcast,
            )
        except ValueError as exc:
            _audit(who, "remote:build", f"blocked: {exc}", ok=False)
            return JSONResponse({"error": str(exc)}, status_code=400)

        _audit(who, "remote:build", f"job={job['job_id']} ws={job['workspace']} push={job['push_to_github']}")
        return JSONResponse({"ok": True, "job_id": job["job_id"], "status": job["status"], "workspace": job["workspace"]})

    @app.get("/api/remote/builds")
    async def remote_builds_list(req: Request):
        if not auth_fn(req):
            return JSONResponse({"error": "Unauthorized"}, status_code=401)
        from plugins.agy_autopilot import list_jobs
        return JSONResponse({"jobs": list_jobs(20)})

    @app.post("/api/remote/build/{job_id}/edit")
    async def remote_build_edit(req: Request, job_id: str):
        if not auth_fn(req):
            return JSONResponse({"error": "Unauthorized"}, status_code=401)
        body = await req.json()
        pin = str(body.get("pin") or "")
        confirm = bool(body.get("confirm", False))
        who = who_fn(req)
        if not confirm:
            return JSONResponse({"error": "Edit requires confirm=true"}, status_code=400)
        if not _verify_pin(pin):
            _audit(who, "remote:build_edit", "invalid pin", ok=False)
            return JSONResponse({"error": "Invalid security PIN"}, status_code=403)

        loop = asyncio.get_running_loop()

        def _thread_broadcast(msg: dict) -> None:
            if broadcast_fn is not None:
                try:
                    asyncio.run_coroutine_threadsafe(broadcast_fn(msg), loop)
                except Exception:
                    pass

        from plugins.agy_autopilot import update_job
        try:
            job = update_job(
                job_id,
                instruction=body.get("instruction"),
                project_path=body.get("project_path"),
                push_to_github=body.get("push_to_github"),
                rerun=bool(body.get("rerun", False)),
                broadcast_fn=_thread_broadcast,
            )
            _audit(who, "remote:build_edit", f"job={job_id} rerun={bool(body.get('rerun', False))}")
            return JSONResponse({"ok": True, "job": job})
        except ValueError as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)

    @app.get("/api/remote/build/{job_id}")
    async def remote_build_status(req: Request, job_id: str):
        if not auth_fn(req):
            return JSONResponse({"error": "Unauthorized"}, status_code=401)
        from plugins.agy_autopilot import get_job
        job = get_job(job_id)
        if not job:
            return JSONResponse({"error": "Job not found"}, status_code=404)
        return JSONResponse(job)

    _chat_cache: dict[str, Any] = {"actions": None, "plugins": None, "decls": None}

    def _run_remote_chat_turn(user_text: str) -> dict[str, Any]:
        from core.action_loader import discover_actions
        from core.plugin_loader import discover_plugins
        from core.tasks.brain import ask

        if _chat_cache["decls"] is None:
            acts = discover_actions(BASE_DIR / "actions")
            plugs = discover_plugins(BASE_DIR / "plugins", set(acts._actions.keys()))
            _chat_cache["actions"] = acts
            _chat_cache["plugins"] = plugs
            _chat_cache["decls"] = acts.get_tool_declarations() + plugs.get_tool_declarations()

        acts = _chat_cache["actions"]
        plugs = _chat_cache["plugins"]
        decls = _chat_cache["decls"]

        system = (
            "You are JARVIS, a personal AI assistant running on the user's Windows laptop, "
            "responding directly to the user on their mobile phone. "
            "Execute any requested laptop action using your tools immediately, then give a concise, "
            "natural spoken-style reply (in the same language the user used). "
            "For web tasks (opening a site, searching Flipkart/Amazon/YouTube, checking prices or pages), "
            "prefer browser_control with action='browse_task' so results are verified from the live page. "
            "To open a product and read its customer reviews, use browser_control with action='extract_reviews'."
        )
        try:
            from core.friday_intelligence import (
                extract_and_save_events,
                get_brain_context_block,
                is_user_correction,
                on_tool_failure,
                record_lesson,
            )
            if is_user_correction(user_text):
                record_lesson("user_correction", f"User corrected: {user_text[:200]}", source="correction")
            ev = extract_and_save_events(user_text)
            if ev and ev.get("conflicts"):
                c_list = ", ".join(f"{c['title']} ({c['start']})" for c in ev["conflicts"])
                system += f"\n\n[SCHEDULE CONFLICT DETECTED]: Mention this overlap to the user: {c_list}"
            ctx_block = get_brain_context_block()
            if ctx_block:
                system += "\n\n" + ctx_block
        except Exception:
            on_tool_failure = None  # type: ignore[assignment]
        turns: list[dict[str, Any]] = [{"role": "user", "text": user_text}]
        tools_used: list[str] = []

        for _ in range(4):
            ans = ask(system, turns, decls)
            calls = ans.get("calls") or []
            if not calls:
                return {"ok": True, "reply": ans.get("text") or "Done.", "tools_used": tools_used}

            turns.append({"role": "model", "text": ans.get("text") or "", "calls": calls})
            results = []
            for c in calls:
                cname = c["name"]
                cargs = c.get("args") or {}
                tools_used.append(cname)
                if acts.has(cname):
                    out = acts.run(cname, cargs)
                elif plugs.has(cname):
                    out = plugs.run(cname, cargs)
                else:
                    out = f"Unknown tool '{cname}'"
                out_str = str(out)
                if on_tool_failure is not None and ("error" in out_str.lower() or out_str.startswith("Unknown tool")):
                    try:
                        on_tool_failure(cname, out_str)
                    except Exception:
                        pass
                results.append({"id": c["id"], "name": cname, "result": out_str})
            turns.append({"role": "tool", "results": results})

        final = ask(system, turns, None)
        return {"ok": True, "reply": final.get("text") or "Completed.", "tools_used": tools_used}

    @app.post("/api/remote/chat")
    async def remote_chat(req: Request):
        if not auth_fn(req):
            return JSONResponse({"error": "Unauthorized"}, status_code=401)
        body = await req.json()
        text = str(body.get("text") or "").strip()
        if not text:
            return JSONResponse({"error": "text is required"}, status_code=400)
        loop = asyncio.get_running_loop()
        if broadcast_fn is not None:
            try:
                await broadcast_fn({"type": "log", "speaker": "user", "text": text})
            except Exception:
                pass
        try:
            res = await loop.run_in_executor(None, _run_remote_chat_turn, text)
        except Exception as exc:
            return JSONResponse({"ok": False, "error": str(exc)}, status_code=500)
        if broadcast_fn is not None and res.get("reply"):
            try:
                await broadcast_fn({"type": "log", "speaker": "jarvis", "text": res["reply"]})
            except Exception:
                pass
        return JSONResponse(res)

    @app.get("/api/remote/brain")
    async def remote_brain_status(req: Request):
        if not auth_fn(req):
            return JSONResponse({"error": "Unauthorized"}, status_code=401)
        from core.friday_intelligence import get_relevant_lessons, get_upcoming_itinerary
        events = await asyncio.get_running_loop().run_in_executor(None, get_upcoming_itinerary, 72)
        lessons = await asyncio.get_running_loop().run_in_executor(None, get_relevant_lessons, 10)
        return JSONResponse({"ok": True, "events": events, "lessons": lessons})

    @app.get("/api/remote/mode")
    async def remote_mode_get(req: Request):
        if not auth_fn(req):
            return JSONResponse({"error": "Unauthorized"}, status_code=401)
        from core.jarvis_extras import get_assistant_mode
        data = await asyncio.get_running_loop().run_in_executor(None, get_assistant_mode)
        return JSONResponse({"ok": True, **data})

    @app.post("/api/remote/mode")
    async def remote_mode_set(req: Request):
        if not auth_fn(req):
            return JSONResponse({"error": "Unauthorized"}, status_code=401)
        body = await req.json()
        mode = str(body.get("mode") or "").strip().lower()
        apply_volume = bool(body.get("apply_volume", True))
        from core.jarvis_extras import set_assistant_mode
        try:
            res = await asyncio.get_running_loop().run_in_executor(
                None, set_assistant_mode, mode, apply_volume
            )
            _audit(who_fn(req), "mode:set", mode)
            return JSONResponse(res)
        except ValueError as exc:
            return JSONResponse({"error": str(exc)}, status_code=400)

    @app.post("/api/webhooks/trigger")
    async def inbound_webhook_trigger(req: Request):
        from core.jarvis_extras import verify_inbound_webhook_secret
        secret = req.headers.get("X-Webhook-Secret") or ""
        if not (auth_fn(req) or verify_inbound_webhook_secret(secret)):
            return JSONResponse({"error": "Unauthorized"}, status_code=401)
        body = await req.json()
        command = str(body.get("command") or "").strip()
        if not command:
            return JSONResponse({"error": "Missing 'command' field"}, status_code=400)
        res = await asyncio.get_running_loop().run_in_executor(None, _run_remote_chat_turn, command)
        _audit("webhook", "webhook:trigger", command[:80], ok=bool(res.get("ok")))
        return JSONResponse(res)

    @app.get("/api/remote/autonomous")
    async def remote_autonomous_list(req: Request):
        if not auth_fn(req):
            return JSONResponse({"error": "Unauthorized"}, status_code=401)
        from core.autonomous_agent import get_global_queue
        tasks = get_global_queue().list_tasks()
        return JSONResponse({"ok": True, "tasks": tasks})

    @app.post("/api/remote/autonomous")
    async def remote_autonomous_action(req: Request):
        if not auth_fn(req):
            return JSONResponse({"error": "Unauthorized"}, status_code=401)
        body = await req.json()
        action = str(body.get("action") or "submit").strip().lower()
        from core.autonomous_agent import TaskPriority, get_global_queue
        q = get_global_queue()
        if action == "cancel":
            tid = str(body.get("task_id") or "").strip()
            ok = q.cancel(tid)
            _audit(who_fn(req), "autonomous:cancel", tid, ok=ok)
            return JSONResponse({"ok": ok, "task_id": tid})
        goal = str(body.get("goal") or "").strip()
        if not goal:
            return JSONResponse({"error": "Missing 'goal' field"}, status_code=400)
        p_raw = str(body.get("priority") or "normal").strip().lower()
        prio = TaskPriority.HIGH if p_raw == "high" else (TaskPriority.LOW if p_raw == "low" else TaskPriority.NORMAL)
        task = q.submit(goal, priority=prio)
        _audit(who_fn(req), "autonomous:submit", goal[:80])
        return JSONResponse({"ok": True, "task": task.to_dict()})

    @app.get("/api/remote/agentic")
    async def remote_agentic_list(req: Request):
        if not auth_fn(req):
            return JSONResponse({"error": "Unauthorized"}, status_code=401)
        from core.agentic_brain import list_agentic_runs
        return JSONResponse({"ok": True, "runs": list_agentic_runs()})

    @app.post("/api/remote/agentic")
    async def remote_agentic_run(req: Request):
        if not auth_fn(req):
            return JSONResponse({"error": "Unauthorized"}, status_code=401)
        body = await req.json()
        goal = str(body.get("goal") or "").strip()
        if not goal:
            return JSONResponse({"error": "Missing 'goal' field"}, status_code=400)
        from core.agentic_brain import launch_agentic_background, run_agentic_task
        if body.get("background", True):
            res = launch_agentic_background(goal)
            _audit(who_fn(req), "agentic:background", goal[:80])
            return JSONResponse(res)
        res = await asyncio.get_running_loop().run_in_executor(None, run_agentic_task, goal)
        _audit(who_fn(req), "agentic:run", goal[:80])
        return JSONResponse({"ok": res.get("status") == "completed", **res})

    def _read_apk_metadata() -> tuple[int, str]:
        meta_path = _resolve_apk_file(APK_META_PATH, _LEGACY_APK_DIR / "output-metadata.json")
        try:
            if meta_path.exists():
                meta = json.loads(meta_path.read_text(encoding="utf-8"))
                elements = meta.get("elements") or []
                if elements and isinstance(elements, list):
                    el = elements[0]
                    return int(el.get("versionCode") or 1), str(el.get("versionName") or "1.0.0")
        except Exception:
            pass
        return 1, "1.0.0"

    def _read_release_notes() -> list[str]:
        notes_path = _resolve_apk_file(RELEASE_NOTES_PATH, BASE_DIR / "mobile_app" / "release_notes.json")
        try:
            if notes_path.exists():
                data = json.loads(notes_path.read_text(encoding="utf-8"))
                notes = data.get("notes")
                if isinstance(notes, list):
                    return [str(n) for n in notes if str(n).strip()]
        except Exception:
            pass
        return [
            "Dedicated Google Material 3 Updates screen with live SHA-256 verification",
            "Find My Laptop: auto-enable location, live GPS/Wi-Fi/IP coordinates & Google Maps",
            "Remote Emergency Alarm: unmutes and rings loud siren from mobile",
            "Security Posture & Remote Audit Log viewer",
        ]

    def _apk_info() -> dict[str, Any]:
        apk_path = _resolve_apk_file(APK_PATH, _LEGACY_APK_DIR / "app-debug.apk")
        meta_path = _resolve_apk_file(APK_META_PATH, _LEGACY_APK_DIR / "output-metadata.json")
        notes_path = _resolve_apk_file(RELEASE_NOTES_PATH, BASE_DIR / "mobile_app" / "release_notes.json")
        if not apk_path.exists() or not apk_path.is_file():
            return {"available": False, "server_time_ms": int(time.time() * 1000)}
        st = apk_path.stat()
        meta_mtime = meta_path.stat().st_mtime if meta_path.exists() else 0.0
        notes_mtime = notes_path.stat().st_mtime if notes_path.exists() else 0.0
        sig = (str(apk_path), st.st_mtime, st.st_size, meta_mtime, notes_mtime)
        if _APK_CACHE["sig"] != sig or _APK_CACHE["info"] is None:
            h = hashlib.sha256()
            with open(apk_path, "rb") as f:
                while True:
                    chunk = f.read(65536)
                    if not chunk:
                        break
                    h.update(chunk)
            ver_code, ver_name = _read_apk_metadata()
            _APK_CACHE["sig"] = sig
            _APK_CACHE["info"] = {
                "available": True,
                "sha256": h.hexdigest(),
                "size": st.st_size,
                "mtime_ms": int(st.st_mtime * 1000),
                "version_code": ver_code,
                "version_name": ver_name,
                "release_notes": _read_release_notes(),
                "download_url": "/api/remote/app-apk",
            }
        out = dict(_APK_CACHE["info"])
        out["server_time_ms"] = int(time.time() * 1000)
        return out

    @app.get("/api/remote/app-version")
    async def remote_app_version(req: Request):
        if not auth_fn(req):
            return JSONResponse({"error": "Unauthorized"}, status_code=401)
        info = await asyncio.get_running_loop().run_in_executor(None, _apk_info)
        return JSONResponse(info)

    @app.get("/api/remote/updates/status")
    async def remote_updates_status(req: Request):
        if not auth_fn(req):
            return JSONResponse({"error": "Unauthorized"}, status_code=401)
        apk = await asyncio.get_running_loop().run_in_executor(None, _apk_info)
        return JSONResponse({
            "ok": True,
            "mobile_app": apk,
            "laptop_core": {
                "online": True,
                "security_pin_enabled": _get_pin_hash() is not None,
                "server_time_ms": int(time.time() * 1000),
            },
        })

    @app.get("/api/remote/app-apk")
    async def remote_app_apk(req: Request, token: str = ""):
        hdr_tok = req.headers.get("authorization", "").removeprefix("Bearer ").strip()
        tok = hdr_tok or token.strip()
        if not (auth_fn(req) or valid_token_fn(tok)):
            return JSONResponse({"error": "Unauthorized"}, status_code=401)
        apk_path = _resolve_apk_file(APK_PATH, _LEGACY_APK_DIR / "app-debug.apk")
        if not apk_path.exists() or not apk_path.is_file():
            return JSONResponse({"error": "APK not built yet"}, status_code=404)
        return FileResponse(
            str(apk_path),
            media_type="application/vnd.android.package-archive",
            filename="JarvisAI-Update.apk",
        )

    @app.websocket("/ws/screen")
    async def ws_screen(websocket: WebSocket, token: str = ""):
        if not valid_token_fn(token.strip()):
            await websocket.close(code=4001)
            return
        await websocket.accept()
        state = {"fps": 4.0, "quality": 50, "max_w": 1024, "paused": False}

        async def _recv_settings():
            try:
                while True:
                    msg = await websocket.receive_json()
                    if "fps" in msg:
                        state["fps"] = max(1.0, min(15.0, float(msg["fps"])))
                    if "quality" in msg:
                        state["quality"] = max(20, min(90, int(msg["quality"])))
                    if "max_w" in msg:
                        state["max_w"] = max(480, min(1920, int(msg["max_w"])))
                    if "paused" in msg:
                        state["paused"] = bool(msg["paused"])
            except Exception:
                pass

        recv_task = asyncio.create_task(_recv_settings())
        loop = asyncio.get_running_loop()

        def _grab_jpeg() -> bytes:
            import mss
            from PIL import Image

            with mss.mss() as sct:
                mon = sct.monitors[1] if len(sct.monitors) > 1 else sct.monitors[0]
                raw = sct.grab(mon)
                img = Image.frombytes("RGB", raw.size, raw.rgb)
                if img.width > state["max_w"]:
                    ratio = state["max_w"] / float(img.width)
                    img = img.resize((state["max_w"], int(img.height * ratio)), Image.Resampling.BILINEAR)
                buf = io.BytesIO()
                img.save(buf, format="JPEG", quality=state["quality"], optimize=False)
                return buf.getvalue()

        try:
            while True:
                if not state["paused"]:
                    frame = await loop.run_in_executor(None, _grab_jpeg)
                    await websocket.send_bytes(frame)
                await asyncio.sleep(1.0 / state["fps"])
        except WebSocketDisconnect:
            pass
        except Exception:
            pass
        finally:
            recv_task.cancel()

    @app.websocket("/ws/control")
    async def ws_control(websocket: WebSocket, token: str = ""):
        if not valid_token_fn(token.strip()):
            await websocket.close(code=4001)
            return
        await websocket.accept()
        loop = asyncio.get_running_loop()
        try:
            while True:
                payload = await websocket.receive_json()
                res = await loop.run_in_executor(None, _execute_input, payload)
                await websocket.send_json(res)
        except WebSocketDisconnect:
            pass
        except Exception:
            pass
