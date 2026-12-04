"""Official-style Adaptive Thinking: think only when needed, act otherwise.

Step 0 (and every --think-every steps) is forced into the thinking channel, which
deposits a plan in the history. The steps in between run action-only and are
timed separately, so the cost of "only think at key moments" can be measured
instead of assumed.

    .venv\\Scripts\\python\\ Scripts... python tools/probe_adaptive.py --steps 12 --think-every 6
"""

from __future__ import annotations

import argparse
import os
import statistics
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


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--steps", type=int, default=12)
    ap.add_argument("--think-every", type=int, default=6)
    ap.add_argument("--width", type=int, default=None)
    args = ap.parse_args()

    cfg = Config.load()
    width = args.width or cfg.capture.input_width
    cli = LlamaClient(cfg.model.url, cfg.model.name, max_tokens=cfg.model.max_tokens, timeout_s=120)
    hist = History(load_prompts(cfg.game.instruction, cfg.loop.episodes, cfg.game.extra_prompt),
                   max_frames=cfg.loop.history_frames, max_episodes=cfg.loop.episodes)
    names = ["genshin_wgc3.png", "game_t1.png", "game_t2.png", "play_now.png"]
    frames = [cv2.imread(os.path.join(ROOT, "tmp", n)) for n in names]
    print(f"steps={args.steps} think_every={args.think_every} width={width}")
    print("step  mode    keys           out_tok  prefill_ms  decode_ms  total_ms")
    rows = []
    for i in range(args.steps):
        think = (i % args.think_every == 0)
        b64, _ = Capture.prepare(frames[i % len(frames)], width, cfg.capture.jpeg_quality)
        text, info = cli.complete(hist.build(b64), stop=STOP_SEQUENCES,
                                  prefill="<|thought_start|>" if think else None)
        thought, actions = parse_output(first_action_block(text))
        keys = _summary(actions) or "(empty)"
        total = info.get("latency_ms") or 0
        rows.append({"think": think, "empty": not keys.strip("()").strip() or keys == "(empty)", "total": total})
        print(f"{i:4d}  {'think' if think else 'act  '}   {keys:14s} {info.get('output_tokens'):8} "
              f"{info.get('prompt_ms') or 0:11.0f} {info.get('decode_ms') or 0:10.0f} {total:9.1f}")
        hist.commit(b64, first_action_block(text), thought)

    for label, group in (("think", [r for r in rows if r["think"]]),
                         ("act", [r for r in rows if not r["think"]])):
        if group:
            t = sorted(r["total"] for r in group)
            print(f"\n{label:5s} n={len(group):2d} p50={statistics.median(t):7.1f} ms  "
                  f"empty={sum(r['empty'] for r in group)}/{len(group)}")
    allt = sorted(r["total"] for r in rows)
    print(f"all   n={len(rows):2d} p50={statistics.median(allt):7.1f} ms")
    return 0


if __name__ == "__main__":
    sys.exit(main())
