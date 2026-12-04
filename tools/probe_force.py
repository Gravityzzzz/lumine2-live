"""Force the first action token the way the official server does.

llama.cpp reads add_generation_prompt and continue_final_message from
chat_template_kwargs; they must both live there, otherwise add_generation_prompt
stays true and the request is rejected.

    .venv\\Scripts\\python.exe tools\\probe_force.py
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


def ask(cli, messages, prefill, max_tokens=160):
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
    resp = cli.session.post(f"{cli.base}/v1/chat/completions", json=payload, timeout=(5, 180))
    if resp.status_code != 200:
        return None, f"HTTP {resp.status_code}: {resp.text[:180]}"
    data = resp.json()
    choice = (data.get("choices") or [{}])[0] or {}
    return (choice.get("message") or {}).get("content") or "", "ok"


def show(label, text, note):
    if text is None:
        print(f"  {label}: FAILED {note}")
        return
    try:
        _, actions = parse_output(first_action_block(text))
        summary, mouse = _summary(actions) or "(empty)", (actions[0][0] if actions else None)
    except ValueError as exc:
        summary, mouse = f"PARSE-FAIL {exc}", None
    print(f"  {label}: keys={summary!r} mouse={mouse}")
    print(f"      raw={text[:200]!r}")


def main() -> int:
    cfg = Config.load()
    cli = LlamaClient(cfg.model.url, cfg.model.name, timeout_s=180)
    frame = cv2.imread(os.path.join(ROOT, "tmp", "genshin_wgc3.png"))
    b64, _ = Capture.prepare(frame, cfg.capture.input_width, 82)
    system = load_prompts(cfg.game.instruction, cfg.loop.episodes, cfg.game.extra_prompt)
    base = [{"role": "system", "content": system},
            {"role": "user", "content": [LlamaClient.image_part(b64)]}]

    print("### G0 no prefill (control)")
    show("G0", *ask(cli, base, None))

    print("\n### G1 forced '<|action_start|>'")
    show("G1", *ask(cli, base + [{"role": "assistant", "content": "<|action_start|>"}], "<|action_start|>"))

    print("\n### G2 forced '<|action_start|>W' (push a key)")
    show("G2", *ask(cli, base + [{"role": "assistant", "content": "<|action_start|>W"}], "<|action_start|>W"))

    print("\n### G3 forced '<|action_start|>0 0 0<|action_sep|>' (after the no-op head)")
    show("G3", *ask(cli, base + [{"role": "assistant", "content": "<|action_start|>0 0 0<|action_sep|>"}],
                   "<|action_start|>0 0 0<|action_sep|>"))

    print("\n### G4 forced thought marker, see if it plans first")
    show("G4", *ask(cli, base + [{"role": "assistant", "content": "<|thought_start|>"}], "<|thought_start|>", 220))
    return 0


if __name__ == "__main__":
    sys.exit(main())
