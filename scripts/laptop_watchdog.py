"""
scripts/laptop_watchdog.py — Lightweight Windows Background Watchdog for JARVIS.

Runs at Windows logon/startup (independently of main.py):
  - Connects outbound to your Render Cloud Relay (/ws/laptop) as soon as internet is available
  - Sends an instant "laptop_online" signal + Wi-Fi/location context
  - Drains and executes any commands queued while the laptop was offline
  - Can launch JARVIS (main.py) automatically when triggered from Mobile ("START_JARVIS")
"""
from __future__ import annotations

import asyncio
import ctypes
import json
import os
import socket
import subprocess
import sys
import time
from pathlib import Path
from typing import Any

import httpx
import psutil

BASE_DIR = Path(__file__).resolve().parent.parent
if str(BASE_DIR) not in sys.path:
    sys.path.insert(0, str(BASE_DIR))

CONFIG_PATH = BASE_DIR / "config" / "cloud_relay.json"


def load_relay_config() -> dict[str, str]:
    try:
        if CONFIG_PATH.exists():
            data = json.loads(CONFIG_PATH.read_text(encoding="utf-8-sig"))
            if isinstance(data, dict):
                return {
                    "relay_url": str(data.get("relay_url") or "").strip().rstrip("/"),
                    "relay_secret": str(data.get("relay_secret") or "").strip(),
                }
    except Exception:
        pass
    return {
        "relay_url": os.environ.get("JARVIS_RELAY_URL", "").strip().rstrip("/"),
        "relay_secret": os.environ.get("JARVIS_RELAY_SECRET", "").strip(),
    }


def _jarvis_processes() -> list[tuple[psutil.Process, bool]]:
    """Return list of (Process, is_stealth) for running main.py instances."""
    found: list[tuple[psutil.Process, bool]] = []
    for p in psutil.process_iter(["pid", "name", "cmdline"]):
        try:
            if p.info.get("pid") == os.getpid():
                continue
            args = [str(a).lower() for a in (p.info.get("cmdline") or [])]
            if any(a == "main.py" or a.endswith("\\main.py") or a.endswith("/main.py") for a in args):
                found.append((p, "--stealth" in args or "--headless" in args))
        except Exception:
            continue
    return found


def is_jarvis_running() -> bool:
    """Return True if a Python process is currently running JARVIS main.py."""
    return len(_jarvis_processes()) > 0


def start_jarvis_process(mode: str = "stealth") -> dict[str, Any]:
    """Launch JARVIS (main.py) in 'stealth' (hidden) or 'visible' (show HUD) mode."""
    clean_mode = "visible" if str(mode).strip().lower() == "visible" else "stealth"
    want_stealth = clean_mode == "stealth"
    running = _jarvis_processes()
    if running:
        if all(st == want_stealth for _, st in running):
            return {"ok": True, "already_running": True, "mode": clean_mode, "message": "JARVIS is already running."}
        # Switch mode: terminate existing main.py cleanly before relaunching
        for proc, _ in running:
            try:
                proc.terminate()
            except Exception:
                pass
        for proc, _ in running:
            try:
                proc.wait(timeout=3)
            except Exception:
                try:
                    proc.kill()
                except Exception:
                    pass
        time.sleep(0.6)

    venv_pyw = BASE_DIR / ".venv" / "Scripts" / "pythonw.exe"
    venv_py = BASE_DIR / ".venv" / "Scripts" / "python.exe"
    py_exe = str(venv_pyw if venv_pyw.exists() else (venv_py if venv_py.exists() else Path(sys.executable)))
    log_path = BASE_DIR / "reports" / "jarvis_watchdog_launch.log"
    log_path.parent.mkdir(parents=True, exist_ok=True)
    log_fh = open(log_path, "a", encoding="utf-8")
    flags = getattr(subprocess, "CREATE_NO_WINDOW", 0) | getattr(subprocess, "DETACHED_PROCESS", 0)
    args = [py_exe, str(BASE_DIR / "main.py")]
    if want_stealth:
        args.append("--stealth")
    proc = subprocess.Popen(
        args,
        cwd=str(BASE_DIR),
        stdin=subprocess.DEVNULL,
        stdout=log_fh,
        stderr=log_fh,
        creationflags=flags,
    )
    return {"ok": True, "started": True, "pid": proc.pid, "mode": clean_mode}


