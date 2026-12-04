"""Isolate which prompt/runtime knob makes the model emit an empty action.

Same real Genshin frame, no history; varies <history_rounds> and whether the
Qwen ``enable_thinking`` chat-template kwarg is sent.
"""

from __future__ import annotations

import os
import sys

import cv2

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from live.capture import Capture                          # noqa: E402
from live.config import Config                            # noqa: E402
from live.model import LlamaClient                        # noqa: E402
from live.agent import (                                  # noqa: E402
    STOP_SEQUENCES, _summary, first_action_block, load_prompts,
)
from lumine2_client.model.action_protocol import parse_output   # noqa: E402


def ask(session, base, model, messages, send_kwargs, max_tokens=160, stop=None):
    payload = {"model": model, "messages": messages, "max_tokens": max_tokens,
               "temperature": 0.0, "top_p": 1.0, "stream": False,
               "cache_prompt": True, "id_slot": 0}
    if send_kwargs:
        payload["chat_template_kwargs"] = {"enable_thinking": False}
    if stop:
        payload["stop"] = stop
    resp = session.post(f"{base}/v1/chat/completions", json=payload, timeout=90)
    data = resp.json()
    text = (data.get("choices") or [{}])[0].get("message", {}).get("content") or ""
    usage = data.get("usage") or {}
    return text, usage.get("completion_tokens"), usage.get("prompt_tokens")


def report(label, text, toks, prompt_toks):
    block = first_action_block(text)
    try:
        thought, actions = parse_output(block)
        out = f"keys={_summary(actions)!r:16} mouse={actions[0][0] if actions else None}"
    except ValueError as exc:
        out, thought = f"PARSE-FAIL {exc}", ""
    print(f"  {label:38} {out:44} thought={thought[:26]!r} tok={toks} prompt={prompt_toks}")


def main() -> int:
    cfg = Config.load()
    frame_path = os.path.join(ROOT, "tmp", "genshin_wgc3.png")
    frame = cv2.imread(frame_path)
    if frame is None:
        raise SystemExit(f"no frame at {frame_path}")
    b64, _ = Capture.prepare(frame, 1280, 82)

    client = LlamaClient(cfg.model.url, cfg.model.name, max_tokens=160, timeout_s=90)
    print("=== real Genshin frame, no history ===")
    for rounds, send_kwargs in ((0, True), (15, True), (15, False), (0, False)):
        system = load_prompts(cfg.game.instruction, rounds, "")
        messages = [{"role": "system", "content": system},
                    {"role": "user", "content": [LlamaClient.image_part(b64)]}]
        text, toks, ptoks = ask(client.session, client.base, client.model,
                                messages, send_kwargs, stop=STOP_SEQUENCES)
        report(f"rounds={rounds:<2} enable_thinking={send_kwargs}", text, toks, ptoks)
    return 0


if __name__ == "__main__":
    sys.exit(main())
