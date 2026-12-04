"""Does Lumine2 need a stream of consecutive frames before it will act?

The agent sends exactly one image (the current frame) when no history is seeded.
A 5 Hz streaming model may treat a single static frame as an incomplete
observation and answer the no-op.

    .venv\\Scripts\\python.exe tools\\probe_stream.py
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
from live.model import LlamaClient        # noqa: E402
from live.agent import (                  # noqa: E402
    STOP_SEQUENCES, _summary, first_action_block, load_prompts,
)
from lumine2_client.model.action_protocol import parse_output   # noqa: E402

NOOP = "<|action_start|>0 0 0<|action_sep|><|action_end|>"


def ask(cli, messages, max_tokens=160):
    payload = {
        "model": cli.model, "messages": messages, "max_tokens": max_tokens,
        "temperature": 0.0, "top_p": 1.0, "stream": False, "cache_prompt": True,
        "id_slot": 0, "stop": STOP_SEQUENCES,
        "chat_template_kwargs": {"enable_thinking": False},
    }
    resp = cli.session.post(f"{cli.base}/v1/chat/completions", json=payload, timeout=(5, 300))
    if resp.status_code != 200:
        return None, {"http": resp.status_code, "body": resp.text[:200]}
    data = resp.json()
    choice = (data.get("choices") or [{}])[0] or {}
    usage = data.get("usage") or {}
    return (choice.get("message") or {}).get("content") or "", {
        "prompt_tokens": usage.get("prompt_tokens"), "tokens": usage.get("completion_tokens"),
    }


def report(label, text, info):
    if text is None:
        print(f"  {label}: FAILED {info}")
        return
    try:
        thought, actions = parse_output(first_action_block(text))
        summary = _summary(actions) or "(empty)"
        mouse = actions[0][0] if actions else None
    except ValueError as exc:
        summary, mouse = f"PARSE-FAIL {exc}", None
    print(f"  {label}: keys={summary!r} mouse={mouse} in={info.get('prompt_tokens')} "
          f"out={info.get('tokens')}")
    print(f"      raw={text[:200]!r}")


def main() -> int:
    ap = argparse.ArgumentParser()
    args = ap.parse_args()

    cfg = Config.load()
    width = cfg.capture.input_width
    cli = LlamaClient(cfg.model.url, cfg.model.name, timeout_s=300)
    system = load_prompts(cfg.game.instruction, cfg.loop.episodes, cfg.game.extra_prompt)

    names = ["genshin_wgc3.png", "game_t1.png", "game_t2.png", "play_now.png",
             "move_check.png", "screen_now.png"]
    frames = []
    for name in names:
        path = os.path.join(ROOT, "tmp", name)
        img = cv2.imread(path)
        if img is None:
            print(f"skip {name}")
            continue
        frames.append(Capture.prepare(img, width, 82)[0])
    print(f"loaded {len(frames)} distinct frames")

    def build(n_past, past_reply=NOOP):
        msgs = [{"role": "system", "content": system}]
        for i in range(n_past):
            msgs.append({"role": "user", "content": [LlamaClient.image_part(frames[i % len(frames)])]})
            msgs.append({"role": "assistant", "content": past_reply})
        msgs.append({"role": "user", "content": [LlamaClient.image_part(frames[-1])]})
        return msgs

    print("\n### S1 one frame only (today's cold start)")
    report("S1", *ask(cli, build(0)))

    print("\n### S2 three past frames, all no-op replies")
    report("S2", *ask(cli, build(3)))

    print("\n### S3 five past frames, all no-op replies")
    report("S3", *ask(cli, build(5)))

    print("\n### S4 five past frames with VARIED movement replies")
    moved = [
        "<|action_start|> W<|action_sep|> W<|action_sep|> W<|action_end|>",
        "<|action_start|> W<|action_sep|> W<|action_sep|> A<|action_end|>",
        "<|action_start|> W<|action_sep|> D<|action_sep|> D<|action_end|>",
        "<|action_start|> W<|action_sep|> W<|action_sep|> S<|action_end|>",
        "<|action_start|> A<|action_sep|> W<|action_sep|> W<|action_end|>",
    ]
    msgs = [{"role": "system", "content": system}]
    for i, reply in enumerate(moved):
        msgs.append({"role": "user", "content": [LlamaClient.image_part(frames[i % len(frames)])]})
        msgs.append({"role": "assistant", "content": reply})
    msgs.append({"role": "user", "content": [LlamaClient.image_part(frames[-1])]})
    report("S4", *ask(cli, msgs))

    print("\n### S5 three past frames, then ask for a colour instead of an action")
    msgs = build(3)
    msgs[-1] = {"role": "user", "content": [
        {"type": "text", "text": "最新这张图整体是什么颜色？只回答颜色词。"},
        LlamaClient.image_part(frames[-1])]}
    report("S5", *ask(cli, msgs, max_tokens=32))

    return 0


if __name__ == "__main__":
    sys.exit(main())
