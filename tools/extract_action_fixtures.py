#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Extract real recorded action-block replies into a fixture file.

Sources (read-only): tmp/sash_8001.jsonl request events and tmp/t8_ab_final/rows_*.jsonl.
Output: tmp/action_fixtures.json  {source, prompt, turns:[{src, raw}]}
"""
from __future__ import annotations
import json, os, sys, hashlib

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
TMP = os.path.join(ROOT, "tmp")
OUT = os.path.join(TMP, "action_fixtures.json")


def action_block(raw: str) -> str | None:
    if not raw:
        return None
    s = raw.find("<|action_start|>")
    if s < 0:
        return None
    e = raw.find("<|action_end|>", s)
    if e < 0:
        return None
    return raw[s:e + len("<|action_end|>")]


def main() -> int:
    seen: dict[str, dict] = {}
    keys_sample = None

    jl = os.path.join(TMP, "sash_8001.jsonl")
    if os.path.exists(jl):
        with open(jl, encoding="utf-8", errors="replace") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    ev = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if not isinstance(ev, dict):
                    continue
                if keys_sample is None and ev.get("event") == "request":
                    keys_sample = sorted(ev.keys())
                for field in ("reply", "response", "assistant", "action"):
                    raw = ev.get(field)
                    if isinstance(raw, str) and "<|action_start|>" in raw:
                        blk = action_block(raw)
                        if blk is not None:
                            h = hashlib.sha256(blk.encode()).hexdigest()[:16]
                            if h not in seen:
                                seen[h] = {"src": "tmp/sash_8001.jsonl:%s" % field,
                                           "raw": blk, "ctx_len": len(raw), "kind": ev.get("event")}
                        break

    for name in ("rows_t4.jsonl", "rows_t8.jsonl"):
        p = os.path.join(TMP, "t8_ab_final", name)
        if not os.path.exists(p):
            p2 = os.path.join(TMP, "t8_ab_t4", name)
            p = p2 if os.path.exists(p2) else p
        if not os.path.exists(p):
            continue
        with open(p, encoding="utf-8", errors="replace") as fh:
            for line in fh:
                line = line.strip()
                if not line:
                    continue
                try:
                    row = json.loads(line)
                except json.JSONDecodeError:
                    continue
                raw = row.get("reply_head") or ""
                blk = action_block(raw)
                if blk is not None:
                    h = hashlib.sha256(blk.encode()).hexdigest()[:16]
                    if h not in seen:
                        seen[h] = {"src": "tmp/t8_ab_final/%s:reply_head" % name, "raw": blk,
                                   "ctx_len": len(raw), "kind": "bench_row"}

    payload = {"sources": ["tmp/sash_8001.jsonl", "tmp/t8_ab_final/rows_t4.jsonl",
                           "tmp/t8_ab_final/rows_t8.jsonl"],
               "request_event_keys_sample": keys_sample,
               "turns": list(seen.values())}
    with open(OUT, "w", encoding="utf-8") as fh:
        json.dump(payload, fh, ensure_ascii=False, indent=1)
    print("unique action blocks:", len(payload["turns"]))
    if keys_sample:
        print("request event keys:", keys_sample)
    for t in payload["turns"][:12]:
        print("  ", t["kind"], repr(t["raw"])[:120], "<-", t["src"])
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
