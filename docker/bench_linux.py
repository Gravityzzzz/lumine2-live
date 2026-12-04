"""Linux-side decoder benchmark, run inside the container.

Same measurement as tools/bench_torch.py but with container paths and no
dependency on the project's cv2/requests stack.

    python /ai/lumine2-live/docker/bench_linux.py --model /ai/models/Lumine2-bf16
"""

from __future__ import annotations

import argparse
import os
import sys
import time

os.environ.setdefault("TOKENIZERS_PARALLELISM", "false")

import torch
from PIL import Image
from transformers import AutoProcessor, Qwen3_5ForConditionalGeneration

PROMPTS = "/ai/lumine2-live/vendor/lumine2-client/client/prompts"


def system_prompt(instruction: str) -> str:
    with open(os.path.join(PROMPTS, "games", "genshin_impact_cn.txt"), encoding="utf-8") as fh:
        game = fh.read().strip()
    with open(os.path.join(PROMPTS, "modes", "reasoning.txt"), encoding="utf-8") as fh:
        mode = fh.read().strip()
    mode = mode.replace("<instruction>", instruction).replace("<history_rounds>", "0")
    return game + "\n\n" + mode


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
        times = []
        for _ in range(max_new - 1):
            torch.cuda.synchronize()
            step = time.perf_counter()
            out = model(input_ids=token, past_key_values=cache, use_cache=True)
            torch.cuda.synchronize()
            times.append((time.perf_counter() - step) * 1000.0)
            cache = out.past_key_values
            token = out.logits[:, -1, :].argmax(-1, keepdim=True)
            del out
        return prefill_ms, times


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--model", default="/ai/models/Lumine2-bf16")
    ap.add_argument("--frame", default="/ai/lumine2-live/tmp/genshin_wgc3.png")
    ap.add_argument("--max-new", type=int, default=16)
    ap.add_argument("--reps", type=int, default=2)
    ap.add_argument("--compile", action="store_true")
    ap.add_argument("--instruction", default="推进游戏主线剧情，逐步探索和解锁地图")
    args = ap.parse_args()

    processor = AutoProcessor.from_pretrained(args.model)
    dtype = torch.bfloat16
    started = time.perf_counter()
    model = Qwen3_5ForConditionalGeneration.from_pretrained(
        args.model, dtype=dtype, device_map="cuda", low_cpu_mem_usage=True,
        use_kernels=False)
    model.eval()
    if args.compile:
        model.forward = torch.compile(model.forward, mode="reduce-overhead", fullgraph=False)
    torch.cuda.synchronize()
    print(f"torch {torch.__version__} cuda {torch.version.cuda} "
          f"gpu {torch.cuda.get_device_name(0)}", flush=True)
    print(f"load {time.perf_counter() - started:.1f}s "
          f"vram {torch.cuda.memory_allocated() / 2**30:.1f} GiB compile={args.compile}", flush=True)

    image = Image.open(args.frame).convert("RGB")
    messages = [
        {"role": "system", "content": [{"type": "text", "text": system_prompt(args.instruction)}]},
        {"role": "user", "content": [{"type": "image", "image": image}]},
    ]
    inputs = processor.apply_chat_template(
        messages, add_generation_prompt=True, tokenize=True, return_dict=True,
        return_tensors="pt")
    inputs = {k: (v.to("cuda") if torch.is_tensor(v) else v) for k, v in inputs.items()}
    print("prompt tokens:", inputs["input_ids"].shape[-1], flush=True)

    for rep in range(args.reps):
        prefill_ms, times = run_once(model, inputs, args.max_new)
        mean = sum(times) / len(times) if times else float("nan")
        print(f"rep{rep}: prefill {prefill_ms:7.1f} ms | decode mean {mean:6.2f} ms/tok "
              f"({1000 / mean:5.1f} tok/s) | min {min(times):.2f} max {max(times):.2f}", flush=True)
    return 0


if __name__ == "__main__":
    sys.exit(main())
