#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""用录制的真实 decode 步表估算"服务端若按 token 流式"能提前多少。

只读 tmp/t8_ab_final/rows_*.jsonl 里的 srv_phase_decode_timing（服务端逐
decode step 的 CUDA event 计时）与 generated token 布局，不跑模型。

动作块前 5 个 token 是 dx dy wheel 的三个整数，第 6 个 token 是第一个
<|action_sep|>；它们到齐时鼠标位移就能注入了。所以理论提前量 =
    srv_decode_ms - (完成第 5 个整数的那个 decode step 的 end_ms)
"""
from __future__ import annotations

import json
import os
import statistics

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TMP = os.path.join(ROOT, "tmp")
NUM_INT_TOKENS = 5          # dx <sp> dy <sp> wheel 在 Qwen 分词下是 5 个 token


def scan(path):
    out = []
    if not os.path.exists(path):
        return out
    for line in open(path, encoding="utf-8", errors="replace"):
        line = line.strip()
        if not line:
            continue
        try:
            row = json.loads(line)
        except json.JSONDecodeError:
            continue
        timing = row.get("srv_phase_decode_timing") or {}
        steps = timing.get("steps") or []
        decode_ms = row.get("srv_decode_ms")
        if not steps or not decode_ms:
            continue
        seen = 0
        mouse_done_ms = None
        for step in steps:
            seen += len(step.get("token_ids") or [])
            if seen >= NUM_INT_TOKENS and mouse_done_ms is None:
                mouse_done_ms = step.get("end_ms")
        if mouse_done_ms is None:
            continue
        out.append({
            "file": os.path.basename(path),
            "tokens": row.get("srv_n_generated"),
            "decode_ms": float(decode_ms),
            "mouse_done_ms": float(mouse_done_ms),
            "saving_ms": float(decode_ms) - float(mouse_done_ms),
            "server_total_ms": row.get("server_total_ms"),
            "cold": bool(row.get("srv_cold_start")),
            "reply": (row.get("reply_head") or "")[:60],
        })
    return out


def main():
    rows = scan(os.path.join(TMP, "t8_ab_final", "rows_t4.jsonl"))
    rows += scan(os.path.join(TMP, "t8_ab_final", "rows_t8.jsonl"))
    warm = [r for r in rows if not r["cold"]]
    print(f"rows with decode-step tables: {len(rows)}  (warm {len(warm)})")
    for label, subset in (("all", rows), ("warm", warm)):
        if not subset:
            continue
        dec = [r["decode_ms"] for r in subset]
        sav = [r["saving_ms"] for r in subset]
        tot = [r["server_total_ms"] for r in subset if r["server_total_ms"]]
        print(f"  {label:5s} decode p50={statistics.median(dec):.1f}ms  "
              f"saving p50={statistics.median(sav):.1f}ms  "
              f"saving mean={statistics.mean(sav):.1f}ms  "
              f"saving/总耗时 p50={(statistics.median(sav) / statistics.median(tot) * 100) if tot else 0:.1f}%")
    print("  样例:", json.dumps(rows[0], ensure_ascii=False) if rows else "none")
    report = {"rows": len(rows), "warm": len(warm),
              "decode_p50_ms": statistics.median([r["decode_ms"] for r in rows]) if rows else None,
              "saving_p50_ms": statistics.median([r["saving_ms"] for r in rows]) if rows else None,
              "saving_mean_ms": statistics.mean([r["saving_ms"] for r in rows]) if rows else None,
              "samples": rows[:5]}
    with open(os.path.join(TMP, "early_step_estimate.json"), "w", encoding="utf-8") as fh:
        json.dump(report, fh, ensure_ascii=False, indent=1)
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
