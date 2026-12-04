"""Collect per-step latency from the overlay WebSocket and print percentiles.

    .venv\\Scripts\\python.exe tools/measure.py --steps 25 [--url ws://127.0.0.1:8766/ws]

Reports the pipeline breakdown (capture / encode / prefill / decode / total) so
each optimisation can be judged on its own, not just on the end-to-end number.
"""

from __future__ import annotations

import argparse
import asyncio
import json
import statistics
import time

import websockets


def pct(values, p):
    if not values:
        return None
    ordered = sorted(values)
    if len(ordered) == 1:
        return ordered[0]
    pos = (len(ordered) - 1) * p / 100.0
    lo = int(pos)
    hi = min(lo + 1, len(ordered) - 1)
    return ordered[lo] * (1 - (pos - lo)) + ordered[hi] * (pos - lo)


async def run(url: str, want: int, idle_timeout: float) -> int:
    steps: list[dict] = []
    deadline = time.time() + idle_timeout
    async with websockets.connect(url, max_size=8 << 20) as ws:
        while len(steps) < want and time.time() < deadline:
            try:
                raw = await asyncio.wait_for(ws.recv(), timeout=10)
            except asyncio.TimeoutError:
                break
            msg = json.loads(raw)
            if msg.get("type") == "step" and msg.get("infer_ms"):
                steps.append(msg)
    if not steps:
        print("no steps collected (is the agent running?)")
        return 1

    keys = ["total_ms", "infer_ms", "prefill_ms", "decode_ms", "capture_ms", "encode_ms", "tok_s"]
    print(f"steps collected: {len(steps)}   errors: {sum(1 for s in steps if s.get('error'))}")
    print(f"{'metric':<12}{'p50':>9}{'p95':>9}{'min':>9}{'max':>9}")
    for key in keys:
        vals = [s[key] for s in steps if isinstance(s.get(key), (int, float))]
        if not vals:
            continue
        print(f"{key:<12}{pct(vals,50):>9.1f}{pct(vals,95):>9.1f}{min(vals):>9.1f}{max(vals):>9.1f}")
    toks = [s["tokens"] for s in steps if s.get("tokens")]
    if toks:
        print(f"{'tokens':<12}{pct(toks,50):>9.1f}")
    resets = [s for s in steps if (s.get("prefill_ms") or 0) > 800]
    print(f"slow prefill steps (>800ms): {len(resets)}/{len(steps)}")
    return 0


if __name__ == "__main__":
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="ws://127.0.0.1:8766/ws")
    ap.add_argument("--steps", type=int, default=25)
    ap.add_argument("--idle-timeout", type=float, default=90)
    a = ap.parse_args()
    raise SystemExit(asyncio.run(run(a.url, a.steps, a.idle_timeout)))
