"""Compare two llama-server instances on the same frame and prompt.

    .venv\\Scripts\\python.exe tools/probe_ab.py --url http://127.0.0.1:8099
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


def ask(cli, messages, prefill, max_tokens=260):
    kwargs = {"enable_thinking": False}
    if prefill is not None:
        kwargs["add_generation_prompt"] = False
        kwargs["continue_final_message"] = True
    payload = {
        "model": cli.model, "messages": messages, "max_tokens": max_tokens,
        "temperature": 0.0, "top_p": 1.0, "stream": False,
        "cache_prompt": True, "id_slot": 0, "stop": STOP_SEQUENCES,
        "chat_template_kwargs": kwargs,
    }
    resp = cli.session.post(f"{cli.base}/v1/chat/completions", json=payload, timeout=(5, 240))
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
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", required=True)
    ap.add_argument("--frame", default=os.path.join(ROOT, "tmp", "genshin_wgc3.png"))
    args = ap.parse_args()

    cfg = Config.load()
    cli = LlamaClient(args.url, cfg.model.name, timeout_s=240)
    try:
        model_path = cli.props().get("model_path", "?")
    except Exception as exc:                                    # noqa: BLE001
        model_path = f"props failed: {exc}"
    print(f"URL {args.url}")
    print(f"model {model_path}")

    frame = cv2.imread(args.frame)
    b64, _ = Capture.prepare(frame, cfg.capture.input_width, 82)
    system = load_prompts(cfg.game.instruction, cfg.loop.episodes, cfg.game.extra_prompt)
    base = [{"role": "system", "content": system},
            {"role": "user", "content": [LlamaClient.image_part(b64)]}]

    plain = [classify(ask(cli, base, None)) for _ in range(5)]
    print(f"  plain     : {plain}")

    thought_prefill = base + [{"role": "assistant", "content": "<|thought_start|>"}]
    forced = [classify(ask(cli, thought_prefill, "<|thought_start|>")) for _ in range(3)]
    print(f"  +thought  : {forced}")

    raw = ask(cli, thought_prefill, "<|thought_start|>")
    print(f"  raw[:220] : {raw[:220]!r}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
