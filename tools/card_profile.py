"""Measure sustained clocks, power draw and effective memory bandwidth under decode load.

Fills the gap between paper specs and what this specific card actually does:
power-limit unlocks do not raise the bandwidth wall that limits single-stream
decode, and only raise compute through sustained clocks.

    .venv\\Scripts\\python.exe tools/card_profile.py [--seconds 25]
"""

from __future__ import annotations

import argparse
import json
import statistics
import subprocess
import sys
import threading
import time
import urllib.request

BASE = "http://127.0.0.1:8099"
# bytes of model weights that must be read once per decoded token
WEIGHTS = {
    "Q8_0": 9.1e9,
    "Q4_K_M": 5.55e9,
    "bf16": 18.4e9,
}


def smi(fields: str) -> list[str]:
    out = subprocess.run(
        ["nvidia-smi", f"--query-gpu={fields}", "--format=csv,noheader,nounits"],
        capture_output=True, text=True, timeout=5)
    return [x.strip() for x in out.stdout.strip().split(",")]


class Sampler(threading.Thread):
    def __init__(self, stop: threading.Event):
        super().__init__(daemon=True)
        self.stop = stop
        self.samples: list[dict] = []

    def run(self):
        while not self.stop.is_set():
            try:
                sm, mem = smi("clocks.sm,clocks.mem")
                pw, util, temp = smi("power.draw,utilization.gpu,temperature.gpu")
                self.samples.append({"sm": int(sm), "mem": int(mem),
                                     "power": float(pw), "util": int(util), "temp": int(temp)})
            except Exception:
                pass
            time.sleep(0.5)


def decode_bench(seconds: float) -> dict:
    prompt = "请用中文连续写一段关于人工智能发展的长文，不少于 300 字。"
    body = json.dumps({
        "model": "Lumine2",
        "messages": [{"role": "user", "content": prompt}],
        "max_tokens": 256, "temperature": 0.0, "stream": False,
    }).encode()
    times, toks = [], []
    deadline = time.time() + seconds
    while time.time() < deadline:
        req = urllib.request.Request(f"{BASE}/v1/chat/completions", data=body,
                                     headers={"Content-Type": "application/json"})
        try:
            with urllib.request.urlopen(req, timeout=120) as r:
                data = json.load(r)
        except Exception as exc:
            print("request failed:", exc, file=sys.stderr)
            break
        t = data.get("timings") or {}
        if t.get("predicted_per_second"):
            times.append(t["predicted_per_second"])
            toks.append(t.get("predicted_n"))
    return {"tok_s": statistics.median(times) if times else None,
            "runs": len(times), "tokens": int(statistics.median(toks)) if toks else None}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--seconds", type=float, default=25.0)
    ap.add_argument("--weights", default="Q8_0", choices=list(WEIGHTS))
    args = ap.parse_args()

    print(f"weights assumed: {args.weights} ({WEIGHTS[args.weights] / 1e9:.2f} GB)")
    print("idle:", smi("clocks.sm,clocks.mem,power.draw,power.limit"))

    stop = threading.Event()
    sampler = Sampler(stop)
    sampler.start()
    result = decode_bench(args.seconds)
    stop.set()
    sampler.join(timeout=2)

    if not result["runs"]:
        print("no successful runs")
        return 1

    s = sampler.samples
    def stat(key, fn=max):
        vals = [x[key] for x in s]
        return fn(vals) if vals else None

    print(f"\ndecode: {result['tok_s']:.1f} tok/s  ({result['runs']} runs, {result['tokens']} tok each)")
    print(f"sustained SM clock : {stat('sm')} MHz (max seen)")
    print(f"sustained mem clock: {stat('mem')} MHz")
    print(f"power draw         : {stat('power')} W peak (limit {smi('power.limit')[0]} W)")
    print(f"GPU util           : {stat('util')} %")
    print(f"temperature        : {stat('temp')} C")

    bw = result["tok_s"] * WEIGHTS[args.weights]
    print(f"\neffective bandwidth: {bw / 1e9:.0f} GB/s "
          f"({bw / 1008e9 * 100:.0f}% of the 1008 GB/s spec)")
    print("note: decode is bandwidth-bound, so a power-limit unlock moves this only via memory OC")
    return 0


if __name__ == "__main__":
    sys.exit(main())
