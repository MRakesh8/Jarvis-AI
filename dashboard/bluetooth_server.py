"""
dashboard/bluetooth_server.py — Nearby Bluetooth RFCOMM control server for JARVIS.

Allows an authenticated Android phone running Jarvis AI to send commands and
input signals over Bluetooth RFCOMM (channel 4) when nearby, even without Wi-Fi.
Gracefully sleeps and retries if the laptop's Bluetooth radio is off.
"""
from __future__ import annotations

import asyncio
import json
import socket
import threading
import time
from typing import Any, Callable, Optional


BT_CHANNEL = 4


class BluetoothControlServer:
    """Background RFCOMM socket server accepting authenticated JSON-line commands."""

    def __init__(
        self,
        *,
        valid_token_fn: Callable[[str], bool],
        on_command_fn: Callable[[str], None],
        on_input_fn: Callable[[dict[str, Any]], dict[str, Any]],
        log_fn: Callable[[str], None] = print,
        channel: int = BT_CHANNEL,
    ):
        self._valid_token = valid_token_fn
        self._on_command = on_command_fn
        self._on_input = on_input_fn
        self._log = log_fn
        self.channel = channel
        self._stop = threading.Event()
        self._thread: Optional[threading.Thread] = None
        self.listening = False
        self.last_error = ""

    def start(self) -> None:
        if not hasattr(socket, "AF_BLUETOOTH"):
            self.last_error = "AF_BLUETOOTH not supported on this Python build"
            return
        if self._thread and self._thread.is_alive():
            return
        self._stop.clear()
        self._thread = threading.Thread(target=self._run, name="jarvis-bt-rfcomm", daemon=True)
        self._thread.start()

    def stop(self) -> None:
        self._stop.set()
        self.listening = False

    def _run(self) -> None:
        while not self._stop.is_set():
            srv = None
            try:
                srv = socket.socket(socket.AF_BLUETOOTH, socket.SOCK_STREAM, socket.BTPROTO_RFCOMM)
                srv.settimeout(2.0)
                srv.bind(("00:00:00:00:00:00", self.channel))
                srv.listen(2)
                self.listening = True
                self.last_error = ""
                self._log(f"[Bluetooth] RFCOMM server listening on channel {self.channel}.")
                while not self._stop.is_set():
                    try:
                        conn, addr = srv.accept()
                        threading.Thread(
                            target=self._handle_client,
                            args=(conn, addr),
                            daemon=True,
                        ).start()
                    except socket.timeout:
                        continue
            except OSError as exc:
                self.listening = False
                self.last_error = str(exc)
                # Bluetooth radio may be off; retry quietly every 15s
                for _ in range(15):
                    if self._stop.is_set():
                        break
                    time.sleep(1.0)
            except Exception as exc:
                self.listening = False
                self.last_error = str(exc)
                time.sleep(10.0)
            finally:
                if srv is not None:
                    try:
                        srv.close()
                    except Exception:
                        pass

    def _handle_client(self, conn: socket.socket, addr: Any) -> None:
        authed = False
        buf = ""
        try:
            conn.settimeout(30.0)
            while not self._stop.is_set():
                chunk = conn.recv(4096)
                if not chunk:
                    break
                buf += chunk.decode("utf-8", errors="replace")
                while "\n" in buf:
                    line, buf = buf.split("\n", 1)
                    line = line.strip()
                    if not line:
                        continue
                    try:
                        msg = json.loads(line)
                    except Exception:
                        conn.sendall(b'{"ok":false,"error":"invalid json"}\n')
                        continue

                    if not authed:
                        tok = str(msg.get("auth") or "").strip()
                        if self._valid_token(tok):
                            authed = True
                            conn.sendall(b'{"ok":true,"msg":"authenticated"}\n')
                        else:
                            conn.sendall(b'{"ok":false,"error":"unauthorized"}\n')
                            return
                        continue

                    mtype = str(msg.get("type") or "").lower()
                    if mtype == "ping":
                        conn.sendall(b'{"ok":true,"type":"pong"}\n')
                    elif mtype == "command":
                        text = str(msg.get("text") or "").strip()
                        if text:
                            self._on_command(text)
                        conn.sendall(b'{"ok":true,"queued":true}\n')
                    elif mtype == "input":
                        payload = msg.get("payload") or {}
                        res = self._on_input(payload)
                        conn.sendall((json.dumps(res) + "\n").encode("utf-8"))
                    else:
                        conn.sendall(b'{"ok":false,"error":"unknown type"}\n')
        except Exception:
            pass
        finally:
            try:
                conn.close()
            except Exception:
                pass
