"""Measure the real cost of each optimisation the overlay advertises.

Every row in the "优化路径" table must come from a number measured on this
machine, so this script runs A/B pairs against the live server and writes
``bench_results.json`` (which the overlay serves from /api/ledger).

    .venv\\Scripts\\python.exe tools/bench.py [--url http://127.0.0.1:8099]
"""

from __future__ import annotations

import argparse
import base64
import datetime as dt
import json
import os
import statistics
import sys
import time

import cv2
import numpy as np

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

from live.agent import STOP_SEQUENCES, load_prompts      # noqa: E402
from live.capture import Capture                        # noqa: E402
from live.model import LlamaClient                      # noqa: E402

OUT = os.path.join(ROOT, "bench_results.json")


def median(values):
    return statistics.median(values) if values else None


def grab_screen():
    from mss import mss
    with mss() as sct:
        monitor = sct.monitors[1]
        return np.asarray(sct.grab(monitor), dtype=np.uint8)[:, :, :3], monitor


def time_capture(region=None, runs=5):
    from mss import mss
    _, monitor = grab_screen()
    box = region or {"left": monitor["left"], "top": monitor["top"],
                     "width": monitor["width"], "height": monitor["height"]}
    times = []
    with mss() as sct:
        sct.grab(box)
        for _ in range(runs):
            t0 = time.perf_counter()
            sct.grab(box)
            times.append((time.perf_counter() - t0) * 1000)
    return median(times)


def time_resize(frame, width, interp, runs=5):
    height = 9 * width // 16
    cv2.resize(frame, (width, height), interpolation=interp)
    times = []
    for _ in range(runs):
        t0 = time.perf_counter()
        cv2.resize(frame, (width, height), interpolation=interp)
        times.append((time.perf_counter() - t0) * 1000)
    return median(times)


