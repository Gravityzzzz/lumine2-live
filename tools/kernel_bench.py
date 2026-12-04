"""Compare generation speed with and without transformers' hub kernels."""

from __future__ import annotations

import sys
import time

import torch


def run(use_kernels: bool, trust: bool) -> None:
    from transformers import AutoProcessor, AutoModelForImageTextToText
    from transformers.integrations.hub_kernels import allow_all_hub_kernels

    model_dir = r"D:/ai/models/Lumine2-bf16"
    label = f"kernels={use_kernels} trust={trust}"
    t0 = time.perf_counter()
    try:
        ctx = allow_all_hub_kernels() if trust else None
        if ctx:
            ctx.__enter__()
        try:
            model = AutoModelForImageTextToText.from_pretrained(
                model_dir, dtype=torch.bfloat16, device_map="cuda",
                attn_implementation="sdpa", use_kernels=use_kernels)
        finally:
            if ctx:
                ctx.__exit__(None, None, None)
    except Exception as exc:
        print(f"[{label}] LOAD FAILED: {type(exc).__name__}: {str(exc)[:200]}")
        return
    processor = AutoProcessor.from_pretrained(model_dir)
    model.eval()
    print(f"[{label}] loaded in {time.perf_counter() - t0:.0f}s", flush=True)

    messages = [{"role": "user", "content": [{"type": "text", "text": "用一句中文介绍你自己。"}]}]
    inputs = processor.apply_chat_template(
        messages, add_generation_prompt=True, tokenize=True,
        return_dict=True, return_tensors="pt").to("cuda")

    # warmup so cudnn autotune does not pollute the measurement
    with torch.no_grad():
        model.generate(**inputs, max_new_tokens=8, do_sample=False)

    started = time.perf_counter()
    with torch.no_grad():
        out = model.generate(**inputs, max_new_tokens=64, do_sample=False)
    elapsed = time.perf_counter() - started
    new = out.shape[1] - inputs["input_ids"].shape[1]
    print(f"[{label}] {new} tok in {elapsed:.2f}s -> {new / elapsed:.1f} tok/s\n", flush=True)
    del model
    torch.cuda.empty_cache()


if __name__ == "__main__":
    run(True, True)
