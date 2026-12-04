"""Diagnose why the model keeps repeating one action.

Runs the same real Genshin frame through several history layouts and prints the
action each time, so the cause (fake seed history vs. model passivity vs. prompt
mode) can be told apart instead of guessed.

    .venv\\Scripts\\python.exe tools/diagnose_w.py [--frame tmp/genshin_wgc3.png]
"""

from __future__ import annotations

import argparse
import base64
import os
import sys

import cv2

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from live.capture import Capture          # noqa: E402
from live.config import Config            # noqa: E402
from live.context import History          # noqa: E402
from live.model import LlamaClient        # noqa: E402
from live.agent import (                  # noqa: E402
    STOP_SEQUENCES, _summary, first_action_block, load_prompts,
)
from lumine2_client.model.action_protocol import parse_output   # noqa: E402


def encode(path: str, width: int) -> str:
    frame = cv2.imread(path)
    if frame is None:
        raise SystemExit(f"cannot read {path}")
    b64, _ = Capture.prepare(frame, width, 82)
    return b64


def run(client, system, frames, label, seed=None, steps=4):
    hist = History(system, max_frames=10, max_episodes=0, overflow_reset=True)
    if seed:
        for _ in range(seed[0]):
            hist.commit(frames[0], seed[1], "")
    print(f"\n### {label}")
    for i in range(steps):
        b64 = frames[min(i, len(frames) - 1)]
        text, info = client.complete(hist.build(b64), stop=STOP_SEQUENCES)
        block = first_action_block(text)
        try:
            thought, actions = parse_output(block)
            summary = _summary(actions) or "(empty)"
            mouse = actions[0][0] if actions else None
        except ValueError as exc:
            summary, mouse, thought = f"PARSE-FAIL {exc}", None, ""
        print(f"  step{i}: keys={summary!r:16} mouse={mouse} thought={thought[:40]!r} "
              f"tokens={info.get('output_tokens')}")
        hist.commit(b64, text, thought)


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--frame", default=os.path.join(ROOT, "tmp", "genshin_wgc3.png"))
    ap.add_argument("--width", type=int, default=None)
    ap.add_argument("--url", default=None)
    args = ap.parse_args()

    cfg = Config.load()
    width = args.width or cfg.capture.input_width
    client = LlamaClient(args.url or cfg.model.url, cfg.model.name, max_tokens=160, timeout_s=60)
    system = load_prompts(cfg.game.instruction, 0, cfg.game.extra_prompt)

    b64 = encode(args.frame, width)
    frames = [b64]
    print(f"frame={args.frame} width={width} seed_configured={cfg.loop.seed_turns}")

    seed_action = (cfg.loop.seed_action or "").strip()
    run(client, system, frames, "A 无历史、无 seed", steps=3)
    run(client, system, frames, f"B 当前配置：{cfg.loop.seed_turns} 轮 seed 历史",
        seed=(cfg.loop.seed_turns, seed_action), steps=3)
    run(client, system, frames, "C 只跑 1 轮 seed", seed=(1, seed_action), steps=3)
    return 0


if __name__ == "__main__":
    sys.exit(main())
