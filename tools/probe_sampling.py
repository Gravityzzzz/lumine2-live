"""Is the empty action a greedy-decoding collapse?

config.json pins temperature 0.0. A model trained with sampling collapses to its
modal continuation under greedy decoding, and the modal continuation for an
uncertain state is the pure no-op. The official server uses its own
action_temperature / action_top_p, never greedy.

    .venv\\Scripts\\python.exe tools\\probe_sampling.py
"""

from __future__ import annotations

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


def ask(cli, messages, *, temperature, top_p, max_tokens=160, kwargs=True, stop=True):
    payload = {
        "model": cli.model, "messages": messages, "max_tokens": max_tokens,
        "temperature": temperature, "top_p": top_p, "stream": False,
        "cache_prompt": True, "id_slot": 0,
    }
    if kwargs:
        payload["chat_template_kwargs"] = {"enable_thinking": False}
    if stop:
        payload["stop"] = STOP_SEQUENCES
    resp = cli.session.post(f"{cli.base}/v1/chat/completions", json=payload, timeout=(5, 180))
    if resp.status_code != 200:
        return None, {"http": resp.status_code, "body": resp.text[:200]}
    data = resp.json()
    choice = (data.get("choices") or [{}])[0] or {}
    return (choice.get("message") or {}).get("content") or "", {}


def classify(text):
    if text is None:
        return "HTTP-FAIL"
    try:
        _, actions = parse_output(first_action_block(text))
        return _summary(actions) or "(empty)"
    except ValueError:
        return "PARSE-FAIL"


def main() -> int:
    cfg = Config.load()
    cli = LlamaClient(cfg.model.url, cfg.model.name, timeout_s=180)
    frame = cv2.imread(os.path.join(ROOT, "tmp", "genshin_wgc3.png"))
    b64, _ = Capture.prepare(frame, cfg.capture.input_width, 82)
    system = load_prompts(cfg.game.instruction, cfg.loop.episodes, cfg.game.extra_prompt)
    messages = [{"role": "system", "content": system},
                {"role": "user", "content": [LlamaClient.image_part(b64)]}]

    trials = [
        ("temp=0.0 top_p=1.00 kwargs   (today)", dict(temperature=0.0, top_p=1.0)),
        ("temp=0.0 top_p=1.00 no-kwargs",       dict(temperature=0.0, top_p=1.0, kwargs=False)),
        ("temp=0.7 top_p=0.95",                 dict(temperature=0.7, top_p=0.95)),
        ("temp=1.0 top_p=0.95",                 dict(temperature=1.0, top_p=0.95)),
        ("temp=1.2 top_p=1.00",                 dict(temperature=1.2, top_p=1.0)),
    ]
    for label, kwargs in trials:
        samples = []
        for _ in range(4):
            text, _info = ask(cli, messages, **kwargs)
            samples.append(classify(text))
        print(f"  {label}: {samples}")

    print("\n  detail for the most permissive setting:")
    for _ in range(4):
        text, _info = ask(cli, messages, temperature=1.2, top_p=1.0)
        print(f"    raw={text!r}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