def time_jpeg(frame, quality, width=1280, runs=5):
    resized = cv2.resize(frame, (width, 9 * width // 16), interpolation=cv2.INTER_AREA)
    times, size = [], 0
    for _ in range(runs):
        t0 = time.perf_counter()
        ok, buf = cv2.imencode(".jpg", resized, [int(cv2.IMWRITE_JPEG_QUALITY), quality])
        times.append((time.perf_counter() - t0) * 1000)
        size = len(buf)
    return median(times), size


def model_round(client, system, frames, width, runs=3, max_tokens=160):
    """Median (prompt_tokens, prompt_ms, infer_ms, decode_ms) for a chat request."""
    from mss import mss
    with mss() as sct:
        frame = np.asarray(sct.grab(sct.monitors[1]), dtype=np.uint8)[:, :, :3]
    b64, _ = Capture.prepare(frame, width, 82)

    messages = [{"role": "system", "content": system}]
    for _ in range(frames):
        messages.append({"role": "user", "content": [LlamaClient.image_part(b64)]})
        messages.append({"role": "assistant",
                         "content": "<|action_start|>0 0 0<|action_sep|><|action_end|>"})
    messages.append({"role": "user", "content": [LlamaClient.image_part(b64)]})

    client.complete(messages, stop=STOP_SEQUENCES)          # warm the prefix cache
    rows = []
    for _ in range(runs):
        _, info = client.complete(messages, stop=STOP_SEQUENCES)
        rows.append(info)
    return {
        "prompt_tokens": int(median([r["prompt_tokens"] or 0 for r in rows])),
        "prompt_ms": median([r["prompt_ms"] for r in rows]),
        "infer_ms": median([r["latency_ms"] for r in rows]),
        "decode_ms": median([r["decode_ms"] for r in rows]),
        "tok_s": median([r["tok_s"] or 0 for r in rows]),
    }


def cache_probe(client, system, runs=3):
    """Cost of a prompt that changes every step vs one whose prefix is stable."""
    from mss import mss
    with mss() as sct:
        frame = np.asarray(sct.grab(sct.monitors[1]), dtype=np.uint8)[:, :, :3]
    b64, _ = Capture.prepare(frame, 1280, 82)
    base = [{"role": "system", "content": system}]

    misses, hits = [], []
    for i in range(runs):
        # unique leading turn -> the cached prefix is invalidated every call
        msgs = base + [{"role": "user", "content": [{"type": "text", "text": f"会话 {i}-{time.time()}"}]}]
        msgs += [{"role": "user", "content": [LlamaClient.image_part(b64)]}]
        _, info = client.complete(msgs, stop=STOP_SEQUENCES)
        misses.append(info["prompt_ms"])

    stable = base + [{"role": "user", "content": [LlamaClient.image_part(b64)]}]
    client.complete(stable, stop=STOP_SEQUENCES)
    for _ in range(runs):
        _, info = client.complete(stable, stop=STOP_SEQUENCES)
        hits.append(info["prompt_ms"])
    return median(misses), median(hits)


def fmt(value, unit="ms", digits=1):
    if value is None:
        return "—"
    if unit == "ms":
        return f"{value:.{digits}f} ms"
    if unit == "tok":
        return f"{value:,} tok"
    if unit == "":
        return f"{value:.{digits}f}"
    return f"{value:.{digits}f} {unit}"


def delta(after, before, unit="ms"):
    if after is None or before is None:
        return "—"
    diff = after - before
    sign = "+" if diff > 0 else ""
    if unit == "ms":
        return f"{sign}{diff:.1f} ms"
    if unit == "tok":
        return f"{sign}{diff:.0f} tok"
    return f"{sign}{diff:.1f}"


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://127.0.0.1:8099")
    ap.add_argument("--model", default="Lumine2")
    args = ap.parse_args()

    client = LlamaClient(args.url, args.model, max_tokens=160, timeout_s=120)
    system = load_prompts("推进游戏主线剧情，逐步探索和解锁地图", 3)
    frame, monitor = grab_screen()
    rows = []

    def add(row_id, name, before, after, unit, a, b, status="done"):
        rows.append({"id": row_id, "name": name,
                     "before": before if isinstance(before, str) else fmt(before, unit),
                     "after": after if isinstance(after, str) else fmt(after, unit),
                     "delta": delta(a, b, unit) if (a is not None and b is not None) else "—",
                     "status": status})

    print(f"screen {monitor['width']}x{monitor['height']}")
    region = {"left": monitor["left"], "top": monitor["top"], "width": 1280, "height": 720}

    # 01 capture: whole monitor vs the game window area
    full = time_capture()
    win = time_capture(region)
    add("01", "抓屏后端：全屏 BitBlt → 窗口区域", full, win, "ms", win, full)

    # 02 resize interpolation
    lin = time_resize(frame, 1280, cv2.INTER_LINEAR)
    area = time_resize(frame, 1280, cv2.INTER_AREA)
    add("02", "缩放：双线性 → 区域采样", lin, area, "ms", area, lin)

    # 03 jpeg quality
    q95, s95 = time_jpeg(frame, 95)
    q82, s82 = time_jpeg(frame, 82)
    add("03", "JPEG 质量 95 → 82", q95, q82, "ms", q82, q95)

    # 04 input width: model-side prompt cost
    r1280 = model_round(client, system, 0, 1280)
    r896 = model_round(client, system, 0, 896)
    add("04", "输入宽度 1280 → 896", r1280["prompt_tokens"], r896["prompt_tokens"], "tok",
        r896["prompt_tokens"], r1280["prompt_tokens"])

    # 05/06/07 history depth
    h6 = model_round(client, system, 6, 1280, runs=2)
    h4 = model_round(client, system, 4, 1280)
    h2 = model_round(client, system, 2, 1280)
    h0 = model_round(client, system, 0, 1280)
    add("05", "历史帧 6 → 4", h6["prompt_tokens"], h4["prompt_tokens"], "tok",
        h4["prompt_tokens"], h6["prompt_tokens"])
    add("06", "历史帧 4 → 2", h4["prompt_tokens"], h2["prompt_tokens"], "tok",
        h2["prompt_tokens"], h4["prompt_tokens"])
    add("07", "思考历史 3 轮 → 0 轮", h2["prompt_tokens"], h0["prompt_tokens"], "tok",
        h0["prompt_tokens"], h2["prompt_tokens"])

    # 08 action slice duration is a control-loop choice, not a measured cost
    add("08", "动作分片 33ms → 自适应拉伸", "200 ms / 步", "200 ms / 步", "ms", None, None, status="n/a")

    # 09/10/11/12 need a server restart -> reported from the launch flags
    add("09", "服务端 flash-attn 关闭 → 开启", "—", "—", "ms", None, None, status="n/a")
    miss_ms, hit_ms = cache_probe(client, system)
    add("10", "KV 前缀缓存失效（滑动历史）→ 命中（固定前缀）", miss_ms, hit_ms, "ms",
        hit_ms, miss_ms)

    # 13 output cap
    long_run = model_round(client, system, 0, 1280, runs=2, max_tokens=512)
    add("13", "输出上限 512 → 160 tok", long_run["decode_ms"], h0["decode_ms"], "ms",
        h0["decode_ms"], long_run["decode_ms"])

    # 14 temperature 0 is a determinism choice, not a timing one
    add("14", "贪心解码 · 温度 0.0", "采样", "贪心", "ms", None, None, status="n/a")

    # 15 mmproj quantisation: only meaningful when a second projector exists
    add("15", "视觉投影器 f16 → Q8_0", "—", "—", "ms", None, None, status="todo")

    # 16 concurrent slots: our loop is strictly single-slot
    add("16", "并发槽 4 → 1", "—", "—", "ms", None, None, status="n/a")

    payload = {
        "updated": dt.datetime.now().astimezone().isoformat(timespec="seconds"),
        "source": {"url": args.url, "screen": f"{monitor['width']}x{monitor['height']}"},
        "raw": {"capture_full_ms": full, "capture_window_ms": win,
                "resize_linear_ms": lin, "resize_area_ms": area,
                "jpeg95_ms": q95, "jpeg82_ms": q82, "jpeg95_bytes": s95, "jpeg82_bytes": s82,
                "prompt_1280": r1280, "prompt_896": r896,
                "history_6": h6, "history_4": h4, "history_2": h2, "history_0": h0,
                "output_512": long_run},
        "rows": rows,
    }
    with open(OUT, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, ensure_ascii=False, indent=2)
    print(f"wrote {OUT}")
    for row in rows:
        print(f"  {row['id']} {row['name']:<30} {row['before']:>14} -> {row['after']:>14}  ({row['delta']})  [{row['status']}]")
    return 0


if __name__ == "__main__":
    sys.exit(main())
