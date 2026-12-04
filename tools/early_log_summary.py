#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""检查混合流式在真机上是否真的生效（纯 CPU，只读日志与 /health）。

    python tools/early_log_summary.py --log tmp/sash_8004_hybrid.jsonl
    python tools/early_log_summary.py --log tmp/sash_8004_hybrid.jsonl --health http://127.0.0.1:8004

关注三件事：
  1) 每个 request 的 stream_buffered 必须是 false，early_released_chars > 0；
  2) early_sealed 的分布（none = 整块都没提前放；unsafe-key/wheel = 按策略封口）；
  3) /health 里 post_warmup_jit_events 是否因为"解码改到常驻单线程"而变化。
"""
from __future__ import annotations

import argparse
import json
import os
import statistics
import urllib.request


def read_requests(path):
    rows = []
    if not os.path.exists(path):
        return rows
    with open(path, encoding="utf-8", errors="replace") as fh:
        for line in fh:
            line = line.strip()
            if not line:
                continue
            try:
                event = json.loads(line)
            except json.JSONDecodeError:
                continue
            if isinstance(event, dict) and event.get("event") == "request":
                rows.append(event)
    return rows


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--log", required=True)
    parser.add_argument("--health", default=None)
    args = parser.parse_args()

    rows = read_requests(args.log)
    print(f"log: {args.log}  requests={len(rows)}")
    if not rows:
        print("  (还没有 request 事件)")
    else:
        buffered = [r for r in rows if r.get("stream_buffered")]
        released = [int(r.get("early_released_chars") or 0) for r in rows if r.get("stream")]
        print(f"  stream 请求: {sum(1 for r in rows if r.get('stream'))} / {len(rows)}")
        print(f"  仍整轮缓冲: {len(buffered)}  <- 必须为 0")
        if released:
            print(f"  early_released_chars: p50={statistics.median(released):.0f} "
                  f"min={min(released)} max={max(released)}  <- 必须 > 0")
        seals: dict = {}
        for row in rows:
            key = str(row.get("early_sealed"))
            seals[key] = seals.get(key, 0) + 1
            if row.get("early_torn"):
                seals["torn"] = seals.get("torn", 0) + 1
        print(f"  early_sealed 分布: {seals}")
        print(f"  early_released_slices 合计: "
              f"{sum(int(r.get('early_released_slices') or 0) for r in rows)}")
        decodes = [r.get("decode_ms") for r in rows if r.get("decode_ms") is not None]
        if decodes:
            print(f"  decode_ms p50={statistics.median(decodes):.1f}")

    if args.health:
        try:
            with urllib.request.urlopen(args.health.rstrip("/") + "/health", timeout=5) as resp:
                health = json.loads(resp.read())
        except Exception as exc:                     # noqa: BLE001
            print(f"health FAILED: {exc}")
            return 0
        keys = ("status", "busy", "strict_no_post_warmup_jit",
                "post_warmup_jit_events", "rank1_post_warmup_jit_compiles",
                "rank1_phase", "rank1_gdn_finite", "tp2_consensus_ok")
        print("health:", {k: health.get(k) for k in keys})
        early = {k: v for k, v in health.items() if "early" in k or "stream" in k}
        if early:
            print("health/stream:", early)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
