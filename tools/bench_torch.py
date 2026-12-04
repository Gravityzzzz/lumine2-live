"""Baseline decoder benchmark for the pure-PyTorch (no llama.cpp) stack on Windows.

Prefill and decode are timed separately with a manual greedy loop. The GPU is
busy for only ~23 ms of the ~80 ms a bf16 decode step takes, so launch overhead
dominates; --compile wraps the forward in torch.compile(mode="reduce-overhead"),
which captures CUDA graphs and collapses that gap.

    .venv\\Scripts\\python.exe tools\\bench_torch.py --max-new 16 --reps 2 --compile
"""

from __future__ import annotations

import argparse
import os
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

import torch
from PIL import Image
from transformers import AutoProcessor, Qwen3_5ForConditionalGeneration


def build_inputs(processor, system: str, frame_path: str):
    image = Image.open(frame_path).convert("RGB")
    messages = [
        {"role": "system", "content": [{"type": "text", "text": system}]},
        {"role": "user", "content": [{"type": "image", "image": image}]},
    ]
    return processor.apply_chat_template(
        messages, add_generation_prompt=True, tokenize=True,
        return_dict=True, return_tensors="pt")


def to_device(inputs, device):
    return {k: (v.to(device) if torch.is_tensor(v) else v) for k, v in inputs.items()}


def run_once(model, inputs, max_new):
    with torch.inference_mode():
        torch.cuda.synchronize()
        start = time.perf_counter()
        out = model(**inputs, use_cache=True)
        torch.cuda.synchronize()
        prefill_ms = (time.perf_counter() - start) * 1000.0

        cache = out.past_key_values
        token = out.logits[:, -1, :].argmax(-1, keepdim=True)
        del out

        decode_times = []
        for _ in range(max_new - 1):
            torch.cuda.synchronize()
            step_start = time.perf_counter()
            out = model(input_ids=token, past_key_values=cache, use_cache=True)
            torch.cuda.synchronize()
            decode_times.append((time.perf_counter() - step_start) * 1000.0)
            cache = out.past_key_values
            token = out.logits[:, -1, :].argmax(-1, keepdim=True)
            del out
        return prefill_ms, decode_times, token.item()


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", default="D:/ai/models/Lumine2-bf16")
    ap.add_argument("--frame", default=os.path.join(ROOT, "tmp", "genshin_wgc3.png"))
    ap.add_argument("--max-new", type=int, default=16)
    ap.add_argument("--reps", type=int, default=2)
    ap.add_argument("--dtype", default="bfloat16")
    ap.add_argument("--compile", action="store_true")
    args = ap.parse_args()

    from live.config import Config
    from live.agent import load_prompts
    cfg = Config.load()
    system = load_prompts(cfg.game.instruction, cfg.loop.episodes, cfg.game.extra_prompt)

    dtype = getattr(torch, args.dtype)
    print(f"torch {torch.__version__} dtype={args.dtype} compile={args.compile}", flush=True)
    load_start = time.perf_counter()
    processor = AutoProcessor.from_pretrained(args.model)
    model = Qwen3_5ForConditionalGeneration.from_pretrained(
        args.model, dtype=dtype, device_map="cuda", low_cpu_mem_usage=True,
        use_kernels=False)
    model.eval()
    if args.compile:
        model.forward = torch.compile(model.forward, mode="reduce-overhead", fullgraph=False)
    torch.cuda.synchronize()
    print(f"load {time.perf_counter() - load_start:.1f}s "
          f"vram {torch.cuda.memory_allocated() / 2**30:.1f} GiB", flush=True)

    inputs = to_device(build_inputs(processor, system, args.frame), "cuda")
    print("prompt tokens:", inputs["input_ids"].shape[-1], flush=True)

    for rep in range(args.reps):
        prefill_ms, decode, last = run_once(model, inputs, args.max_new)
        mean = sum(decode) / len(decode) if decode else float("nan")
        print(f"rep{rep}: prefill {prefill_ms:7.1f} ms | decode mean {mean:6.2f} ms/tok "
              f"({1000 / mean:5.1f} tok/s) | min {min(decode):.2f} max {max(decode):.2f}",
              flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
