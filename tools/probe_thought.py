"""Roll the forced-thought fix out over several steps (correct prefill).

The prefill only works when the assistant message is actually appended:
chat_template_kwargs alone is ignored.

    .venv\\Scripts\\python.exe tools\\probe_thought.py --url http://127.0.0.1:8099
"""

from __future__ import annotations

import argparse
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

PREFILL = "<|thought_start|>"


def ask(cli, messages, max_tokens=320):
    payload = {
        "model": cli.model,
        "messages": messages + [{"role": "assistant", "content": PREFILL}],
        "max_tokens": max_tokens, "temperature": 0.0, "top_p": 1.0, "stream": False,
        "cache_prompt": True, "id_slot": 0, "stop": STOP_SEQUENCES,
        "chat_template_kwargs": {"enable_thinking": False,
                                 "add_generation_prompt": False,
                                 "continue_final_message": True},
    }
    resp = cli.session.post(f"{cli.base}/v1/chat/completions", json=payload, timeout=(5, 240))
    if resp.status_code != 200:
        return None
    data = resp.json()
    return ((data.get("choices") or [{}])[0].get("message") or {}).get("content") or ""


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default=None)
    ap.add_argument("--steps", type=int, default=8)
    args = ap.parse_args()

    cfg = Config.load()
    cli = LlamaClient(args.url or cfg.model.url, cfg.model.name, timeout_s=240)
    system = load_prompts(cfg.game.instruction, cfg.loop.episodes, cfg.game.extra_prompt)

    names = ["genshin_wgc3.png", "game_t1.png", "game_t2.png", "play_now.png"]
    frames = []
    for name in names:
        img = cv2.imread(os.path.join(ROOT, "tmp", name))
        if img is not None:
            frames.append(Capture.prepare(img, cfg.capture.input_width, 82)[0])

    hist = History(system, max_frames=10, max_episodes=0, overflow_reset=True)
    seen = []
    for step in range(args.steps):
        b64 = frames[step % len(frames)]
        text = ask(cli, hist.build(b64))
        if text is None:
            print(f"step{step}: HTTP FAILED")
            break
        try:
            thought, actions = parse_output(first_action_block(text))
            summary, mouse = _summary(actions) or "(empty)", (actions[0][0] if actions else None)
        except ValueError as exc:
            thought, summary, mouse = "", f"PARSE-FAIL {exc}", None
        seen.append(summary)
        print(f"step{step}: keys={summary!r:26} mouse={mouse} thought_len={len(thought)}")
        if thought:
            print(f"    thought={thought[:100]!r}")
        reply = first_action_block(text)
        hist.commit(b64, reply, thought)
    kinds = len({s for s in seen if s != "(empty)"})
    print(f"\ndistinct non-empty actions: {kinds} of {args.steps}; sequence={seen}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
