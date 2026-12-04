"""Open the overlay in headless Chrome, capture console errors and page state.

Usage: python tools/probe_overlay.py [url] [--screenshot out.png]
"""

from __future__ import annotations

import asyncio
import base64
import json
import os
import subprocess
import sys
import tempfile
import urllib.request

import websockets

CHROME = [
    r"C:/Program Files/Google/Chrome/Application/chrome.exe",
    r"C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe",
]


def http_json(url: str):
    with urllib.request.urlopen(url, timeout=5) as r:
        return json.loads(r.read().decode())


async def main(url: str, shot: str | None) -> int:
    exe = next((c for c in CHROME if os.path.exists(c)), None)
    if not exe:
        print("no chrome")
        return 2
    port = 9344
    proc = subprocess.Popen(
        [exe, "--headless=new", "--no-sandbox", "--disable-gpu", "--hide-scrollbars",
         f"--remote-debugging-port={port}", f"--user-data-dir={tempfile.mkdtemp(prefix='ovl-')}",
         "--window-size=1920,1080", url],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
    try:
        pages = []
        for _ in range(60):
            await asyncio.sleep(0.25)
            try:
                pages = [p for p in http_json(f"http://127.0.0.1:{port}/json/list") if p["type"] == "page"]
                if pages:
                    break
            except Exception:
                continue
        if not pages:
            print("no page target")
            return 3
        page = pages[0]
        print("target:", page.get("url"))

        async with websockets.connect(page["webSocketDebuggerUrl"], max_size=16 << 20) as ws:
            logs: list[str] = []
            seq = 0

            async def call(method, params=None):
                nonlocal seq
                seq += 1
                mine = seq
                await ws.send(json.dumps({"id": mine, "method": method, "params": params or {}}))
                while True:
                    raw = json.loads(await ws.recv())
                    if raw.get("method") == "Runtime.consoleAPICalled":
                        texts = " ".join(str(a.get("value", a.get("description", "")))
                                         for a in raw["params"]["args"])
                        logs.append(f"[{raw['params']['type']}] {texts}")
                    elif raw.get("method") == "Runtime.exceptionThrown":
                        d = raw["params"]["exceptionDetails"]
                        logs.append(f"[EXC] {d.get('text')} "
                                    f"{(d.get('exception') or {}).get('description', '')[:400]}")
                    if raw.get("id") == mine:
                        return raw

            await call("Runtime.enable")
            await call("Log.enable")
            await asyncio.sleep(9)

            expr = """(() => {
                const once = (s) => document.querySelector(s);
                return JSON.stringify({
                  badge: (document.body.innerText.match(/LIVE|MOCK|RECONNECTING|CONNECTING/) || ['?'])[0],
                  logLines: document.querySelectorAll('.log-line').length,
                  rows: document.querySelectorAll('tr').length,
                  metricText: (once('.telemetry') || document.body).innerText.slice(0, 200)
                });
            })()"""
            res = await call("Runtime.evaluate", {"expression": expr, "returnByValue": True})
            print("STATE:", (res.get("result") or {}).get("result", {}).get("value"))

            if shot:
                res = await call("Page.captureScreenshot", {"format": "png"})
                data = (res.get("result") or {}).get("data")
                if data:
                    open(shot, "wb").write(base64.b64decode(data))
                    print("screenshot:", shot)
            print("--- console ---")
            for line in logs[-30:]:
                print(line)
        return 0
    finally:
        proc.terminate()


if __name__ == "__main__":
    u = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8766/"
    s = sys.argv[sys.argv.index("--screenshot") + 1] if "--screenshot" in sys.argv else None
    sys.exit(asyncio.run(main(u, s)))
