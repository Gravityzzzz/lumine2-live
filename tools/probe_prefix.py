"""Probe why Lumine2 answers the pure no-op, and what makes it act.

Observed baseline: "<|action_start|>0 0 0<|action_sep|> x6 <|action_end|>" (14 tok).

Two levers are tested here:
  1. forcing / priming the action prefix (llama-server needs
     chat_template_kwargs.add_generation_prompt=false for continue_final_message)
  2. dropping the stale extra_prompt, which claims the game is sitting in the
     inventory menu while the frame is an ordinary game scene.

    .venv\\Scripts\\python.exe tools\\probe_prefix.py [--frame tmp/genshin_wgc3.png]
"""

from __future__ import annotations

import argparse
import json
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


def ask(cli, messages, *, continue_final=False, max_tokens=160):
    kwargs = {"enable_thinking": False}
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
    }
    if continue_final:
        kwargs["add_generation_prompt"] = False
        payload["continue_final_message"] = True
    payload["chat_template_kwargs"] = kwargs
    resp = cli.session.post(f"{cli.base}/v1/chat/completions", json=payload,
                            timeout=(5, 120))
    if resp.status_code != 200:
        return None, {"http": resp.status_code, "body": resp.text[:200]}
    data = resp.json()
    choice = (data.get("choices") or [{}])[0] or {}
    usage = data.get("usage") or {}
    return (choice.get("message") or {}).get("content") or "", {
        "tokens": usage.get("completion_tokens"), "finish": choice.get("finish_reason"),
    }


def show(label, text, info):
    if text is None:
        print(f"  {label}: FAILED {info}")
        return
    try:
        thought, actions = parse_output(first_action_block(text))
        summary = _summary(actions) or "(empty)"
        mouse = actions[0][0] if actions else None
    except ValueError as exc:
        summary, mouse = f"PARSE-FAIL {exc}", None
    print(f"  {label}: keys={summary!r} mouse={mouse} tokens={info.get('tokens')}")
    print(f"      raw={text!r}")


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--frame", default=os.path.join(ROOT, "tmp", "genshin_wgc3.png"))
    ap.add_argument("--width", type=int, default=None)
    args = ap.parse_args()

    cfg = Config.load()
    width = args.width or cfg.capture.input_width
    cli = LlamaClient(cfg.model.url, cfg.model.name, max_tokens=160, timeout_s=120)

    frame = cv2.imread(args.frame)
    if frame is None:
        raise SystemExit(f"cannot read {args.frame}")
    b64, _ = Capture.prepare(frame, width, 82)
    print(f"frame={args.frame} {frame.shape[1]}x{frame.shape[0]} width={width}")

    system_full = load_prompts(cfg.game.instruction, cfg.loop.episodes, cfg.game.extra_prompt)
    system_bare = load_prompts(cfg.game.instruction, cfg.loop.episodes, "")
    print(f"system: full={len(system_full)} bare={len(system_bare)} (extra_prompt={len(cfg.game.extra_prompt)} chars)")
    print(f"extra_prompt starts: {cfg.game.extra_prompt[:120]!r}")

    def history(system):
        hist = History(system, max_frames=10, max_episodes=0, overflow_reset=True)
        return hist.build(b64)

    msgs_full = history(system_full)
    msgs_bare = history(system_bare)

    print("\n### A  config prompt, no prefill (today)")
    show("A", *ask(cli, msgs_full))

    print("\n### B  config prompt + forced <|action_start|> prefill")
    show("B", *ask(cli, msgs_full + [{"role": "assistant", "content": "<|action_start|>"}],
                   continue_final=True))

    print("\n### C  config prompt + prefix '<|action_start|>0 0 ' prefill")
    show("C", *ask(cli, msgs_full + [{"role": "assistant", "content": "<|action_start|>0 0 "}],
                   continue_final=True))

    print("\n### D  prefix '<|action_start|> W' prefill (push it off the no-op)")
    show("D", *ask(cli, msgs_full + [{"role": "assistant", "content": "<|action_start|>W"}],
                   continue_final=True))

    print("\n### E  bare prompt (no stale menu hint), no prefill")
    show("E", *ask(cli, msgs_bare))

    print("\n### F  bare prompt + forced <|action_start|> prefill")
    show("F", *ask(cli, msgs_bare + [{"role": "assistant", "content": "<|action_start|>"}],
                   continue_final=True))

    return 0


if __name__ == "__main__":
    sys.exit(main())
