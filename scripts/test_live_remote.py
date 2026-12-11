import asyncio
import json
import re
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

import httpx
import websockets
from dashboard.server import DashboardServer

async def test_live_server():
    server = DashboardServer()
    serve_task = asyncio.create_task(server.serve())
    await asyncio.sleep(2)

    try:
        # 1. Check status
        st = server.get_status()
        print("Server status:", st)
        assert st["online"] is True
        assert st["ip"] == "172.26.207.52"
        assert st["is_lan"] is True

        # 2. Key generation
        key = server.new_key()
        url = server.get_url()
        auto_url = f"{url}/auto-login?key={key}"
        print("Generated Key:", key)
        print("Generated URL:", url)
        print("Auto-login URL:", auto_url)

        async with httpx.AsyncClient() as client:
            # 3. HTTP GET to login page over reachable LAN IP
            resp = await client.get("http://172.26.207.52:8000/login", timeout=5.0)
            assert resp.status_code == 200
            html = resp.text
            assert 'maxlength="12"' in html
            print("HTTP GET /login over 172.26.207.52:8000 -> 200 OK")

            # 4. HTTP GET to auto-login over LAN IP
            resp_auto = await client.get(auto_url, timeout=5.0)
            assert resp_auto.status_code == 200
            auto_html = resp_auto.text
            assert "sessionStorage.setItem" in auto_html
            print("HTTP GET /auto-login over 172.26.207.52:8000 -> 200 OK")
            m = re.search(r"sessionStorage\.setItem\('jarvis_token','([^']+)'\)", auto_html)
            assert m is not None
            tok = m.group(1)

            # 5. Second GET to auto-login (grace period test)
            resp_auto2 = await client.get(auto_url, timeout=5.0)
            assert resp_auto2.status_code == 200
            auto_html2 = resp_auto2.text
            m2 = re.search(r"sessionStorage\.setItem\('jarvis_token','([^']+)'\)", auto_html2)
            assert m2 is not None
            tok2 = m2.group(1)
            assert tok == tok2
            print("HTTP GET /auto-login 2nd request (grace period) -> 200 OK matching token")

            # 6. HTTP GET to index page (verifying injected IP)
            resp_idx = await client.get("http://172.26.207.52:8000/", timeout=5.0)
            assert resp_idx.status_code == 200
            assert "172.26.207.52:8000" in resp_idx.text
            print("HTTP GET / over 172.26.207.52:8000 -> 200 OK with correct LAN IP")

        # 7. WebSocket over LAN IP
        ws_url = f"ws://172.26.207.52:8000/ws?token={tok}"
        async with websockets.connect(ws_url) as ws:
            print("WebSocket connected to ws://172.26.207.52:8000/ws")
            await ws.send(json.dumps({"type": "command", "text": "Hello Jarvis from Remote Test"}))
            cmd = await asyncio.wait_for(server._command_queue.get(), timeout=2.0)
            assert cmd == "Hello Jarvis from Remote Test"
            print("WebSocket command received by server:", repr(cmd))

        print("\nALL LIVE SERVER TESTS ON 172.26.207.52:8000 PASSED SUCCESSFULLY!")
    finally:
        serve_task.cancel()
        try:
            await serve_task
        except asyncio.CancelledError:
            pass

if __name__ == "__main__":
    asyncio.run(test_live_server())
