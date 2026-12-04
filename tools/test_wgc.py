"""Verify the WGC backend really captures a covered window.

Opens two Chromium app windows full of colour, captures the first by handle,
then covers it with the second and checks the captured pixels did not change.

    .venv\\Scripts\\python.exe tools\\test_wgc.py
"""

from __future__ import annotations

import os
import subprocess
import sys
import time
import urllib.parse

import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from live import win                      # noqa: E402
from live.capture import Capture          # noqa: E402

CHROME = next((c for c in (
    r"C:/Program Files/Google/Chrome/Application/chrome.exe",
    r"C:/Program Files (x86)/Microsoft/Edge/Application/msedge.exe",
) if os.path.exists(c)), None)


def page(title: str, colour: str, pos: str) -> str:
    html = (f"<title>{title}</title><body style='margin:0;background:{colour}'>"
            f"<h1 style='font:48px sans-serif;color:#fff'>{title}</h1></body>")
    return f"data:text/html,{urllib.parse.quote(html)}"


def launch(title: str, colour: str, x: int, y: int) -> subprocess.Popen:
    return subprocess.Popen(
        [CHROME, f"--app={page(title, colour, '')}", "--window-size=700,500",
         f"--window-position={x},{y}", "--new-window", "--no-first-run",
         "--user-data-dir=" + os.path.join(os.path.dirname(__file__), "..", "tmp", f"wgc-{title}")],
        stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)


def wait_window(title: str, timeout: float = 20.0):
    deadline = time.time() + timeout
    while time.time() < deadline:
        hit = win.find_by_title(title)
        if hit:
            return hit[0]
        time.sleep(0.3)
    return None


def dominant(frame: np.ndarray) -> tuple:
    small = frame[::20, ::20].reshape(-1, 3).mean(axis=0)
    return tuple(int(v) for v in small)


def main() -> int:
    if CHROME is None:
        print("no chrome")
        return 2
    red = launch("RED1", "#c81e1e", 80, 80)
    hwnd = wait_window("RED1")
    if not hwnd:
        print("red window not found")
        red.terminate()
        return 3
    print("red hwnd:", hwnd)

    cap = Capture("chrome.exe", obs_fps=5, backend="wgc")
    cap.attach(hwnd)
    cap.start()
    time.sleep(3.0)
    f1, ts1, seq1 = cap.latest()
    b1 = dominant(f1) if f1 is not None else None
    print("backend:", cap.active_backend, "| covered=False | frame:", f1.shape if f1 is not None else None,
          "| mean BGR:", b1, "| err:", cap.error)

    blue = launch("BLUE1", "#1e1ec8", 60, 60)
    bh = wait_window("BLUE1")
    if bh:
        win.user32.SetForegroundWindow(bh)
    time.sleep(3.0)
    f2, ts2, seq2 = cap.latest()
    b2 = dominant(f2) if f2 is not None else None
    print("covered=True  | mean BGR:", b2, "| new frames:", seq2 - seq1)

    ok = (b1 is not None and b2 is not None
          and b1[2] > 90 and b2[2] > 90          # still red (BGR: R is index 2)
          and b2[0] < 120)                        # not blue
    print("\nRESULT:", "PASS - covered window still captured" if ok else "FAIL")
    cap.stop()
    for p in (red, blue):
        try:
            p.terminate()
        except Exception:
            pass
    return 0 if ok else 1


if __name__ == "__main__":
    sys.exit(main())
