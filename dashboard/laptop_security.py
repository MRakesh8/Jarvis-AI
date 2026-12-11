"""
dashboard/laptop_security.py — Laptop Security, Find-My-Laptop Live Location & Alarm.

Provides thread-safe Windows security & anti-theft capabilities for mobile remote control:
  - Auto-enable Windows Location Services (HKCU/HKLM ConsentStore + lfsvc)
  - Live location lookup (Windows GeoCoordinateWatcher primary + HTTPS IP geolocation fallback)
  - Wi-Fi SSID/BSSID & signal context
  - Loud Find-My-Laptop emergency siren (auto-unmutes & maxes volume, restores on stop)
  - Security posture summary (PIN, Defender, Firewall, recent audit events)
"""
from __future__ import annotations

import io
import json
import math
import os
import re
import struct
import subprocess
import threading
import time
import wave
from datetime import datetime
from pathlib import Path
from typing import Any

import httpx

try:
    import winreg
except ImportError:
    winreg = None  # type: ignore[assignment]

_ALARM_LOCK = threading.Lock()
_ALARM_STOP = threading.Event()
_ALARM_ACTIVE = False
_ALARM_THREAD: threading.Thread | None = None
_ALARM_STARTED_AT: float = 0.0
_ALARM_DURATION: int = 60

_IP_GEO_CACHE: dict[str, Any] = {"ts": 0.0, "data": None}
_SECURITY_CACHE: dict[str, Any] = {"ts": 0.0, "data": None}


def is_windows_location_enabled() -> bool:
    """Return True if Windows Location consent is Allow for current user or machine."""
    if os.name != "nt" or winreg is None:
        return False
    subkey = r"SOFTWARE\Microsoft\Windows\CurrentVersion\CapabilityAccessManager\ConsentStore\location"
    for hive in (winreg.HKEY_CURRENT_USER, winreg.HKEY_LOCAL_MACHINE):
        try:
            with winreg.OpenKey(hive, subkey) as key:
                val, _ = winreg.QueryValueEx(key, "Value")
                if str(val).strip().lower() == "allow":
                    return True
        except OSError:
            continue
    return False


