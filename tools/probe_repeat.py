"""Is the <|thought_start|> prefill honoured deterministically?

It worked in probe_force (G1-G4) but never fired in probe_thought. Same request
shape, different outcome, so repeat one call and count how often the server
actually continues the assistant turn instead of restarting it.

    .venv\\Scripts\\python.exe tools\\probe_repeat.py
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
from live.agent import STOP_SEQUENCES, first_action_block, load_prompts   # noqa: E402


def ask(cli, messages, prefill, cache_prompt):
    kwargs = {"enable_thinking": False}
    if prefill is not None:
        kwargs["add_generation_prompt"] = False
        kwargs["continue_final_message"] = True
    payload = {
        "model": cli.model, "messages": messages, "max_tokens": 220,
        "temperature": 0.0, "top_p": 1.0, "stream": False,
        "cache_prompt": cache_prompt, "id_slot": 0, "stop": STOP_SEQUENCES,
        "chat_template_kwargs": kwargs,
    }
    resp = cli.session.post(f"{cli.base}/v1/chat/completions", json=payload, timeout=(5, 240))
    if resp.status_code != 200:
        return None, f"HTTP {resp.status_code}: {resp.text[:120]}"
    data = resp.json()
    return ((data.get("choices") or [{}])[0].get("message") or {}).get("content") or "", "ok"


def main() -> int:
    cfg = Config.load()
    cli = LlamaClient(cfg.model.url, cfg.model.name, timeout_s=240)
    frame = cv2.imread(os.path.join(ROOT, "tmp", "genshin_wgc3.png"))
    b64, _ = Capture.prepare(frame, cfg.capture.input_width, 82)
    system = load_prompts(cfg.game.instruction, cfg.loop.episodes, cfg.game.extra_prompt)
    base = [{"role": "system", "content": system},
            {"role": "user", "content": [LlamaClient.image_part(b64)]}]
    prefill = [{"role": "assistant", "content": "<|thought_start|>"}]

    for cache in (True, False):
        print(f"\n### cache_prompt={cache}")
        for i in range(5):
            text, note = ask(cli, base + prefill, "<|thought_start|>", cache)
            if text is None:
                print(f"  rep{i}: FAILED {note}")
                continue
            continued = text.startswith("<think>")
            has_thought = "<|thought_start|>" in text or "thought" in text
            head = text[:80].replace("\n", "\\n")
            print(f"  rep{i}: starts_with_think={continued} len={len(text)} head={head!r}")
            print(f"      action={first_action_block(text)[:110]!r}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
