"""
cloud_relay/app.py — Always-On JARVIS Cloud Relay Server for Render.

Deployable directly on Render (Web Service):
  uvicorn app:app --host 0.0.0.0 --port $PORT

Provides:
  - Outbound WebSocket + HTTP heartbeat for the Laptop Watchdog (/ws/laptop, /api/relay/laptop/heartbeat)
  - Instant "Laptop Online / Offline" signal broadcast to Mobile + optional Telegram/WhatsApp
  - Persistent SQLite Offline Command Queue (/api/relay/commands) with TTL & instant dispatch
  - Real-time Mobile WebSocket (/ws/mobile) & status API (/api/relay/status)
  - Constant-time Bearer token auth (RELAY_SECRET) + per-IP failure throttling
"""
from __future__ import annotations

import asyncio
import hashlib
import json
import os
import secrets
import sqlite3
import time
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import httpx
from fastapi import FastAPI, Request, WebSocket, WebSocketDisconnect
from fastapi.responses import JSONResponse

DB_PATH = Path(os.environ.get("RELAY_DB_PATH", str(Path(__file__).resolve().parent / "relay.db")))
RELAY_SECRET = os.environ.get("RELAY_SECRET", "").strip()

_ALLOWED_KINDS = {
    "START_JARVIS",
    "PAIR_DEVICE",
    "REMOTE_INPUT",
    "WEBCAM_SNAP",
    "SMART_HOME",
    "FIND_LOCATION",
    "RING_ALARM",
    "STOP_ALARM",
    "LOCK_LAPTOP",
    "LOST_MODE_ON",
    "LOST_MODE_OFF",
    "INTRUDER_TEST",
    "JARVIS_CHAT",
    "PING",
}

_FAILED_IPS: dict[str, list[float]] = {}
_LAPTOP_WS: WebSocket | None = None
_MOBILE_CLIENTS: set[WebSocket] = set()
_STATE_LOCK = asyncio.Lock()