def enable_windows_location() -> dict[str, Any]:
    """Ensure Windows Location consent is enabled and Geolocation service (lfsvc) is started."""
    if os.name != "nt" or winreg is None:
        return {"ok": False, "enabled": False, "detail": "Not running on Windows"}

    subkey = r"SOFTWARE\Microsoft\Windows\CurrentVersion\CapabilityAccessManager\ConsentStore\location"
    hkcu_ok = False
    hklm_ok = False
    try:
        with winreg.CreateKeyEx(winreg.HKEY_CURRENT_USER, subkey, 0, winreg.KEY_SET_VALUE) as key:
            winreg.SetValueEx(key, "Value", 0, winreg.REG_SZ, "Allow")
        hkcu_ok = True
    except OSError:
        pass

    try:
        with winreg.CreateKeyEx(winreg.HKEY_LOCAL_MACHINE, subkey, 0, winreg.KEY_SET_VALUE) as key:
            winreg.SetValueEx(key, "Value", 0, winreg.REG_SZ, "Allow")
        hklm_ok = True
    except OSError:
        pass

    # Try starting Windows Geolocation Service (lfsvc) if not already running
    service_started = False
    try:
        res = subprocess.run(
            ["sc", "start", "lfsvc"],
            capture_output=True,
            text=True,
            timeout=3,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        out = (res.stdout or "") + (res.stderr or "")
        service_started = res.returncode == 0 or "already running" in out.lower() or "1056" in out
    except Exception:
        pass

    enabled = is_windows_location_enabled()
    return {
        "ok": enabled,
        "enabled": enabled,
        "hkcu_updated": hkcu_ok,
        "hklm_updated": hklm_ok,
        "service_running": service_started,
    }


def get_wifi_info() -> dict[str, Any]:
    """Return current Wi-Fi SSID, BSSID, and signal strength on Windows."""
    if os.name != "nt":
        return {}
    try:
        res = subprocess.run(
            ["netsh", "wlan", "show", "interfaces"],
            capture_output=True,
            text=True,
            timeout=3,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        if res.returncode != 0:
            return {}
        info: dict[str, Any] = {}
        for line in (res.stdout or "").splitlines():
            if ":" not in line:
                continue
            k, v = line.split(":", 1)
            k = k.strip().lower()
            v = v.strip()
            if k == "ssid" and v:
                info["ssid"] = v
            elif k == "bssid" and v:
                info["bssid"] = v
            elif k == "signal" and v:
                info["signal"] = v
        return info
    except Exception:
        return {}


def _windows_geocoordinate(timeout_sec: float = 5.0) -> dict[str, Any] | None:
    """Query Windows .NET GeoCoordinateWatcher for GPS/Wi-Fi coordinates."""
    if os.name != "nt":
        return None
    ps = (
        "Add-Type -AssemblyName System.Device; "
        "$w = New-Object System.Device.Location.GeoCoordinateWatcher; "
        "$w.Start(); "
        "$deadline = (Get-Date).AddSeconds(4); "
        "while ($w.Status -ne 'Ready' -and (Get-Date) -lt $deadline) { Start-Sleep -Milliseconds 150 }; "
        "$loc = $w.Position.Location; "
        "if ($loc -and -not $loc.IsUnknown) { "
        "Write-Output ($loc.Latitude.ToString([System.Globalization.CultureInfo]::InvariantCulture) + ',' + "
        "$loc.Longitude.ToString([System.Globalization.CultureInfo]::InvariantCulture) + ',' + "
        "$loc.HorizontalAccuracy.ToString([System.Globalization.CultureInfo]::InvariantCulture)) } "
        "$w.Stop()"
    )
    try:
        res = subprocess.run(
            ["powershell", "-NoProfile", "-Command", ps],
            capture_output=True,
            text=True,
            timeout=timeout_sec + 2,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        out = (res.stdout or "").strip().splitlines()
        for line in out:
            parts = line.strip().split(",")
            if len(parts) >= 2:
                lat = float(parts[0])
                lon = float(parts[1])
                acc = float(parts[2]) if len(parts) > 2 else 100.0
                if math.isfinite(lat) and math.isfinite(lon) and not (lat == 0.0 and lon == 0.0):
                    return {
                        "lat": round(lat, 6),
                        "lon": round(lon, 6),
                        "accuracy_m": round(acc, 1) if math.isfinite(acc) else None,
                        "source": "windows_location",
                    }
    except Exception:
        pass
    return None


def _ip_geolocation() -> dict[str, Any] | None:
    """Fetch approximate location via HTTPS IP geolocation (cached 60s)."""
    now = time.time()
    if _IP_GEO_CACHE["data"] is not None and (now - _IP_GEO_CACHE["ts"]) < 60.0:
        return dict(_IP_GEO_CACHE["data"])

    endpoints = ("https://ipinfo.io/json", "https://ipapi.co/json/")
    for url in endpoints:
        try:
            with httpx.Client(timeout=5.0) as client:
                r = client.get(url, headers={"User-Agent": "JarvisRemote/1.1"})
                if r.status_code != 200:
                    continue
                d = r.json()
                lat = lon = None
                if "loc" in d and isinstance(d["loc"], str) and "," in d["loc"]:
                    p = d["loc"].split(",", 1)
                    lat, lon = float(p[0]), float(p[1])
                elif d.get("latitude") is not None and d.get("longitude") is not None:
                    lat, lon = float(d["latitude"]), float(d["longitude"])
                if lat is not None and lon is not None:
                    parsed = {
                        "lat": round(lat, 6),
                        "lon": round(lon, 6),
                        "accuracy_m": 2500.0,
                        "source": "ip_geolocation",
                        "city": str(d.get("city") or ""),
                        "region": str(d.get("region") or ""),
                        "country": str(d.get("country") or d.get("country_name") or ""),
                        "public_ip": str(d.get("ip") or ""),
                        "isp": str(d.get("org") or ""),
                    }
                    _IP_GEO_CACHE["ts"] = now
                    _IP_GEO_CACHE["data"] = parsed
                    return dict(parsed)
        except Exception:
            continue
    return None


def get_live_location(auto_enable: bool = True) -> dict[str, Any]:
    """Auto-enable Windows location if requested and return best live coordinates."""
    enable_info = enable_windows_location() if auto_enable else {"enabled": is_windows_location_enabled()}
    win_loc = _windows_geocoordinate(timeout_sec=5.0) if enable_info.get("enabled") else None
    ip_loc = _ip_geolocation()
    wifi = get_wifi_info()

    lat = lon = accuracy_m = None
    source = "unavailable"
    if win_loc:
        lat = win_loc["lat"]
        lon = win_loc["lon"]
        accuracy_m = win_loc.get("accuracy_m")
        source = "windows_gps_wifi"
    elif ip_loc:
        lat = ip_loc["lat"]
        lon = ip_loc["lon"]
        accuracy_m = ip_loc.get("accuracy_m")
        source = "ip_geolocation"

    maps_url = f"https://maps.google.com/?q={lat},{lon}" if (lat is not None and lon is not None) else None
    return {
        "ok": lat is not None and lon is not None,
        "lat": lat,
        "lon": lon,
        "accuracy_m": accuracy_m,
        "source": source,
        "location_enabled": bool(enable_info.get("enabled")),
        "city": (ip_loc or {}).get("city", ""),
        "region": (ip_loc or {}).get("region", ""),
        "country": (ip_loc or {}).get("country", ""),
        "public_ip": (ip_loc or {}).get("public_ip", ""),
        "wifi_ssid": wifi.get("ssid", ""),
        "wifi_signal": wifi.get("signal", ""),
        "maps_url": maps_url,
        "timestamp": datetime.now().strftime("%Y-%m-%d %H:%M:%S"),
    }


def _build_alarm_wav_bytes() -> bytes:
    """Synthesize a loud dual-tone emergency siren WAV in memory."""
    sample_rate = 22050
    duration = 1.2
    n_samples = int(sample_rate * duration)
    buf = io.BytesIO()
    with wave.open(buf, "wb") as wf:
        wf.setnchannels(1)
        wf.setsampwidth(2)
        wf.setframerate(sample_rate)
        frames = bytearray()
        for i in range(n_samples):
            t = i / sample_rate
            # Alternating high-urgency siren (960 Hz <-> 1380 Hz every 0.3s)
            freq = 1380.0 if int(t / 0.3) % 2 == 0 else 960.0
            val = int(32000.0 * math.sin(2.0 * math.pi * freq * t))
            frames.extend(struct.pack("<h", val))
        wf.writeframes(bytes(frames))
    return buf.getvalue()


def _alarm_worker(duration_sec: int) -> None:
    global _ALARM_ACTIVE
    prev_mute = None
    prev_vol = None
    endpoint = None

    try:
        try:
            import comtypes
            from pycaw.pycaw import AudioUtilities

            comtypes.CoInitialize()
            devices = AudioUtilities.GetSpeakers()
            endpoint = devices.EndpointVolume
            prev_mute = endpoint.GetMute()
            prev_vol = endpoint.GetMasterVolumeLevelScalar()
            endpoint.SetMute(0, None)
            endpoint.SetMasterVolumeLevelScalar(1.0, None)
        except Exception:
            endpoint = None

        if os.name == "nt":
            import tempfile
            import winsound

            wav_bytes = _build_alarm_wav_bytes()
            alarm_wav = Path(tempfile.gettempdir()) / "jarvis_findmy_alarm.wav"
            alarm_wav.write_bytes(wav_bytes)
            winsound.PlaySound(str(alarm_wav), winsound.SND_FILENAME | winsound.SND_ASYNC | winsound.SND_LOOP)
            _ALARM_STOP.wait(timeout=duration_sec)
            winsound.PlaySound(None, 0)
        else:
            _ALARM_STOP.wait(timeout=duration_sec)
    finally:
        if endpoint is not None:
            try:
                if prev_vol is not None:
                    endpoint.SetMasterVolumeLevelScalar(float(prev_vol), None)
                if prev_mute is not None:
                    endpoint.SetMute(int(prev_mute), None)
            except Exception:
                pass
            try:
                import comtypes
                comtypes.CoUninitialize()
            except Exception:
                pass
        with _ALARM_LOCK:
            _ALARM_ACTIVE = False


def start_alarm(duration_sec: int = 60) -> dict[str, Any]:
    """Start the loud Find-My-Laptop siren in a background thread."""
    global _ALARM_ACTIVE, _ALARM_THREAD, _ALARM_STARTED_AT, _ALARM_DURATION
    dur = max(5, min(180, int(duration_sec)))
    with _ALARM_LOCK:
        if _ALARM_ACTIVE and _ALARM_THREAD is not None and _ALARM_THREAD.is_alive():
            return {
                "ok": True,
                "active": True,
                "already_running": True,
                "duration_sec": _ALARM_DURATION,
            }
        _ALARM_STOP.clear()
        _ALARM_ACTIVE = True
        _ALARM_STARTED_AT = time.time()
        _ALARM_DURATION = dur
        _ALARM_THREAD = threading.Thread(
            target=_alarm_worker,
            args=(dur,),
            name="jarvis-findmy-alarm",
            daemon=True,
        )
        _ALARM_THREAD.start()
        return {"ok": True, "active": True, "duration_sec": dur}


def stop_alarm() -> dict[str, Any]:
    """Stop any currently ringing Find-My-Laptop siren."""
    global _ALARM_ACTIVE
    with _ALARM_LOCK:
        was_active = _ALARM_ACTIVE
        _ALARM_STOP.set()
        _ALARM_ACTIVE = False
    if os.name == "nt":
        try:
            import winsound
            winsound.PlaySound(None, 0)
        except Exception:
            pass
    return {"ok": True, "active": False, "was_active": was_active}


def is_alarm_active() -> bool:
    with _ALARM_LOCK:
        return bool(_ALARM_ACTIVE)


def _firewall_enabled() -> bool | None:
    if os.name != "nt":
        return None
    try:
        res = subprocess.run(
            ["netsh", "advfirewall", "show", "allprofiles", "state"],
            capture_output=True,
            text=True,
            timeout=3,
            creationflags=getattr(subprocess, "CREATE_NO_WINDOW", 0),
        )
        if res.returncode != 0:
            return None
        states = re.findall(r"State\s+(ON|OFF)", res.stdout or "", flags=re.IGNORECASE)
        if not states:
            return None
        return any(s.upper() == "ON" for s in states)
    except Exception:
        return None


def _defender_realtime_enabled() -> bool | None:
    if os.name != "nt" or winreg is None:
        return None
    try:
        path = r"SOFTWARE\Microsoft\Windows Defender\Real-Time Protection"
        with winreg.OpenKey(winreg.HKEY_LOCAL_MACHINE, path) as key:
            try:
                disabled, _ = winreg.QueryValueEx(key, "DisableRealtimeMonitoring")
                return int(disabled) == 0
            except FileNotFoundError:
                return True
    except OSError:
        return None


def get_security_posture(
    *,
    pin_enabled: bool,
    audit_log_path: Path,
) -> dict[str, Any]:
    """Return laptop security posture & recent remote audit entries."""
    now = time.time()
    if _SECURITY_CACHE["data"] is not None and (now - _SECURITY_CACHE["ts"]) < 15.0:
        cached = dict(_SECURITY_CACHE["data"])
    else:
        cached = {
            "defender_realtime": _defender_realtime_enabled(),
            "firewall_enabled": _firewall_enabled(),
        }
        _SECURITY_CACHE["ts"] = now
        _SECURITY_CACHE["data"] = cached

    recent_audit: list[str] = []
    try:
        if audit_log_path.exists():
            lines = audit_log_path.read_text(encoding="utf-8", errors="ignore").splitlines()
            recent_audit = lines[-12:][::-1]
    except Exception:
        pass

    return {
        "pin_enabled": pin_enabled,
        "location_enabled": is_windows_location_enabled(),
        "alarm_active": is_alarm_active(),
        "lost_mode_active": is_lost_mode_active(),
        "alerts_count": len(list_security_alerts(limit=50)),
        "defender_realtime": cached["defender_realtime"],
        "firewall_enabled": cached["firewall_enabled"],
        "tls_pinned": True,
        "recent_audit": recent_audit,
    }


# ── Intruder Selfie, Failed-Login Alerts (Mobile + Telegram + WhatsApp) & Lost Mode ──

_BASE_DIR = Path(__file__).resolve().parent.parent
_ALERTS_CONFIG_PATH = _BASE_DIR / "config" / "security_alerts.json"
_ALERTS_DIR = _BASE_DIR / "reports" / "security_alerts"
_ALERTS_INDEX_PATH = _ALERTS_DIR / "alerts.json"

_ALERT_LOCK = threading.Lock()
_FAILED_ATTEMPTS: dict[str, dict[str, Any]] = {}
_LAST_ALERT_TS: float = 0.0

_LOST_LOCK = threading.Lock()
_LOST_ACTIVE = False
_LOST_MESSAGE = "This laptop is lost. Please contact the owner."
_LOST_STOP = threading.Event()
_LOST_THREAD: threading.Thread | None = None


def _default_alert_config() -> dict[str, Any]:
    return {
        "enabled": True,
        "failed_threshold": 3,
        "telegram_bot_token": "",
        "telegram_chat_id": "",
        "whatsapp_phone": "",
        "whatsapp_callmebot_apikey": "",
        "wifi_guard_enabled": False,
        "trusted_ssids": [],
        "battery_guard_enabled": True,
    }


def get_alert_config(*, masked: bool = True) -> dict[str, Any]:
    """Load alert channel settings; mask secrets when returning to clients."""
    cfg = _default_alert_config()
    try:
        if _ALERTS_CONFIG_PATH.exists():
            raw = json.loads(_ALERTS_CONFIG_PATH.read_text(encoding="utf-8"))
            if isinstance(raw, dict):
                cfg.update({k: raw[k] for k in cfg if k in raw})
    except Exception:
        pass

    if not masked:
        return cfg

    def _mask(val: str) -> str:
        s = str(val or "").strip()
        if not s:
            return ""
        return ("***" + s[-4:]) if len(s) > 4 else "****"

    return {
        "enabled": bool(cfg.get("enabled", True)),
        "failed_threshold": int(cfg.get("failed_threshold") or 3),
        "telegram_configured": bool(cfg.get("telegram_bot_token") and cfg.get("telegram_chat_id")),
        "telegram_chat_id": str(cfg.get("telegram_chat_id") or ""),
        "telegram_bot_token_masked": _mask(str(cfg.get("telegram_bot_token") or "")),
        "whatsapp_configured": bool(cfg.get("whatsapp_phone") and cfg.get("whatsapp_callmebot_apikey")),
        "whatsapp_phone": str(cfg.get("whatsapp_phone") or ""),
        "whatsapp_apikey_masked": _mask(str(cfg.get("whatsapp_callmebot_apikey") or "")),
    }


def save_alert_config(updates: dict[str, Any]) -> dict[str, Any]:
    """Update alert channel settings safely without clobbering existing secrets if blank."""
    current = get_alert_config(masked=False)
    if "enabled" in updates:
        current["enabled"] = bool(updates["enabled"])
    if "failed_threshold" in updates:
        try:
            current["failed_threshold"] = max(1, min(10, int(updates["failed_threshold"])))
        except Exception:
            pass
    for key in ("telegram_bot_token", "telegram_chat_id", "whatsapp_phone", "whatsapp_callmebot_apikey"):
        if key in updates:
            val = str(updates[key] or "").strip()
            # Keep existing secret if client sent empty string when already set unless explicitly cleared
            if val or updates.get(f"clear_{key}"):
                current[key] = val

    _ALERTS_CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
    _ALERTS_CONFIG_PATH.write_text(json.dumps(current, indent=2), encoding="utf-8")
    return get_alert_config(masked=True)


def capture_intruder_selfie() -> Path | None:
    """Capture a single webcam frame silently and save to reports/security_alerts/."""
    try:
        import cv2
    except Exception:
        return None

    _ALERTS_DIR.mkdir(parents=True, exist_ok=True)
    cap = None
    try:
        backend = getattr(cv2, "CAP_DSHOW", 0) if os.name == "nt" else 0
        cap = cv2.VideoCapture(0, backend) if backend else cv2.VideoCapture(0)
        if not cap or not cap.isOpened():
            if cap:
                cap.release()
            cap = cv2.VideoCapture(0)
        if not cap or not cap.isOpened():
            return None
        frame = None
        for _ in range(3):
            ok, f = cap.read()
            if ok and f is not None:
                frame = f
        if frame is None:
            return None
        fname = f"intruder_{datetime.now().strftime('%Y%m%d_%H%M%S')}.jpg"
        out_path = _ALERTS_DIR / fname
        if cv2.imwrite(str(out_path), frame):
            return out_path
    except Exception:
        return None
    finally:
        if cap is not None:
            try:
                cap.release()
            except Exception:
                pass
    return None


def list_security_alerts(limit: int = 20) -> list[dict[str, Any]]:
    """Return recent security alerts (newest first)."""
    try:
        if not _ALERTS_INDEX_PATH.exists():
            return []
        data = json.loads(_ALERTS_INDEX_PATH.read_text(encoding="utf-8"))
        if isinstance(data, list):
            return data[:limit]
    except Exception:
        pass
    return []


def get_alert_photo_path(filename: str) -> Path | None:
    """Safely resolve an intruder alert photo inside reports/security_alerts/."""
    clean = Path(filename).name
    if not clean or clean != filename or not clean.lower().endswith((".jpg", ".jpeg", ".png")):
        return None
    candidate = (_ALERTS_DIR / clean).resolve()
    if _ALERTS_DIR.resolve() not in candidate.parents or not candidate.is_file():
        return None
    return candidate


def _append_alert_record(record: dict[str, Any]) -> None:
    with _ALERT_LOCK:
        _ALERTS_DIR.mkdir(parents=True, exist_ok=True)
        existing = list_security_alerts(limit=49)
        existing.insert(0, record)
        _ALERTS_INDEX_PATH.write_text(json.dumps(existing, indent=2), encoding="utf-8")


def _send_telegram_alert(cfg: dict[str, Any], message: str, photo_path: Path | None) -> bool:
    tok = str(cfg.get("telegram_bot_token") or "").strip()
    chat_id = str(cfg.get("telegram_chat_id") or "").strip()
    if not tok or not chat_id:
        return False
    base = f"https://api.telegram.org/bot{tok}"
    try:
        with httpx.Client(timeout=10.0) as client:
            if photo_path and photo_path.exists():
                with open(photo_path, "rb") as fh:
                    r = client.post(
                        f"{base}/sendPhoto",
                        data={"chat_id": chat_id, "caption": message[:1000]},
                        files={"photo": (photo_path.name, fh, "image/jpeg")},
                    )
                    if r.status_code == 200:
                        return True
            r2 = client.post(
                f"{base}/sendMessage",
                json={"chat_id": chat_id, "text": message},
            )
            return r2.status_code == 200
    except Exception:
        return False


def _send_whatsapp_alert(cfg: dict[str, Any], message: str) -> bool:
    """Send instant WhatsApp alert via CallMeBot HTTPS API (works even when screen is locked)."""
    phone = str(cfg.get("whatsapp_phone") or "").strip()
    apikey = str(cfg.get("whatsapp_callmebot_apikey") or "").strip()
    if not phone or not apikey:
        return False
    try:
        with httpx.Client(timeout=10.0) as client:
            r = client.get(
                "https://api.callmebot.com/whatsapp.php",
                params={"phone": phone, "text": message[:900], "apikey": apikey},
            )
            return r.status_code == 200
    except Exception:
        return False


def trigger_intruder_alert(
    reason: str,
    who: str = "",
    detail: str = "",
    *,
    capture_photo: bool = True,
    broadcast_fn=None,
) -> dict[str, Any]:
    """Capture selfie + live location and dispatch alert to Mobile, Telegram, and WhatsApp."""
    photo = capture_intruder_selfie() if capture_photo else None
    loc = get_live_location(auto_enable=True)
    ts = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    maps_url = loc.get("maps_url") or ""
    place = ", ".join(p for p in (loc.get("city"), loc.get("region"), loc.get("country")) if p)
    msg = (
        f"🚨 JARVIS SECURITY ALERT\n"
        f"Reason: {reason}\n"
        f"Source: {who or 'unknown'} {detail}\n"
        f"Time: {ts}\n"
        f"Location: {place or 'Unknown'} ({loc.get('lat')}, {loc.get('lon')})\n"
        f"Wi-Fi: {loc.get('wifi_ssid') or '--'}\n"
        f"Maps: {maps_url or 'Unavailable'}"
    ).strip()

    cfg = get_alert_config(masked=False)
    tg_sent = _send_telegram_alert(cfg, msg, photo)
    wa_sent = _send_whatsapp_alert(cfg, msg)

    record = {
        "id": f"alt_{int(time.time() * 1000)}",
        "timestamp": ts,
        "reason": reason,
        "who": who,
        "detail": detail,
        "photo": photo.name if photo else None,
        "lat": loc.get("lat"),
        "lon": loc.get("lon"),
        "place": place,
        "wifi_ssid": loc.get("wifi_ssid") or "",
        "maps_url": maps_url,
        "channels": {
            "mobile": True,
            "telegram": tg_sent,
            "whatsapp": wa_sent,
        },
    }
    _append_alert_record(record)

    if broadcast_fn is not None:
        try:
            broadcast_fn({"type": "security_alert", "alert": record})
        except Exception:
            pass
    return record


def record_failed_attempt(
    source: str,
    who: str,
    detail: str = "",
    *,
    broadcast_fn=None,
) -> dict[str, Any]:
    """Track failed auth/PIN attempts and trigger intruder alert at threshold."""
    global _LAST_ALERT_TS
    cfg = get_alert_config(masked=False)
    if not cfg.get("enabled", True):
        return {"triggered": False, "count": 0}
    threshold = max(1, int(cfg.get("failed_threshold") or 3))
    key = f"{source}:{who}"
    now = time.time()

    should_trigger = False
    with _ALERT_LOCK:
        entry = _FAILED_ATTEMPTS.get(key) or {"count": 0, "ts": now}
        if (now - entry["ts"]) > 600:
            entry = {"count": 0, "ts": now}
        entry["count"] += 1
        entry["ts"] = now
        _FAILED_ATTEMPTS[key] = entry
        count = entry["count"]
        if count >= threshold and (now - _LAST_ALERT_TS) > 60.0:
            _LAST_ALERT_TS = now
            _FAILED_ATTEMPTS[key] = {"count": 0, "ts": now}
            should_trigger = True

    if should_trigger:
        threading.Thread(
            target=trigger_intruder_alert,
            args=(f"Failed {source} ({count} attempts)", who, detail),
            kwargs={"capture_photo": True, "broadcast_fn": broadcast_fn},
            name="jarvis-intruder-alert",
            daemon=True,
        ).start()
    return {"triggered": should_trigger, "count": count, "threshold": threshold}


def reset_failed_attempts(source: str, who: str) -> None:
    with _ALERT_LOCK:
        _FAILED_ATTEMPTS.pop(f"{source}:{who}", None)


def is_lost_mode_active() -> bool:
    with _LOST_LOCK:
        return bool(_LOST_ACTIVE)


def _lost_mode_worker() -> None:
    while not _LOST_STOP.is_set():
        try:
            trigger_intruder_alert(
                "Lost Mode Periodic Ping",
                "lost_mode",
                _LOST_MESSAGE,
                capture_photo=False,
            )
        except Exception:
            pass
        _LOST_STOP.wait(timeout=120)


def activate_lost_mode(message: str = "", lock_now: bool = True) -> dict[str, Any]:
    """Lock laptop, enable location, and start periodic background location pings."""
    global _LOST_ACTIVE, _LOST_MESSAGE, _LOST_THREAD
    if lock_now and os.name == "nt":
        try:
            import ctypes
            ctypes.windll.user32.LockWorkStation()
        except Exception:
            pass
    enable_windows_location()
    with _LOST_LOCK:
        if message.strip():
            _LOST_MESSAGE = message.strip()[:240]
        _LOST_ACTIVE = True
        if _LOST_THREAD is None or not _LOST_THREAD.is_alive():
            _LOST_STOP.clear()
            _LOST_THREAD = threading.Thread(
                target=_lost_mode_worker,
                name="jarvis-lost-mode",
                daemon=True,
            )
            _LOST_THREAD.start()
    return {"ok": True, "lost_mode_active": True, "message": _LOST_MESSAGE, "locked": lock_now}


def deactivate_lost_mode() -> dict[str, Any]:
    global _LOST_ACTIVE
    with _LOST_LOCK:
        _LOST_ACTIVE = False
        _LOST_STOP.set()
    return {"ok": True, "lost_mode_active": False}


# ── Trusted Wi-Fi Guard, Battery Guard & On-Demand Webcam Snap ──

_GUARD_STATE: dict[str, Any] = {
    "last_wifi_alert": {},
    "bat_full_notified": False,
    "bat_low_notified": False,
}


def get_wifi_guard_config() -> dict[str, Any]:
    cfg = get_alert_config(masked=False)
    wifi = get_wifi_info()
    return {
        "wifi_guard_enabled": bool(cfg.get("wifi_guard_enabled", False)),
        "trusted_ssids": list(cfg.get("trusted_ssids") or []),
        "battery_guard_enabled": bool(cfg.get("battery_guard_enabled", True)),
        "current_ssid": wifi.get("ssid", ""),
    }


def save_wifi_guard_config(updates: dict[str, Any]) -> dict[str, Any]:
    cfg = get_alert_config(masked=False)
    if "wifi_guard_enabled" in updates:
        cfg["wifi_guard_enabled"] = bool(updates["wifi_guard_enabled"])
    if "battery_guard_enabled" in updates:
        cfg["battery_guard_enabled"] = bool(updates["battery_guard_enabled"])
    if "trusted_ssids" in updates and isinstance(updates["trusted_ssids"], list):
        cfg["trusted_ssids"] = [str(s).strip() for s in updates["trusted_ssids"] if str(s).strip()]
    if updates.get("trust_current_wifi"):
        cur = get_wifi_info().get("ssid", "").strip()
        if cur and cur not in cfg["trusted_ssids"]:
            cfg["trusted_ssids"].append(cur)
    _ALERTS_CONFIG_PATH.parent.mkdir(parents=True, exist_ok=True)
    _ALERTS_CONFIG_PATH.write_text(json.dumps(cfg, indent=2), encoding="utf-8")
    return get_wifi_guard_config()


def check_unknown_wifi_and_guard(broadcast_fn=None) -> dict[str, Any]:
    """If Wi-Fi Guard is active and laptop connects to an untrusted SSID, lock & alert."""
    cfg = get_alert_config(masked=False)
    if not cfg.get("wifi_guard_enabled", False):
        return {"checked": True, "triggered": False}
    trusted = [str(s).strip().lower() for s in (cfg.get("trusted_ssids") or []) if str(s).strip()]
    if not trusted:
        return {"checked": True, "triggered": False}
    ssid = get_wifi_info().get("ssid", "").strip()
    if not ssid or ssid.lower() in trusted:
        return {"checked": True, "triggered": False, "ssid": ssid}

    now = time.time()
    last_ts = float(_GUARD_STATE["last_wifi_alert"].get(ssid, 0.0))
    if (now - last_ts) < 600.0:
        return {"checked": True, "triggered": False, "cooldown": True, "ssid": ssid}

    _GUARD_STATE["last_wifi_alert"][ssid] = now
    if os.name == "nt":
        try:
            import ctypes
            ctypes.windll.user32.LockWorkStation()
        except Exception:
            pass
    rec = trigger_intruder_alert(
        f"Unknown Wi-Fi Connected ({ssid})",
        "wifi_guard",
        "Auto-locked workstation",
        capture_photo=True,
        broadcast_fn=broadcast_fn,
    )
    return {"checked": True, "triggered": True, "ssid": ssid, "alert_id": rec.get("id")}


def check_battery_and_thermal_guard(broadcast_fn=None) -> dict[str, Any]:
    """Notify mobile/Telegram/WhatsApp when battery is critical (<=15%) or full (>=98%)."""
    cfg = get_alert_config(masked=False)
    if not cfg.get("battery_guard_enabled", True):
        return {"checked": False}
    try:
        import psutil
        bat = psutil.sensors_battery()
    except Exception:
        bat = None
    if not bat:
        return {"checked": True, "battery": None}

    pct = float(bat.percent)
    plugged = bool(bat.power_plugged)

    if plugged:
        _GUARD_STATE["bat_low_notified"] = False
        if pct >= 98.0 and not _GUARD_STATE["bat_full_notified"]:
            _GUARD_STATE["bat_full_notified"] = True
            trigger_intruder_alert(
                f"Battery Full ({int(pct)}%) — Unplug Charger",
                "battery_guard",
                "Laptop battery fully charged",
                capture_photo=False,
                broadcast_fn=broadcast_fn,
            )
            return {"checked": True, "event": "battery_full", "percent": pct}
    else:
        _GUARD_STATE["bat_full_notified"] = False
        if pct <= 15.0 and not _GUARD_STATE["bat_low_notified"]:
            _GUARD_STATE["bat_low_notified"] = True
            trigger_intruder_alert(
                f"Battery Critical ({int(pct)}%) — Location Saved",
                "battery_guard",
                "Laptop battery low while unplugged",
                capture_photo=False,
                broadcast_fn=broadcast_fn,
            )
            return {"checked": True, "event": "battery_critical", "percent": pct}
    return {"checked": True, "percent": pct, "plugged": plugged}


def capture_webcam_jpeg_bytes() -> bytes | None:
    """Capture a single webcam frame and return JPEG bytes in memory."""
    try:
        import cv2
    except Exception:
        return None
    cap = None
    try:
        backend = getattr(cv2, "CAP_DSHOW", 0) if os.name == "nt" else 0
        cap = cv2.VideoCapture(0, backend) if backend else cv2.VideoCapture(0)
        if not cap or not cap.isOpened():
            if cap:
                cap.release()
            cap = cv2.VideoCapture(0)
        if not cap or not cap.isOpened():
            return None
        frame = None
        for _ in range(3):
            ok, f = cap.read()
            if ok and f is not None:
                frame = f
        if frame is None:
            return None
        ok, buf = cv2.imencode(".jpg", frame, [int(cv2.IMWRITE_JPEG_QUALITY), 85])
        return bytes(buf.tobytes()) if ok else None
    except Exception:
        return None
    finally:
        if cap is not None:
            try:
                cap.release()
            except Exception:
                pass
