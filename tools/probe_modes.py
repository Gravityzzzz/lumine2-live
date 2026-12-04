"""Test the prompt-mode x thinking-flag matrix that the empty action hides.

load_prompts() splices in modes/reasoning.txt ("Adaptive Thinking") while the
request forces chat_template_kwargs.enable_thinking = False. That is a mode the
model never sees in training, so it may fall back to the pure no-op.

    .venv\\Scripts\\python.exe tools\\probe_modes.py [--frame ...] [--steps 2]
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
    STOP_SEQUENCES, _summary, first_action_block,
)
from lumine2_client.model.action_protocol import parse_output   # noqa: E402

PROMPT_DIR = os.path.join(ROOT, "vendor", "lumine2-client", "client", "prompts")


def build(mode_file: str, instruction: str, episodes: int) -> str:
    with open(os.path.join(PROMPT_DIR, "games", "genshin_impact_cn.txt"), encoding="utf-8") as fh:
        game = fh.read().strip()
    with open(os.path.join(PROMPT_DIR, "modes", mode_file), encoding="utf-8") as fh:
        mode = fh.read().strip()
    mode = mode.replace("<instruction>", instruction).replace("<history_rounds>", str(episodes))
    return game + "\n\n" + mode


def ask(cli, messages, thinking: bool, max_tokens: int):
    payload = {
        "model": cli.model,
        "messages": messages,
        "max_tokens": max_tokens,
        "temperature": 0.0,
        "top_p": 1.0,
        "stream": False,
        "cache_prompt": True,
        "id_slot": 0,
        "stop": STOP_SEQUENCES,
        "chat_template_kwargs": {"enable_thinking": thinking},
    }
    resp = cli.session.post(f"{cli.base}/v1/chat/completions", json=payload,
                            timeout=(5, 180))
    if resp.status_code != 200:
        return None, {"http": resp.status_code, "body": resp.text[:200]}
    data = resp.json()
    choice = (data.get("choices") or [{}])[0] or {}
    usage = data.get("usage") or {}
    return (choice.get("message") or {}).get("content") or "", {
        "tokens": usage.get("completion_tokens"), "finish": choice.get("finish_reason"),
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--frame", default=os.path.join(ROOT, "tmp", "genshin_wgc3.png"))
    ap.add_argument("--width", type=int, default=None)
    ap.add_argument("--steps", type=int, default=2)
    args = ap.parse_args()

    cfg = Config.load()
    width = args.width or cfg.capture.input_width
    cli = LlamaClient(cfg.model.url, cfg.model.name, max_tokens=160, timeout_s=180)

    frame = cv2.imread(args.frame)
    if frame is None:
        raise SystemExit(f"cannot read {args.frame}")
    b64, _ = Capture.prepare(frame, width, 82)
    print(f"frame={args.frame} width={width} steps={args.steps}")

    combos = [
        ("reasoning", True,  "P1 game+reasoning, thinking OFF (= today)"),
        ("instant",   False, "P2 game+instant,   thinking OFF"),
        ("reasoning", False, "P3 game+reasoning, thinking ON"),
        ("instant",   True,  "P4 game+instant,   thinking ON"),
    ]
    for idx, (mode_file, thinking, label) in enumerate(combos):
        system = build(mode_file + ".txt", cfg.game.instruction, cfg.loop.episodes)
        print(f"\n### {label}  (system {len(system)} chars)")
        hist = History(system, max_frames=10, max_episodes=0, overflow_reset=True)
        for step in range(args.steps):
            messages = hist.build(b64)
            text, info = ask(cli, messages, thinking, 512)
            if text is None:
                print(f"  step{step}: FAILED {info}")
                break
            try:
                thought, actions = parse_output(first_action_block(text))
                summary = _summary(actions) or "(empty)"
                mouse = actions[0][0] if actions else None
            except ValueError as exc:
                summary, mouse, thought = f"PARSE-FAIL {exc}", None, ""
            has_think = "<think>" in text
            print(f"  step{step}: keys={summary!r} mouse={mouse} tokens={info.get('tokens')} "
                  f"think_tag={has_think} thought={thought[:50]!r}")
            print(f"      raw={text[:240]!r}")
            hist.commit(b64, text, thought)
    return 0


if __name__ == "__main__":
    sys.exit(main())
