"""Does the frame framing matter?

The official client stretches every capture to exactly 1280x720
(process_frame -> cv2.resize). The agent pads to 16:9 and shrinks to 896 wide,
which leaves black bars and a different scale than anything in training.

    .venv\\Scripts\\python.exe tools\\probe_framing.py
"""

from __future__ import annotations

import base64
import os
import sys

import cv2

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from live.config import Config            # noqa: E402
from live.model import LlamaClient        # noqa: E402
from live.agent import (                  # noqa: E402
    STOP_SEQUENCES, _summary, first_action_block, load_prompts,
)
from lumine2_client.model.action_protocol import parse_output   # noqa: E402


def stretch_jpeg(frame, width, height, quality):
    resized = cv2.resize(frame, (width, height), interpolation=cv2.INTER_LINEAR)
    ok, buf = cv2.imencode(".jpg", resized, [int(cv2.IMWRITE_JPEG_QUALITY), quality])
    if not ok:
        raise RuntimeError("jpeg encode failed")
    return base64.b64encode(buf.tobytes()).decode("ascii")


def pad_jpeg(frame, width, quality):
    """Same policy as live.capture.Capture.prepare(fit="pad")."""
    height = round(width * 9 / 16)
    h, w = frame.shape[:2]
    scale = min(width / w, height / h)
    inner_w, inner_h = max(1, round(w * scale)), max(1, round(h * scale))
    resized = cv2.resize(frame, (inner_w, inner_h), interpolation=cv2.INTER_LINEAR)
    canvas = cv2.copyMakeBorder(resized, (height - inner_h) // 2, height - inner_h - (height - inner_h) // 2,
                                (width - inner_w) // 2, width - inner_w - (width - inner_w) // 2,
                                cv2.BORDER_CONSTANT, value=(0, 0, 0))
    ok, buf = cv2.imencode(".jpg", canvas, [int(cv2.IMWRITE_JPEG_QUALITY), quality])
    if not ok:
        raise RuntimeError("jpeg encode failed")
    return base64.b64encode(buf.tobytes()).decode("ascii")


def ask(cli, system, b64):
    payload = {
        "model": cli.model,
        "messages": [{"role": "system", "content": system},
                     {"role": "user", "content": [LlamaClient.image_part(b64)]}],
        "max_tokens": 160, "temperature": 0.0, "top_p": 1.0, "stream": False,
        "cache_prompt": True, "id_slot": 0, "stop": STOP_SEQUENCES,
        "chat_template_kwargs": {"enable_thinking": False},
    }
    resp = cli.session.post(f"{cli.base}/v1/chat/completions", json=payload, timeout=(5, 180))
    if resp.status_code != 200:
        return None
    data = resp.json()
    return ((data.get("choices") or [{}])[0].get("message") or {}).get("content") or ""


def classify(text):
    if text is None:
        return "HTTP-FAIL"
    try:
        _, actions = parse_output(first_action_block(text))
        return _summary(actions) or "(empty)"
    except ValueError:
        return "PARSE-FAIL"


def main() -> int:
    cfg = Config.load()
    cli = LlamaClient(cfg.model.url, cfg.model.name, timeout_s=180)
    system = load_prompts(cfg.game.instruction, cfg.loop.episodes, cfg.game.extra_prompt)

    frame = cv2.imread(os.path.join(ROOT, "tmp", "genshin_wgc3.png"))
    print(f"source frame {frame.shape[1]}x{frame.shape[0]}")

    variants = [
        ("896x504  pad    q82  (today)", pad_jpeg(frame, 896, 82)),
        ("1280x720 pad    q82",          pad_jpeg(frame, 1280, 82)),
        ("1280x720 stretch q95 (official)", stretch_jpeg(frame, 1280, 720, 95)),
        ("1280x720 stretch q82",          stretch_jpeg(frame, 1280, 720, 82)),
        ("896x504  stretch q95",          stretch_jpeg(frame, 896, 504, 95)),
    ]
    for label, b64 in variants:
        results = [classify(ask(cli, system, b64)) for _ in range(3)]
        print(f"  {label}: {results}")

    print("\n  raw of the official framing:")
    b64 = stretch_jpeg(frame, 1280, 720, 95)
    for _ in range(2):
        print(f"    {ask(cli, system, b64)!r}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
