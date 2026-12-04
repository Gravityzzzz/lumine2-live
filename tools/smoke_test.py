"""One-shot smoke test: capture the screen, ask Lumine2 for an action, print it raw."""

from __future__ import annotations

import base64
import json
import os
import sys
import time

import cv2
import numpy as np

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

from live.agent import load_prompts          # noqa: E402
from live.capture import Capture            # noqa: E402
from live.model import LlamaClient          # noqa: E402


def grab_screen() -> np.ndarray:
    from mss import mss
    with mss() as sct:
        monitor = sct.monitors[1]
        raw = sct.grab(monitor)
        return np.asarray(raw, dtype=np.uint8)[:, :, :3]


def main() -> int:
    url = sys.argv[1] if len(sys.argv) > 1 else "http://127.0.0.1:8099"
    image_path = sys.argv[2] if len(sys.argv) > 2 else None

    if image_path:
        frame = cv2.imread(image_path)
        if frame is None:
            print(f"cannot read {image_path}")
            return 2
    else:
        frame = grab_screen()

    b64, encode_ms = Capture.prepare(frame, 1280, 82)
    print(f"frame {frame.shape[1]}x{frame.shape[0]} -> jpeg {len(b64) * 3 // 4 // 1024} KB in {encode_ms:.1f} ms")

    system = load_prompts("推进游戏主线剧情，逐步探索和解锁地图", 3)
    client = LlamaClient(url, "Lumine2", max_tokens=192, timeout_s=120)
    print("health:", client.health())

    t0 = time.perf_counter()
    text, info = client.complete([
        {"role": "system", "content": system},
        {"role": "user", "content": [LlamaClient.image_part(b64)]},
    ])
    wall = (time.perf_counter() - t0) * 1000.0
    print(f"wall {wall:.0f} ms | {json.dumps(info, ensure_ascii=False)}")
    print("--- raw output ---")
    print(text)

    from live.agent import parse_output  # noqa: E402
    try:
        thought, actions = parse_output(text)
        print(f"--- parsed ---\nthought={thought!r}\nslices={len(actions)}")
        for (dx, dy, wheel), keys in actions:
            print(f"  mouse=({dx},{dy},{wheel}) keys={keys}")
    except ValueError as exc:
        print(f"--- parse FAILED: {exc}")
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
