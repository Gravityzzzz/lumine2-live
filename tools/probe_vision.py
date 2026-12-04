"""Check whether the image still reaches the model inside the real message layout.

The colour test in the handover used a bare user message with no system prompt.
The agent never sends that shape: it sends a ~3 kB system prompt, image-only user
turns, and assistant action turns. If vision breaks under that layout, every
action collapses to the no-op and the "empty action" mystery is explained.

    .venv\\Scripts\\python.exe tools\\probe_vision.py [--frame ...]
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
from live.agent import load_prompts       # noqa: E402

IMAGE_PART = LlamaClient.image_part


def ask(cli, messages, max_tokens=64):
    payload = {
        "model": cli.model, "messages": messages, "max_tokens": max_tokens,
        "temperature": 0.0, "top_p": 1.0, "stream": False, "cache_prompt": True,
        "id_slot": 0, "chat_template_kwargs": {"enable_thinking": False},
    }
    resp = cli.session.post(f"{cli.base}/v1/chat/completions", json=payload, timeout=(5, 180))
    if resp.status_code != 200:
        return None, {"http": resp.status_code, "body": resp.text[:200]}
    data = resp.json()
    choice = (data.get("choices") or [{}])[0] or {}
    usage = data.get("usage") or {}
    return (choice.get("message") or {}).get("content") or "", {
        "prompt_tokens": usage.get("prompt_tokens"),
        "tokens": usage.get("completion_tokens"),
    }


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--frame", default=os.path.join(ROOT, "tmp", "genshin_wgc3.png"))
    ap.add_argument("--width", type=int, default=None)
    args = ap.parse_args()

    cfg = Config.load()
    width = args.width or cfg.capture.input_width
    cli = LlamaClient(cfg.model.url, cfg.model.name, timeout_s=180)

    frame = cv2.imread(args.frame)
    if frame is None:
        raise SystemExit(f"cannot read {args.frame}")
    b64, _ = Capture.prepare(frame, width, 82)
    system = load_prompts(cfg.game.instruction, cfg.loop.episodes, cfg.game.extra_prompt)
    question = "这张图整体是什么颜色？只回答一个颜色词。"

    cases = [
        ("V1 bare user[image+text], no system  (handover's known-good shape)",
         [{"role": "user", "content": [
             {"type": "text", "text": question}, IMAGE_PART(b64)]}]),
        ("V2 system + user[text+image]",
         [{"role": "system", "content": system},
          {"role": "user", "content": [{"type": "text", "text": question}, IMAGE_PART(b64)]}]),
        ("V3 system + user[image] then user[text]  (agent-shaped)",
         [{"role": "system", "content": system},
          {"role": "user", "content": [IMAGE_PART(b64)]},
          {"role": "user", "content": [{"type": "text", "text": question}]}]),
        ("V4 system + user[image] + assistant noop + user[text]  (with one history turn)",
         [{"role": "system", "content": system},
          {"role": "user", "content": [IMAGE_PART(b64)]},
          {"role": "assistant", "content": "<|action_start|>0 0 0<|action_sep|><|action_end|>"},
          {"role": "user", "content": [{"type": "text", "text": question}]}]),
        ("V5 system + user[image] alone, ask 'what is happening'",
         [{"role": "system", "content": system},
          {"role": "user", "content": [{"type": "text", "text": "用一句话描述画面里发生了什么。"}, IMAGE_PART(b64)]}]),
    ]

    for label, messages in cases:
        text, info = ask(cli, messages)
        if text is None:
            print(f"{label}\n   FAILED {info}")
            continue
        print(f"{label}\n   prompt_tokens={info.get('prompt_tokens')} out={info.get('tokens')} -> {text!r}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
