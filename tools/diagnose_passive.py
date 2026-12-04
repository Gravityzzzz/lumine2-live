"""Second pass: why is the model passive without a seed?

Varies resolution and instruction on the same real frame. No history is used, so
whatever it outputs comes from the picture and the prompt alone.
"""

from __future__ import annotations

import argparse
import os
import sys

import cv2

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from live.capture import Capture                                    # noqa: E402
from live.config import Config                                      # noqa: E402
from live.model import LlamaClient                                  # noqa: E402
from live.agent import (                                            # noqa: E402
    STOP_SEQUENCES, _summary, first_action_block, load_prompts,
)
from lumine2_client.model.action_protocol import parse_output       # noqa: E402


def build(frame_path: str, width: int) -> str:
    frame = cv2.imread(frame_path)
    b64, _ = Capture.prepare(frame, width, 82)
    return b64


def ask(client, system, b64, label):
    messages = [
        {"role": "system", "content": system},
        {"role": "user", "content": [LlamaClient.image_part(b64)]},
    ]
    text, info = client.complete(messages, stop=STOP_SEQUENCES)
    block = first_action_block(text)
    try:
        thought, actions = parse_output(block)
        out = f"keys={_summary(actions)!r:14} mouse={actions[0][0] if actions else None}"
    except ValueError as exc:
        out = f"PARSE-FAIL {exc}"
        thought = ""
    print(f"  {label:32} {out:44} thought={thought[:36]!r} tok={info.get('output_tokens')}")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--frame", default=os.path.join(ROOT, "tmp", "genshin_wgc3.png"))
    args = ap.parse_args()

    cfg = Config.load()
    client = LlamaClient(cfg.model.url, cfg.model.name, max_tokens=160, timeout_s=60)

    prompts = [
        ("推进游戏主线剧情", cfg.game.instruction),
        ("和凯瑟琳对话领取委托", "走到凯瑟琳面前按 F 和她对话"),
        ("向前走离开这里", "向前走，离开当前区域"),
    ]

    for width in (1280, 896):
        b64 = build(args.frame, width)
        print(f"\n=== width={width} ===")
        for label, instruction in prompts:
            system = load_prompts(instruction, 0, cfg.game.extra_prompt)
            ask(client, system, b64, label)
    return 0


if __name__ == "__main__":
    sys.exit(main())