def execute_relay_command(cmd: dict[str, Any]) -> tuple[bool, Any]:
    """Execute one command received from the Render Cloud Relay."""
    kind = str(cmd.get("kind") or "").strip().upper()
    payload = cmd.get("payload") or {}

    try:
        if kind == "PING":
            return True, {"pong": True, "jarvis_running": is_jarvis_running(), "ts": time.time()}

        if kind == "PAIR_DEVICE":
            import hashlib
            import secrets
            dev_tok = secrets.token_urlsafe(32)
            sess_key = secrets.token_hex(4).upper()
            td_path = BASE_DIR / "config" / "trusted_devices.json"
            td_data: dict[str, Any] = {}
            try:
                if td_path.exists():
                    td_data = json.loads(td_path.read_text(encoding="utf-8-sig"))
                    if not isinstance(td_data, dict):
                        td_data = {}
            except Exception:
                td_data = {}
            h = hashlib.sha256(dev_tok.encode("utf-8")).hexdigest()
            td_data[h] = {"session_key": sess_key, "created_at": time.time()}
            td_path.parent.mkdir(parents=True, exist_ok=True)
            td_path.write_text(json.dumps(td_data, indent=2), encoding="utf-8")

            lan_url = ""
            try:
                from dashboard.server import _local_ip, DashboardServer, PORT, SECURE_PORT
                ip = _local_ip()
                if ip and not ip.startswith("127."):
                    if DashboardServer._ssl_enabled():
                        lan_url = f"https://{ip}:{SECURE_PORT}"
                    else:
                        lan_url = f"http://{ip}:{PORT}"
            except Exception:
                pass
            return True, {"device_token": dev_tok, "lan_url": lan_url}

        if kind == "REMOTE_INPUT":
            from dashboard.remote_control import _execute_input
            res = _execute_input(payload)
            return bool(res.get("ok")), res

        if kind == "START_JARVIS":
            mode = str(payload.get("mode") or "stealth").strip().lower()
            return True, start_jarvis_process(mode=mode)

        if kind == "FIND_LOCATION":
            from dashboard.laptop_security import get_live_location
            return True, get_live_location(auto_enable=True)

        if kind == "RING_ALARM":
            from dashboard.laptop_security import start_alarm
            dur = int(payload.get("duration_sec") or 60)
            return True, start_alarm(duration_sec=dur)

        if kind == "STOP_ALARM":
            from dashboard.laptop_security import stop_alarm
            return True, stop_alarm()

        if kind == "LOCK_LAPTOP":
            if os.name == "nt":
                ctypes.windll.user32.LockWorkStation()
                return True, {"locked": True}
            return False, {"error": "Lock only supported on Windows"}

        if kind == "LOST_MODE_ON":
            from dashboard.laptop_security import activate_lost_mode
            msg = str(payload.get("message") or "")
            return True, activate_lost_mode(message=msg, lock_now=True)

        if kind == "LOST_MODE_OFF":
            from dashboard.laptop_security import deactivate_lost_mode
            return True, deactivate_lost_mode()

        if kind == "INTRUDER_TEST":
            from dashboard.laptop_security import trigger_intruder_alert
            return True, trigger_intruder_alert("Remote Watchdog Alert", "cloud_relay", "", capture_photo=True)

        if kind == "WEBCAM_SNAP":
            import base64
            from dashboard.laptop_security import capture_webcam_jpeg_bytes
            jpg = capture_webcam_jpeg_bytes()
            if not jpg:
                return False, {"error": "Webcam unavailable"}
            return True, {"image_b64": base64.b64encode(jpg).decode("ascii")}

        if kind == "SCREENSHOT":
            import base64
            import io as _io
            import mss
            from PIL import Image
            with mss.mss() as sct:
                mon = sct.monitors[1] if len(sct.monitors) > 1 else sct.monitors[0]
                raw = sct.grab(mon)
                img = Image.frombytes("RGB", raw.size, raw.bgra, "raw", "BGRX")
                buf = _io.BytesIO()
                img.save(buf, format="JPEG", quality=80)
                return True, {"image_b64": base64.b64encode(buf.getvalue()).decode("ascii")}

        if kind == "SMART_HOME":
            from plugins.smart_home import execute_smart_action
            res = execute_smart_action(
                str(payload.get("action") or "list"),
                str(payload.get("device") or ""),
                str(payload.get("value") or ""),
            )
            return bool(res.get("ok")), res

        if kind == "JARVIS_CHAT":
            text = str(payload.get("text") or "").strip()
            if not text:
                return False, {"error": "text is required"}
            from core.action_loader import discover_actions
            from core.plugin_loader import discover_plugins
            from core.tasks.brain import ask
            acts = discover_actions(BASE_DIR / "actions")
            plugs = discover_plugins(BASE_DIR / "plugins", set(acts._actions.keys()))
            decls = acts.get_tool_declarations() + plugs.get_tool_declarations()
            ans = ask("You are JARVIS executing a queued mobile command on Windows.", [{"role": "user", "text": text}], decls)
            return True, {"reply": ans.get("text") or "Done."}

        return False, {"error": f"Unknown command kind: {kind}"}
    except Exception as exc:
        return False, {"error": str(exc)}


