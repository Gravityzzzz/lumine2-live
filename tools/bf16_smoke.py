"""Load the bf16 checkpoint with transformers and check that it is coherent.

This is the ground-truth test: the same weights the paper used, no GGUF conversion
in between. Run with the project venv:

    .venv\\Scripts\\python.exe tools\\bf16_smoke.py [--model DIR] [--image PATH]
"""

from __future__ import annotations

import argparse
import sys
import time

import torch
from PIL import Image


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", default=r"D:/ai/models/Lumine2-bf16")
    ap.add_argument("--image", default=None)
    ap.add_argument("--max-new-tokens", type=int, default=96)
    args = ap.parse_args()

    from transformers import AutoProcessor, AutoModelForImageTextToText

    print("torch", torch.__version__, "| cuda", torch.cuda.is_available(),
          "|", torch.cuda.get_device_name(0) if torch.cuda.is_available() else "-")

    t0 = time.perf_counter()
    processor = AutoProcessor.from_pretrained(args.model)
    model = AutoModelForImageTextToText.from_pretrained(
        args.model, dtype=torch.bfloat16, device_map="cuda",
        attn_implementation="sdpa", use_kernels=False)
    model.eval()
    print(f"loaded in {time.perf_counter() - t0:.1f}s | "
          f"vram {torch.cuda.memory_allocated() / 1e9:.1f} GB")

    def chat(content, label):
        messages = [{"role": "user", "content": content}]
        inputs = processor.apply_chat_template(
            messages, add_generation_prompt=True, tokenize=True,
            return_dict=True, return_tensors="pt").to("cuda")
        started = time.perf_counter()
        with torch.no_grad():
            out = model.generate(**inputs, max_new_tokens=args.max_new_tokens,
                                 do_sample=False, temperature=None, top_p=None)
        elapsed = time.perf_counter() - started
        text = processor.decode(out[0][inputs["input_ids"].shape[1]:], skip_special_tokens=False)
        new_tokens = out.shape[1] - inputs["input_ids"].shape[1]
        print(f"\n### {label}  {elapsed:.2f}s  {new_tokens} tok  "
              f"{new_tokens / max(elapsed, 1e-6):.1f} tok/s")
        print(text)

    chat([{"type": "text", "text": "请用一句中文介绍你自己。"}], "纯文本")

    if args.image:
        image = Image.open(args.image).convert("RGB")
        chat([{"type": "image", "image": image},
              {"type": "text", "text": "描述这张图片的主要内容。"}], "看图描述")
    return 0


if __name__ == "__main__":
    sys.exit(main())
