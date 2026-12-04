"""Load bf16 directly and run one real game step: screenshot -> action block.

Confirms the checkpoint emits Lumine2's action protocol and measures the latency
that the live loop would see.
"""

from __future__ import annotations

import os
import sys
import time

import cv2
import numpy as np
import torch

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def main() -> int:
    from transformers import AutoProcessor, AutoModelForImageTextToText
    from PIL import Image
    from live.agent import load_prompts, parse_output, first_action_block
    from live.capture import Capture
    from mss import mss

    model_dir = r"D:/ai/models/Lumine2-bf16"
    print("loading...", flush=True)
    processor = AutoProcessor.from_pretrained(model_dir)
    model = AutoModelForImageTextToText.from_pretrained(
        model_dir, dtype=torch.bfloat16, device_map="cuda",
        attn_implementation="sdpa", use_kernels=False)
    model.eval()

    with mss() as sct:
        raw = sct.grab(sct.monitors[1])
        frame = np.asarray(raw, dtype=np.uint8)[:, :, :3]
    frame = cv2.resize(frame, (1280, 720), interpolation=cv2.INTER_AREA)
    image = Image.fromarray(frame[:, :, ::-1])
    print("screen", image.size, flush=True)

    system = load_prompts("推进游戏主线剧情，逐步探索和解锁地图", 3)
    messages = [
        {"role": "system", "content": [{"type": "text", "text": system}]},
        {"role": "user", "content": [{"type": "image", "image": image}]},
    ]
    inputs = processor.apply_chat_template(
        messages, add_generation_prompt=True, tokenize=True,
        return_dict=True, return_tensors="pt").to("cuda")
    print("prompt tokens:", inputs["input_ids"].shape[1], flush=True)

    started = time.perf_counter()
    with torch.no_grad():
        out = model.generate(**inputs, max_new_tokens=160, do_sample=False,
                             temperature=None, top_p=None)
    elapsed = time.perf_counter() - started
    new = out.shape[1] - inputs["input_ids"].shape[1]
    text = processor.decode(out[0][inputs["input_ids"].shape[1]:], skip_special_tokens=False)
    print(f"\n{elapsed:.2f}s  {new} tok  {new / elapsed:.1f} tok/s")
    print("raw:", repr(text[:400]))
    text = first_action_block(text)
    print("trimmed:", repr(text[:300]))

    try:
        thought, actions = parse_output(text)
        print("\nPARSED OK")
        print("thought:", thought[:200])
        print("slices:", len(actions))
        for (dx, dy, wheel), keys in actions:
            print(f"  mouse=({dx},{dy},{wheel}) keys={keys}")
    except ValueError as exc:
        print("\nPARSE FAILED:", exc)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