def _build_heartbeat_payload(include_location: bool = False) -> dict[str, Any]:
    from dashboard.laptop_security import get_wifi_info
    wifi = get_wifi_info()
    lan_url = ""
    try:
        from dashboard.server import _local_ip, DashboardServer, PORT, SECURE_PORT
        ip = _local_ip()
        if ip and not ip.startswith("127."):
            if DashboardServer._ssl_enabled():
                lan_url = f"https://{ip}:{SECURE_PORT}"
            else:
                lan_url = f"http://{ip}:{PORT}"
    except Exception:
        pass
    telemetry: dict[str, Any] = {}
    try:
        from dashboard.remote_control import _collect_telemetry
        telemetry = _collect_telemetry()
    except Exception:
        pass
    hb: dict[str, Any] = {
        "type": "heartbeat",
        "jarvis_running": is_jarvis_running(),
        "hostname": socket.gethostname(),
        "wifi_ssid": wifi.get("ssid", ""),
        "lan_url": lan_url,
        "telemetry": telemetry,
    }
    if include_location:
        try:
            from dashboard.laptop_security import get_live_location
            hb["location"] = get_live_location(auto_enable=False)
        except Exception:
            pass
    return hb


def _log(msg: str) -> None:
    try:
        log_file = BASE_DIR / "reports" / "watchdog.log"
        log_file.parent.mkdir(parents=True, exist_ok=True)
        ts = time.strftime("%Y-%m-%d %H:%M:%S")
        with open(log_file, "a", encoding="utf-8") as fh:
            fh.write(f"[{ts}] {msg}\n")
    except Exception:
        pass


async def run_watchdog_loop() -> None:
    """Persistent async loop connecting to Render Cloud Relay via WebSocket + HTTP fallback."""
    import websockets

    backoff = 5
    while True:
        cfg = load_relay_config()
        url = cfg["relay_url"]
        secret = cfg["relay_secret"]
        if not url or not secret:
            await asyncio.sleep(10)
            continue

        ws_url = url.replace("https://", "wss://").replace("http://", "ws://") + "/ws/laptop"
        headers = {"Authorization": f"Bearer {secret}"}
        try:
            async with websockets.connect(ws_url, additional_headers=headers, ping_interval=20, ping_timeout=10) as ws:
                backoff = 5
                _log(f"Connected to Cloud Relay: {url}")
                print(f"[Watchdog] Connected to Cloud Relay: {url}")
                await ws.send(json.dumps(_build_heartbeat_payload(include_location=False)))

                async def _hb_task():
                    tick = 0
                    while True:
                        await asyncio.sleep(25)
                        tick += 1
                        hb = await asyncio.get_running_loop().run_in_executor(
                            None, _build_heartbeat_payload, (tick == 1 or tick % 12 == 0)
                        )
                        await ws.send(json.dumps(hb))
                        if tick % 2 == 0:
                            try:
                                from dashboard.laptop_security import check_unknown_wifi_and_guard, check_battery_and_thermal_guard
                                await asyncio.get_running_loop().run_in_executor(None, check_unknown_wifi_and_guard)
                                await asyncio.get_running_loop().run_in_executor(None, check_battery_and_thermal_guard)
                            except Exception:
                                pass

                hb_runner = asyncio.create_task(_hb_task())
                try:
                    async for raw in ws:
                        msg = json.loads(raw)
                        if msg.get("type") == "command":
                            cmd = msg.get("command") or {}
                            cmd_id = cmd.get("id")
                            ok, res = await asyncio.get_running_loop().run_in_executor(
                                None, execute_relay_command, cmd
                            )
                            await ws.send(json.dumps({
                                "type": "result",
                                "id": cmd_id,
                                "ok": ok,
                                "result": res,
                            }))
                            # Immediately push updated state (e.g. jarvis_running=True after START_JARVIS)
                            await ws.send(json.dumps(_build_heartbeat_payload(include_location=False)))
                finally:
                    hb_runner.cancel()
        except Exception as exc:
            print(f"[Watchdog] Relay connection retry in {backoff}s ({exc})")
            # HTTP fallback heartbeat if WS fails
            try:
                async with httpx.AsyncClient(timeout=8.0) as client:
                    r = await client.post(
                        f"{url}/api/relay/laptop/heartbeat",
                        headers=headers,
                        json=_build_heartbeat_payload(include_location=False),
                    )
                    if r.status_code == 200:
                        for cmd in (r.json().get("commands") or []):
                            ok, res = await asyncio.get_running_loop().run_in_executor(
                                None, execute_relay_command, cmd
                            )
                            await client.post(
                                f"{url}/api/relay/laptop/result",
                                headers=headers,
                                json={"id": cmd.get("id"), "ok": ok, "result": res},
                            )
            except Exception:
                pass
            await asyncio.sleep(backoff)
            backoff = min(30, backoff + 5)


def _ensure_single_watchdog() -> None:
    """Terminate any older laptop_watchdog.py Python process so only one holds the Render socket."""
    my_pid = os.getpid()
    parent_pid = os.getppid()
    for p in psutil.process_iter(["pid", "name", "cmdline"]):
        try:
            pid = p.info.get("pid")
            if not pid or pid in (my_pid, parent_pid):
                continue
            pname = str(p.info.get("name") or "").lower()
            if "python" not in pname:
                continue
            cmd = " ".join(p.info.get("cmdline") or []).lower()
            if "laptop_watchdog.py" in cmd:
                p.terminate()
        except Exception:
            continue


if __name__ == "__main__":
    _ensure_single_watchdog()
    asyncio.run(run_watchdog_loop())
