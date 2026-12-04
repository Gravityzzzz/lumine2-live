"""Small percentile helpers for the live latency read-outs."""

from __future__ import annotations

import statistics
import threading
from collections import deque


class Sample:
    def __init__(self, size: int = 400):
        self.values: deque[float] = deque(maxlen=size)
        self._lock = threading.Lock()

    def add(self, value: float | None) -> None:
        if value is None:
            return
        with self._lock:
            self.values.append(float(value))

    def snapshot(self) -> dict:
        with self._lock:
            data = list(self.values)
        if not data:
            return {"n": 0, "p50": None, "p95": None, "mean": None}
        ordered = sorted(data)
        return {
            "n": len(data),
            "p50": round(statistics.median(ordered), 1),
            "p95": round(_percentile(ordered, 95), 1),
            "mean": round(statistics.fmean(ordered), 1),
        }

    @property
    def p50(self) -> float | None:
        return self.snapshot()["p50"]


def _percentile(ordered: list[float], pct: float) -> float:
    if len(ordered) == 1:
        return ordered[0]
    pos = (len(ordered) - 1) * pct / 100.0
    low = int(pos)
    high = min(low + 1, len(ordered) - 1)
    frac = pos - low
    return ordered[low] * (1 - frac) + ordered[high] * frac
