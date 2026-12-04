#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""真机量"首个注入 → 整块到手"的时间差（混合流式 A/B）。

连接一个已经在跑的服务（本工具不启服务、不杀进程、不注入真键鼠 —— 注入被
替换成记录器），跑固定帧，逐帧记录：

    first_inject_ms   本轮第一个键鼠事件注入的时刻（相对请求开始）
    response_done_ms  整轮回复到手的时刻
    saving_ms         两者之差 = 提前量（整块执行下这一项恒等于 0）

    python tools/measure_early_step.py --url http://127.0.0.1:8000 --frames 6
    python tools/measure_early_step.py --frames 3 --control 3      # 加一组整块对照
"""
from __future__ import annotations

import argparse
import base64
import json
import os
import statistics
import sys
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
for path in (os.path.join(ROOT, "tools"), ROOT,
             os.path.join(ROOT, "vendor", "lumine2-client", "client")):
    if path not in sys.path:
        sys.path.insert(0, path)

import live.agent as agent_mod                       # noqa: E402
from live.sash_client import SashClient              # noqa: E402
from test_action_segments import Harness             # noqa: E402  (记录器，不碰真键鼠)
from lumine2_client.model.action_protocol import parse_output  # noqa: E402


def load_frame_b64(path, width=1280, height=720, quality=95):
    import cv2
    image = cv2.imread(path)
    if image is None:
        raise SystemExit(f"cannot read frame: {path}")
    image = cv2.resize(image, (width, height), interpolation=cv2.INTER_AREA)
    ok, buf = cv2.imencode(".jpg", image, [int(cv2.IMWRITE_JPEG_QUALITY), quality])
    if not ok:
        raise SystemExit("jpeg encode failed")
    return base64.b64encode(buf.tobytes()).decode()


def one_frame(client, b64, chunk_ms, streaming: bool):
    harness = Harness()
    harness.begin()
    executor = agent_mod.SegmentActionExecutor(
        harness._apply_slice, chunk_ms, harness.stop_event, agent_mod._stream_safe_keys())
    first_delta = {"t": None}

    def on_delta(chunk):
        if first_delta["t"] is None:
            first_delta["t"] = time.perf_counter() - harness.t0
        executor.feed(chunk)

    if streaming:
        text, info = client.complete_stream(b64, on_delta=on_delta)
    else:
        text, info = client.complete(b64)
        executor.feed(text)
    done_ms = (time.perf_counter() - harness.t0) * 1000.0
    executor.close()
    executor.wait_done()
    # 首个分片注入时刻 = 执行器起表时刻（鼠标段到手，即使这一帧动作全零也会立刻
    # 走第一片）。空动作帧没有硬件事件，但"能注入的最早时刻"就是这个值。
    first_slice_ms = (round((executor.started_at - harness.t0) * 1000.0, 1)
                      if executor.started_at else None)

    summary = ""
    valid = True
    try:
        thought, actions = parse_output(agent_mod.first_action_block(text))
        summary = agent_mod._summary(actions)
    except ValueError:
        valid = False
    first_ms = harness.first_inject_s
    return {
        "streaming": streaming,
        "delta_count": info.get("delta_count"),
        "first_delta_ms": (None if first_delta["t"] is None
                           else round(first_delta["t"] * 1000.0, 1)),
        "first_slice_ms": first_slice_ms,
        "saving_slice_ms": (None if first_slice_ms is None
                            else round(done_ms - first_slice_ms, 1)),
        "server_latency_ms": info.get("latency_ms"),
        "first_inject_ms": None if first_ms is None else round(first_ms * 1000.0, 1),
        "response_done_ms": round(done_ms, 1),
        "saving_ms": None if first_ms is None else round(done_ms - first_ms * 1000.0, 1),
        "action": summary,
        "valid": valid,
        "reply": text[:160],
        "keys_held": sorted(harness.active_keys),
    }


def summarise(rows, label):
    first = [r["first_inject_ms"] for r in rows if r["first_inject_ms"] is not None]
    slices = [r["first_slice_ms"] for r in rows if r.get("first_slice_ms") is not None]
    slice_saving = [r["saving_slice_ms"] for r in rows if r.get("saving_slice_ms") is not None]
    done = [r["response_done_ms"] for r in rows]
    saving = [r["saving_ms"] for r in rows if r["saving_ms"] is not None]
    out = {"label": label, "frames": len(rows)}
    if first:
        out["first_inject_p50_ms"] = round(statistics.median(first), 1)
    out["response_done_p50_ms"] = round(statistics.median(done), 1)
    if saving:
        out["saving_p50_ms"] = round(statistics.median(saving), 1)
        out["saving_mean_ms"] = round(statistics.mean(saving), 1)
    if slices:
        out["first_slice_p50_ms"] = round(statistics.median(slices), 1)
    if slice_saving:
        out["saving_first_slice_p50_ms"] = round(statistics.median(slice_saving), 1)
        out["saving_first_slice_mean_ms"] = round(statistics.mean(slice_saving), 1)
    return out


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--url", default="http://127.0.0.1:8000")
    parser.add_argument("--model", default="Lumine2")
    parser.add_argument("--frames", type=int, default=6)
    parser.add_argument("--control", type=int, default=0,
                        help="额外跑 N 帧整块（非流式）作为 0 点对照")
    parser.add_argument("--chunk-ms", type=int, default=33)
    parser.add_argument("--frame", default=os.path.join(ROOT, "tmp", "genshin_wgc3.png"))
    parser.add_argument("--instruction", default="推进游戏主线剧情，逐步探索和解锁地图")
    parser.add_argument("--report", default=os.path.join(ROOT, "tmp", "early_step_measure.json"))
    args = parser.parse_args()

    client = SashClient(args.url, args.model, args.instruction)
    health = client.health()
    print(f"server: {args.url}  busy={health.get('busy')}  status={health.get('status')}")
    client.reset()
    b64 = load_frame_b64(args.frame)

    rows, control = [], []
    for index in range(args.frames):
        row = one_frame(client, b64, args.chunk_ms, True)
        rows.append(row)
        print(f"  hybrid #{index + 1}: 首注入 {row['first_inject_ms']}ms  "
              f"首片放行 {row['first_slice_ms']}ms  整块到手 {row['response_done_ms']}ms  "
              f"提前(首片) {row['saving_slice_ms']}ms  提前(键) {row['saving_ms']}ms  "
              f"deltas={row['delta_count']}  动作={row['action']!r}")
    for index in range(args.control):
        row = one_frame(client, b64, args.chunk_ms, False)
        control.append(row)
        print(f"  control #{index + 1}: 首注入 {row['first_inject_ms']}ms  "
              f"首片放行 {row['first_slice_ms']}ms  整块到手 {row['response_done_ms']}ms  "
              f"提前(首片) {row['saving_slice_ms']}ms  动作={row['action']!r}")

    report = {"url": args.url, "frames": rows, "control": control,
              "summary": [summarise(rows, "hybrid")]}
    if control:
        report["summary"].append(summarise(control, "control/整块"))
    print(json.dumps(report["summary"], ensure_ascii=False))
    with open(args.report, "w", encoding="utf-8") as fh:
        json.dump(report, fh, ensure_ascii=False, indent=1)
    print("report ->", args.report)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