def _init_db() -> None:
    DB_PATH.parent.mkdir(parents=True, exist_ok=True)
    with sqlite3.connect(DB_PATH) as conn:
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS commands (
                id TEXT PRIMARY KEY,
                kind TEXT NOT NULL,
                payload_json TEXT NOT NULL,
                status TEXT NOT NULL,
                created_at REAL NOT NULL,
                expires_at REAL NOT NULL,
                executed_at REAL,
                result_json TEXT
            )
            """
        )
        conn.execute(
            """
            CREATE TABLE IF NOT EXISTS laptop_state (
                id INTEGER PRIMARY KEY CHECK (id = 1),
                online INTEGER NOT NULL DEFAULT 0,
                jarvis_running INTEGER NOT NULL DEFAULT 0,
                last_seen REAL NOT NULL DEFAULT 0,
                hostname TEXT NOT NULL DEFAULT '',
                wifi_ssid TEXT NOT NULL DEFAULT '',
                lan_url TEXT NOT NULL DEFAULT '',
                location_json TEXT NOT NULL DEFAULT '{}',
                telemetry_json TEXT NOT NULL DEFAULT '{}'
            )
            """
        )
        try:
            conn.execute("ALTER TABLE laptop_state ADD COLUMN lan_url TEXT NOT NULL DEFAULT ''")
        except sqlite3.OperationalError:
            pass
        try:
            conn.execute("ALTER TABLE laptop_state ADD COLUMN telemetry_json TEXT NOT NULL DEFAULT '{}'")
        except sqlite3.OperationalError:
            pass
        conn.execute(
            "INSERT OR IGNORE INTO laptop_state (id, online, jarvis_running, last_seen) VALUES (1, 0, 0, 0)"
        )
        conn.commit()


def _db() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH, timeout=10.0)
    conn.row_factory = sqlite3.Row
    return conn


def _get_secret() -> str:
    global RELAY_SECRET
    if RELAY_SECRET:
        return RELAY_SECRET
    # Local dev fallback if RELAY_SECRET env var isn't set
    secret_file = DB_PATH.parent / ".relay_secret"
    if secret_file.exists():
        RELAY_SECRET = secret_file.read_text(encoding="utf-8").strip()
    else:
        RELAY_SECRET = secrets.token_urlsafe(32)
        secret_file.write_text(RELAY_SECRET, encoding="utf-8")
    return RELAY_SECRET


def _valid_token(tok: str) -> bool:
    expected = _get_secret()
    return bool(tok) and secrets.compare_digest(tok.strip(), expected)


def _client_ip(req: Request) -> str:
    fwd = req.headers.get("x-forwarded-for", "").split(",")[0].strip()
    if fwd:
        return fwd
    return req.client.host if req.client else "unknown"


def _is_throttled(ip: str) -> bool:
    now = time.time()
    arr = [t for t in _FAILED_IPS.get(ip, []) if (now - t) < 300.0]
    _FAILED_IPS[ip] = arr
    return len(arr) >= 10


def _record_fail(ip: str) -> None:
    now = time.time()
    arr = [t for t in _FAILED_IPS.get(ip, []) if (now - t) < 300.0]
    arr.append(now)
    _FAILED_IPS[ip] = arr


def _auth_request(req: Request) -> tuple[bool, int]:
    ip = _client_ip(req)
    if _is_throttled(ip):
        return False, 429
    tok = req.headers.get("authorization", "").removeprefix("Bearer ").strip()
    if _valid_token(tok):
        _FAILED_IPS.pop(ip, None)
        return True, 200
    _record_fail(ip)
    return False, 401


def _get_laptop_state() -> dict[str, Any]:
    with _db() as conn:
        row = conn.execute("SELECT * FROM laptop_state WHERE id = 1").fetchone()
        if not row:
            return {"online": False, "jarvis_running": False, "last_seen": 0}
        now = time.time()
        # Consider offline if no heartbeat in 90s and no active WS
        online = bool(row["online"]) and (_LAPTOP_WS is not None or (now - float(row["last_seen"])) < 90.0)
        return {
            "online": online,
            "jarvis_running": bool(row["jarvis_running"]) if online else False,
            "last_seen": float(row["last_seen"]),
            "hostname": row["hostname"],
            "wifi_ssid": row["wifi_ssid"],
            "lan_url": row["lan_url"] if "lan_url" in row.keys() else "",
            "location": json.loads(row["location_json"] or "{}"),
            "telemetry": json.loads(row["telemetry_json"] or "{}") if "telemetry_json" in row.keys() else {},
        }


def _update_laptop_state(
    *,
    online: bool,
    jarvis_running: bool | None = None,
    hostname: str | None = None,
    wifi_ssid: str | None = None,
    lan_url: str | None = None,
    location: dict[str, Any] | None = None,
    telemetry: dict[str, Any] | None = None,
) -> bool:
    """Update laptop state and return True if laptop transitioned offline -> online."""
    now = time.time()
    with _db() as conn:
        prev = conn.execute("SELECT online, last_seen FROM laptop_state WHERE id = 1").fetchone()
        was_online = bool(prev["online"]) and (now - float(prev["last_seen"])) < 90.0 if prev else False
        fields = ["online = ?", "last_seen = ?"]
        vals: list[Any] = [1 if online else 0, now]
        if jarvis_running is not None:
            fields.append("jarvis_running = ?")
            vals.append(1 if jarvis_running else 0)
        if hostname is not None:
            fields.append("hostname = ?")
            vals.append(hostname[:120])
        if wifi_ssid is not None:
            fields.append("wifi_ssid = ?")
            vals.append(wifi_ssid[:120])
        if lan_url is not None:
            fields.append("lan_url = ?")
            vals.append(lan_url[:180])
        if location is not None:
            fields.append("location_json = ?")
            vals.append(json.dumps(location))
        if telemetry is not None:
            fields.append("telemetry_json = ?")
            vals.append(json.dumps(telemetry))
        conn.execute(f"UPDATE laptop_state SET {', '.join(fields)} WHERE id = 1", vals)
        conn.commit()
    return online and not was_online


def _expire_old_commands() -> None:
    now = time.time()
    with _db() as conn:
        conn.execute(
            "UPDATE commands SET status = 'expired' WHERE status IN ('queued', 'dispatched') AND expires_at < ?",
            (now,),
        )
        conn.commit()


def _list_commands(limit: int = 25) -> list[dict[str, Any]]:
    _expire_old_commands()
    with _db() as conn:
        rows = conn.execute(
            "SELECT * FROM commands ORDER BY created_at DESC LIMIT ?",
            (limit,),
        ).fetchall()
    out = []
    for r in rows:
        out.append({
            "id": r["id"],
            "kind": r["kind"],
            "payload": json.loads(r["payload_json"]),
            "status": r["status"],
            "created_at": r["created_at"],
            "expires_at": r["expires_at"],
            "executed_at": r["executed_at"],
            "result": json.loads(r["result_json"]) if r["result_json"] else None,
        })
    return out


def _pending_commands() -> list[dict[str, Any]]:
    _expire_old_commands()
    with _db() as conn:
        rows = conn.execute(
            "SELECT * FROM commands WHERE status = 'queued' ORDER BY created_at ASC LIMIT 20"
        ).fetchall()
        cmds = []
        for r in rows:
            cmds.append({
                "id": r["id"],
                "kind": r["kind"],
                "payload": json.loads(r["payload_json"]),
                "created_at": r["created_at"],
            })
            conn.execute("UPDATE commands SET status = 'dispatched' WHERE id = ?", (r["id"],))
        conn.commit()
    return cmds


async def _broadcast_mobile(msg: dict[str, Any]) -> None:
    dead = []
    raw = json.dumps(msg)
    for ws in list(_MOBILE_CLIENTS):
        try:
            await ws.send_text(raw)
        except Exception:
            dead.append(ws)
    for ws in dead:
        _MOBILE_CLIENTS.discard(ws)


async def _notify_external_online(state: dict[str, Any]) -> None:
    """Optional Render-side Telegram/WhatsApp ping when laptop comes online."""
    tg_tok = os.environ.get("TELEGRAM_BOT_TOKEN", "").strip()
    tg_chat = os.environ.get("TELEGRAM_CHAT_ID", "").strip()
    wa_phone = os.environ.get("WHATSAPP_PHONE", "").strip()
    wa_key = os.environ.get("WHATSAPP_CALLMEBOT_APIKEY", "").strip()
    if not (tg_tok and tg_chat) and not (wa_phone and wa_key):
        return

    loc = state.get("location") or {}
    maps_url = loc.get("maps_url") or ""
    msg = (
        f"🟢 JARVIS Laptop is ONLINE\n"
        f"Host: {state.get('hostname') or 'Laptop'}\n"
        f"JARVIS Running: {'Yes' if state.get('jarvis_running') else 'No'}\n"
        f"Wi-Fi: {state.get('wifi_ssid') or '--'}\n"
        f"Maps: {maps_url or '--'}"
    )
    async with httpx.AsyncClient(timeout=8.0) as client:
        if tg_tok and tg_chat:
            try:
                await client.post(
                    f"https://api.telegram.org/bot{tg_tok}/sendMessage",
                    json={"chat_id": tg_chat, "text": msg},
                )
            except Exception:
                pass
        if wa_phone and wa_key:
            try:
                await client.get(
                    "https://api.callmebot.com/whatsapp.php",
                    params={"phone": wa_phone, "text": msg[:900], "apikey": wa_key},
                )
            except Exception:
                pass


@asynccontextmanager
async def lifespan(_app: FastAPI):
    _init_db()
    _get_secret()
    yield


app = FastAPI(title="JARVIS Cloud Relay", lifespan=lifespan)


@app.get("/health")
async def health():
    return {"ok": True, "service": "jarvis-cloud-relay", "ts": time.time()}


@app.get("/api/relay/status")
async def relay_status(req: Request):
    ok, code = _auth_request(req)
    if not ok:
        return JSONResponse({"error": "Unauthorized"}, status_code=code)
    return JSONResponse({
        "ok": True,
        "laptop": _get_laptop_state(),
        "commands": _list_commands(20),
    })


@app.post("/api/relay/commands")
async def relay_enqueue(req: Request):
    ok, code = _auth_request(req)
    if not ok:
        return JSONResponse({"error": "Unauthorized"}, status_code=code)
    body = await req.json()
    kind = str(body.get("kind") or "").strip().upper()
    if kind not in _ALLOWED_KINDS:
        return JSONResponse({"error": f"Unsupported command kind '{kind}'"}, status_code=400)
    payload = body.get("payload") or {}
    if not isinstance(payload, dict):
        return JSONResponse({"error": "payload must be an object"}, status_code=400)
    ttl = max(60, min(7 * 86400, int(body.get("ttl_seconds") or 86400)))
    cmd_id = f"cmd_{int(time.time() * 1000)}_{secrets.token_hex(3)}"
    now = time.time()
    expires = now + ttl

    dispatched_live = False
    status = "queued"
    if _LAPTOP_WS is not None:
        try:
            await _LAPTOP_WS.send_text(json.dumps({
                "type": "command",
                "command": {"id": cmd_id, "kind": kind, "payload": payload, "created_at": now},
            }))
            status = "dispatched"
            dispatched_live = True
        except Exception:
            status = "queued"

    with _db() as conn:
        conn.execute(
            "INSERT INTO commands (id, kind, payload_json, status, created_at, expires_at) VALUES (?, ?, ?, ?, ?, ?)",
            (cmd_id, kind, json.dumps(payload), status, now, expires),
        )
        conn.commit()

    return JSONResponse({
        "ok": True,
        "id": cmd_id,
        "kind": kind,
        "status": status,
        "dispatched_live": dispatched_live,
    })


@app.post("/api/relay/laptop/heartbeat")
async def laptop_heartbeat(req: Request):
    ok, code = _auth_request(req)
    if not ok:
        return JSONResponse({"error": "Unauthorized"}, status_code=code)
    body = await req.json()
    became_online = _update_laptop_state(
        online=True,
        jarvis_running=bool(body.get("jarvis_running", False)),
        hostname=str(body.get("hostname") or ""),
        wifi_ssid=str(body.get("wifi_ssid") or ""),
        lan_url=str(body.get("lan_url") or ""),
        location=body.get("location") if isinstance(body.get("location"), dict) else None,
        telemetry=body.get("telemetry") if isinstance(body.get("telemetry"), dict) else None,
    )
    pending = _pending_commands()
    state = _get_laptop_state()
    if became_online:
        await _broadcast_mobile({"type": "laptop_online", "laptop": state})
        asyncio.create_task(_notify_external_online(state))
    return JSONResponse({"ok": True, "became_online": became_online, "commands": pending})


@app.post("/api/relay/laptop/result")
async def laptop_result(req: Request):
    ok, code = _auth_request(req)
    if not ok:
        return JSONResponse({"error": "Unauthorized"}, status_code=code)
    body = await req.json()
    cmd_id = str(body.get("id") or "").strip()
    if not cmd_id:
        return JSONResponse({"error": "id is required"}, status_code=400)
    cmd_ok = bool(body.get("ok", True))
    status = "completed" if cmd_ok else "failed"
    now = time.time()
    result_obj = body.get("result")
    with _db() as conn:
        conn.execute(
            "UPDATE commands SET status = ?, executed_at = ?, result_json = ? WHERE id = ?",
            (status, now, json.dumps(result_obj), cmd_id),
        )
        conn.commit()
    await _broadcast_mobile({"type": "command_result", "id": cmd_id, "ok": cmd_ok, "result": result_obj})
    return JSONResponse({"ok": True})


@app.websocket("/ws/laptop")
async def ws_laptop(websocket: WebSocket, token: str = ""):
    global _LAPTOP_WS
    hdr_tok = websocket.headers.get("authorization", "").removeprefix("Bearer ").strip()
    if not _valid_token(hdr_tok or token):
        await websocket.close(code=4001)
        return
    await websocket.accept()
    _LAPTOP_WS = websocket
    became_online = _update_laptop_state(online=True)
    state = _get_laptop_state()
    if became_online:
        await _broadcast_mobile({"type": "laptop_online", "laptop": state})
        asyncio.create_task(_notify_external_online(state))

    # Immediately flush queued commands
    for cmd in _pending_commands():
        await websocket.send_text(json.dumps({"type": "command", "command": cmd}))

    try:
        while True:
            raw = await websocket.receive_text()
            msg = json.loads(raw)
            mtype = msg.get("type")
            if mtype == "heartbeat":
                became = _update_laptop_state(
                    online=True,
                    jarvis_running=bool(msg.get("jarvis_running", False)),
                    hostname=str(msg.get("hostname") or ""),
                    wifi_ssid=str(msg.get("wifi_ssid") or ""),
                    lan_url=str(msg.get("lan_url") or ""),
                    location=msg.get("location") if isinstance(msg.get("location"), dict) else None,
                    telemetry=msg.get("telemetry") if isinstance(msg.get("telemetry"), dict) else None,
                )
                if became:
                    st = _get_laptop_state()
                    await _broadcast_mobile({"type": "laptop_online", "laptop": st})
                    asyncio.create_task(_notify_external_online(st))
                for cmd in _pending_commands():
                    await websocket.send_text(json.dumps({"type": "command", "command": cmd}))
            elif mtype == "result":
                cmd_id = str(msg.get("id") or "")
                cmd_ok = bool(msg.get("ok", True))
                res_obj = msg.get("result")
                if cmd_id:
                    with _db() as conn:
                        conn.execute(
                            "UPDATE commands SET status = ?, executed_at = ?, result_json = ? WHERE id = ?",
                            ("completed" if cmd_ok else "failed", time.time(), json.dumps(res_obj), cmd_id),
                        )
                        conn.commit()
                    await _broadcast_mobile({
                        "type": "command_result",
                        "id": cmd_id,
                        "ok": cmd_ok,
                        "result": res_obj,
                    })
    except WebSocketDisconnect:
        pass
    except Exception:
        pass
    finally:
        if _LAPTOP_WS is websocket:
            _LAPTOP_WS = None
        _update_laptop_state(online=False)
        await _broadcast_mobile({"type": "laptop_offline", "laptop": _get_laptop_state()})


@app.websocket("/ws/mobile")
async def ws_mobile(websocket: WebSocket, token: str = ""):
    hdr_tok = websocket.headers.get("authorization", "").removeprefix("Bearer ").strip()
    if not _valid_token(hdr_tok or token):
        await websocket.close(code=4001)
        return
    await websocket.accept()
    _MOBILE_CLIENTS.add(websocket)
    await websocket.send_text(json.dumps({"type": "snapshot", "laptop": _get_laptop_state()}))
    try:
        while True:
            await websocket.receive_text()
    except WebSocketDisconnect:
        pass
    finally:
        _MOBILE_CLIENTS.discard(websocket)


_GITHUB_RAW_ROOT = os.environ.get(
    "GITHUB_RAW_ROOT",
    "https://raw.githubusercontent.com/MRakesh8/Jarvis-AI/main",
).rstrip("/")
_GITHUB_RAW_BASE = os.environ.get(
    "GITHUB_RAW_BASE",
    f"{_GITHUB_RAW_ROOT}/mobile_app",
).rstrip("/")
_RELAY_APK_CACHE: dict[str, Any] = {"ts": 0.0, "info": None, "apk_bytes": None}


def _first_existing(*paths: Path) -> Path:
    for p in paths:
        if p.exists() and p.is_file():
            return p
    return paths[0]


async def _fetch_relay_apk_info(force: bool = False) -> dict[str, Any]:
    now = time.time()
    if not force and _RELAY_APK_CACHE["info"] is not None and (now - _RELAY_APK_CACHE["ts"]) < 60.0:
        return dict(_RELAY_APK_CACHE["info"])

    # 1. Local repo fallback (dev/test) — prefer front "Android App APK" folder, fallback to mobile_app/
    repo_root = Path(__file__).resolve().parent.parent
    front_dir = repo_root / "Android App APK"
    legacy_dir = repo_root / "mobile_app" / "app" / "build" / "outputs" / "apk" / "debug"
    local_apk = _first_existing(front_dir / "app-debug.apk", legacy_dir / "app-debug.apk")
    local_meta = _first_existing(front_dir / "output-metadata.json", legacy_dir / "output-metadata.json")
    local_notes = _first_existing(front_dir / "release_notes.json", repo_root / "mobile_app" / "release_notes.json")
    if local_apk.exists() and local_apk.is_file():
        apk_bytes = local_apk.read_bytes()
        meta = json.loads(local_meta.read_text(encoding="utf-8")) if local_meta.exists() else {}
        notes_data = json.loads(local_notes.read_text(encoding="utf-8")) if local_notes.exists() else {}
        el = (meta.get("elements") or [{}])[0]
        info = {
            "available": True,
            "sha256": hashlib.sha256(apk_bytes).hexdigest(),
            "size": len(apk_bytes),
            "mtime_ms": int(local_apk.stat().st_mtime * 1000),
            "version_code": int(el.get("versionCode") or 1),
            "version_name": str(el.get("versionName") or "1.0.0"),
            "release_notes": notes_data.get("notes") or [],
            "download_url": "/api/relay/app-apk",
            "source": "local",
        }
        _RELAY_APK_CACHE["ts"] = now
        _RELAY_APK_CACHE["info"] = info
        _RELAY_APK_CACHE["apk_bytes"] = apk_bytes
        return dict(info)

    # 2. Fetch latest APK & metadata from GitHub raw (for Render)
    front_raw_base = f"{_GITHUB_RAW_ROOT}/Android%20App%20APK"
    async with httpx.AsyncClient(timeout=25.0, follow_redirects=True) as client:
        r_meta = await client.get(f"{front_raw_base}/output-metadata.json")
        use_front = r_meta.status_code == 200
        if not use_front:
            r_meta = await client.get(f"{_GITHUB_RAW_BASE}/app/build/outputs/apk/debug/output-metadata.json")
        if r_meta.status_code != 200:
            return {"available": False, "error": f"Metadata HTTP {r_meta.status_code}"}
        meta = r_meta.json()
        el = (meta.get("elements") or [{}])[0]
        ver_code = int(el.get("versionCode") or 1)
        ver_name = str(el.get("versionName") or "1.0.0")

        notes: list[str] = []
        try:
            notes_url = f"{front_raw_base}/release_notes.json" if use_front else f"{_GITHUB_RAW_BASE}/release_notes.json"
            r_notes = await client.get(notes_url)
            if r_notes.status_code != 200 and use_front:
                r_notes = await client.get(f"{_GITHUB_RAW_BASE}/release_notes.json")
            if r_notes.status_code == 200:
                notes = r_notes.json().get("notes") or []
        except Exception:
            pass

        apk_url = f"{front_raw_base}/app-debug.apk" if use_front else f"{_GITHUB_RAW_BASE}/app/build/outputs/apk/debug/app-debug.apk"
        r_apk = await client.get(apk_url)
        if r_apk.status_code != 200 and use_front:
            r_apk = await client.get(f"{_GITHUB_RAW_BASE}/app/build/outputs/apk/debug/app-debug.apk")
        if r_apk.status_code != 200:
            return {"available": False, "error": f"APK HTTP {r_apk.status_code}"}
        apk_bytes = r_apk.content
        info = {
            "available": True,
            "sha256": hashlib.sha256(apk_bytes).hexdigest(),
            "size": len(apk_bytes),
            "mtime_ms": int(now * 1000),
            "version_code": ver_code,
            "version_name": ver_name,
            "release_notes": notes,
            "download_url": "/api/relay/app-apk",
            "source": "github",
        }
        _RELAY_APK_CACHE["ts"] = now
        _RELAY_APK_CACHE["info"] = info
        _RELAY_APK_CACHE["apk_bytes"] = apk_bytes
        return dict(info)


@app.get("/api/relay/app-version")
async def relay_app_version(req: Request, force: int = 0):
    ok, code = _auth_request(req)
    if not ok:
        return JSONResponse({"error": "Unauthorized"}, status_code=code)
    try:
        info = await _fetch_relay_apk_info(force=bool(force))
        return JSONResponse(info)
    except Exception as exc:
        return JSONResponse({"available": False, "error": str(exc)}, status_code=500)


@app.get("/api/relay/app-apk")
async def relay_app_apk(req: Request, token: str = ""):
    ok, code = _auth_request(req)
    if not ok and not _valid_token(token):
        return JSONResponse({"error": "Unauthorized"}, status_code=code)
    if _RELAY_APK_CACHE["apk_bytes"] is None:
        await _fetch_relay_apk_info(force=True)
    apk_bytes = _RELAY_APK_CACHE.get("apk_bytes")
    if not apk_bytes:
        return JSONResponse({"error": "APK unavailable"}, status_code=404)
    from fastapi.responses import Response
    return Response(
        content=apk_bytes,
        media_type="application/vnd.android.package-archive",
        headers={"Content-Disposition": 'attachment; filename="JarvisAI-Update.apk"'},
    )
