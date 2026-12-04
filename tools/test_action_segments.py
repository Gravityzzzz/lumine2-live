#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""离线验证 live/agent.py 的分段执行（SegmentActionExecutor）。

不碰真实键鼠 / 不需要 GPU / 不需要游戏和服务：
  * 把 live.agent 里的 set_key / move_mouse / scroll 换成记录器；
  * 用 Agent 自己的 _apply_slice / _execute 跑"整块执行"；
  * 用 SegmentActionExecutor 跑"分段执行"，比较注入事件序列与最终状态。

    python tools/test_action_segments.py            # 等价性 + 合成时序
    python tools/test_action_segments.py --no-e2e   # 跳过 HTTP 端到端
"""
from __future__ import annotations

import argparse
import json
import os
import sys
import threading
import time
import types

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)
if os.path.join(ROOT, "vendor", "lumine2-client", "client") not in sys.path:
    sys.path.insert(0, os.path.join(ROOT, "vendor", "lumine2-client", "client"))
if os.path.join(ROOT, "tools") not in sys.path:
    sys.path.insert(0, os.path.join(ROOT, "tools"))

import live.agent as agent_mod                    # noqa: E402
from lumine2_client.model.action_protocol import (  # noqa: E402
    empty_action_batch, parse_output)

SegmentActionExecutor = agent_mod.SegmentActionExecutor
first_action_block = agent_mod.first_action_block

FAILURES = []
CHECKS = [0]


def check(name, ok, detail=""):
    CHECKS[0] += 1
    if not ok:
        FAILURES.append({"check": name, "detail": detail})
        print(f"  [FAIL] {name} {detail}")
    return ok


# ---------------------------------------------------------------- 记录器

CURRENT = None


def _rec_set_key(key, down):
    if CURRENT is not None:
        CURRENT.record(("key", key, bool(down)))


def _rec_move(dx, dy):
    if CURRENT is not None:
        CURRENT.record(("mouse", int(dx), int(dy)))


def _rec_scroll(wheel):
    if CURRENT is not None:
        CURRENT.record(("scroll", int(wheel)))


agent_mod.set_key = _rec_set_key
agent_mod.move_mouse = _rec_move
agent_mod.scroll = _rec_scroll


class Harness:
    """承载 Agent 的真实注入代码（_apply_keys/_apply_slice/_execute）。"""

    _apply_keys = agent_mod.Agent._apply_keys
    _apply_slice = agent_mod.Agent._apply_slice
    _execute = agent_mod.Agent._execute

    def __init__(self, enabled=True):
        self.cfg = types.SimpleNamespace(input=types.SimpleNamespace(enabled=enabled))
        self.stop_event = threading.Event()
        self.active_keys = set()
        self.mouse = [0, 0, 0]
        self.lock = threading.Lock()
        self.events = []
        self.log = []
        self.t0 = 0.0
        self.first_inject_s = None

    def begin(self):
        global CURRENT
        CURRENT = self
        with self.lock:
            self.events = []
            self.log = []
            self.first_inject_s = None
        self.stop_event.clear()
        self.active_keys = set()
        self.mouse = [0, 0, 0]
        self.t0 = time.perf_counter()

    def record(self, item):
        with self.lock:
            now = time.perf_counter() - self.t0
            if self.first_inject_s is None:
                self.first_inject_s = now
            self.events.append(item)
            self.log.append((now, item))

    def first_event_time(self, item):
        with self.lock:
            for when, event in self.log:
                if event == item:
                    return when
        return None

    def snapshot(self):
        with self.lock:
            return {"events": list(self.events),
                    "keys": sorted(self.active_keys),
                    "mouse": list(self.mouse)}


# ---------------------------------------------------------------- 用例
# 前两条是录制下来的真实响应（tmp/t8_ab_final/rows_t4.jsonl、tmp/t8_ab_t4/arm_t4.json），
# 其余是按协议构造的合法动作块（在录制日志里本机只出现过这两种真实回复）。
CASES = [
    ("recorded/no-op", "<|action_start|>0 0 0<|action_sep|><|action_sep|><|action_sep|><|action_sep|><|action_sep|><|action_sep|><|action_end|>", "recorded"),
    ("recorded/A-mouse", "<|action_start|>15 0 0<|action_sep|> A<|action_sep|> A<|action_sep|><|action_sep|><|action_sep|><|action_sep|><|action_end|>", "recorded"),
    ("empty-1slice", "<|action_start|>0 0 0<|action_sep|><|action_end|>", "synthetic"),
    ("seed-6xW", "<|action_start|>-10 0 0<|action_sep|> W<|action_sep|> W<|action_sep|> W<|action_sep|> W<|action_sep|> W<|action_sep|> W<|action_end|>", "config.seed_action"),
    ("single-key", "<|action_start|>0 0 0<|action_sep|> Space<|action_end|>", "synthetic"),
    ("mixed-mouse-keys", "<|action_start|>-7 13 0<|action_sep|> W<|action_sep|> Shift W<|action_sep|> W<|action_sep|><|action_sep|> Space<|action_end|>", "synthetic"),
    ("release-mid", "<|action_start|>3 4 0<|action_sep|> W<|action_sep|><|action_sep|><|action_end|>", "synthetic"),
    ("thought-prefix", "<|thought_start|>先走两步<|thought_end|><|action_start|>2 -9 0<|action_sep|> w<|action_end|>", "synthetic"),
    ("six-keys", "<|action_start|>1 -1 0<|action_sep|> W<|action_sep|> A<|action_sep|> S<|action_sep|> D<|action_sep|> Space<|action_sep|> Shift<|action_end|>", "synthetic"),
]


def split_text(text, pieces):
    """把文本切成 pieces 段（尽量均匀，落在字符边界）。"""
    pieces = max(1, min(pieces, len(text)))
    step = len(text) / float(pieces)
    out = []
    for index in range(pieces):
        start = int(round(index * step))
        end = int(round((index + 1) * step)) if index < pieces - 1 else len(text)
        out.append(text[start:end])
    return [p for p in out if p]


def run_whole(harness, text, chunk_ms):
    harness.begin()
    thought, actions = parse_output(first_action_block(text))
    harness._execute(actions, chunk_ms)
    return harness.snapshot()


def run_segment(harness, text, chunk_ms, deltas, gap_ms=0.0):
    harness.begin()
    ex = SegmentActionExecutor(harness._apply_slice, chunk_ms, harness.stop_event)
    for delta in deltas:
        ex.feed(delta)
        if gap_ms:
            time.sleep(gap_ms / 1000.0)
    ex.close()
    ex.wait_done()
    return harness.snapshot(), ex


def _hybrid_run(harness, deltas, chunk_ms):
    """按混合流式的节奏喂增量：[(延迟ms, 文本片段), ...]。"""
    harness.begin()
    ex = SegmentActionExecutor(harness._apply_slice, chunk_ms, harness.stop_event,
                               agent_mod._stream_safe_keys())
    marks = []
    for delay, piece in deltas:
        if delay:
            time.sleep(delay / 1000.0)
        marks.append((time.perf_counter() - harness.t0, piece))
        ex.feed(piece)
    ex.close()
    ex.wait_done()
    return harness.snapshot(), ex, marks


def test_hybrid(chunk_ms):
    print(f"\n[7] 混合流式：鼠标 + 安全键先放行，其余等整轮校验")
    rows = []
    harness = Harness()

    # (a) 正常一轮：鼠标段 40ms 到，安全键 W 紧随，E 与块尾在校验后才到
    full = ("<|action_start|>3 4 0<|action_sep|> W<|action_sep|> E"
            "<|action_sep|><|action_end|>")
    deltas = [(40, "<|action_start|>3 4 0<|action_sep|>"),
              (20, " W<|action_sep|>"),
              (80, " E<|action_sep|><|action_end|>")]
    whole = run_whole(harness, full, chunk_ms)
    snap, ex, marks = _hybrid_run(harness, deltas, chunk_ms)
    check("hybrid/final-equals-whole", snap == whole, diff_snapshots(whole, snap))
    w_at = harness.first_event_time(("key", "w", True))
    tail_at = marks[-1][0]
    check("hybrid/safe-key-pressed-before-tail", w_at is not None and w_at < tail_at,
          f"w@{w_at} tail@{tail_at}")
    print(f"  正常一轮     最终状态一致={snap == whole}；W 按下 {w_at * 1000:.0f}ms，尾段 {tail_at * 1000:.0f}ms")
    rows.append({"case": "hybrid-normal", "equal": snap == whole,
                 "w_at_ms": None if w_at is None else round(w_at * 1000, 1),
                 "tail_at_ms": round(tail_at * 1000, 1)})

    # (b) guard 重试：先放行了 attempt1 的前缀，服务端又把重试后的整段回复发下来
    retry_reply = "<|action_start|>0 0 0<|action_sep|><|action_sep|><|action_end|>"
    deltas2 = [(40, "<|action_start|>3 4 0<|action_sep|> W<|action_sep|>"), (60, retry_reply)]
    snap2, ex2, _ = _hybrid_run(harness, deltas2, chunk_ms)
    text2 = "".join(piece for _, piece in deltas2)
    invalid = False
    try:
        parse_output(first_action_block(text2))
    except ValueError:
        invalid = True
    check("rollback/concatenation-invalid", invalid, repr(text2[-60:]))
    pressed = sorted({e[1] for e in snap2["events"] if e[0] == "key"})
    check("rollback/only-safe-keys-pressed", set(pressed) <= {"w"}, str(pressed))
    check("rollback/no-unsafe-key", "e" not in pressed and "f" not in pressed, str(pressed))
    # 调用方按今天的错误路径收尾：停片 + 空动作块（释放按键）
    ex2.abort()
    harness.begin()
    harness._execute(empty_action_batch(), chunk_ms)
    settled = harness.snapshot()
    check("rollback/keys-released", settled["keys"] == [], str(settled["keys"]))
    print(f"  重试回滚     拼接非法={invalid}；注入的键={pressed}；收尾后 keys={settled['keys']}")
    rows.append({"case": "hybrid-rollback", "invalid_concat": invalid,
                 "pressed": pressed, "settled_keys": settled["keys"]})

    # (c) 纵深防御：服务端"违规"提前发了白名单外的键，客户端也不许提前按
    harness.begin()
    ex3 = SegmentActionExecutor(harness._apply_slice, chunk_ms, harness.stop_event,
                                agent_mod._stream_safe_keys())
    ex3.feed("<|action_start|>0 0 0<|action_sep|>")
    ex3.feed(" E<|action_sep|>")
    time.sleep(0.15)
    early_pressed = "e" in harness.active_keys
    close_at = time.perf_counter() - harness.t0
    ex3.feed("<|action_end|>")
    ex3.close()
    ex3.wait_done()
    e_at = harness.first_event_time(("key", "e", True))
    check("gate/unsafe-not-pressed-early", early_pressed is False, str(harness.active_keys))
    check("gate/pressed-after-validation", e_at is not None and e_at >= close_at,
          f"e@{e_at} close@{close_at}")
    print(f"  客户端闸门   校验前未按 E={not early_pressed}；校验后按下={e_at is not None}")
    rows.append({"case": "client-gate", "pressed_early": early_pressed,
                 "pressed_after_validation": e_at is not None,
                 "e_at_ms": None if e_at is None else round(e_at * 1000, 1),
                 "close_at_ms": round(close_at * 1000, 1)})

    # (d) keys 段畸形：先放行了 mouse + W，随后出现非法键名
    harness.begin()
    ex4 = SegmentActionExecutor(harness._apply_slice, chunk_ms, harness.stop_event,
                                agent_mod._stream_safe_keys())
    ex4.feed("<|action_start|>5 5 0<|action_sep|>")
    ex4.feed(" W<|action_sep|>")
    time.sleep(0.03)                 # 留时间让前两片真的注入
    started = harness.snapshot()
    ex4.feed(" Foo<|action_sep|>")
    ex4.feed("<|action_end|>")
    ex4.close()
    ex4.wait_done()
    injected = harness.snapshot()
    keys_pressed = [e[1] for e in injected["events"] if e[0] == "key"]
    ex4.abort()
    harness._execute(empty_action_batch(), chunk_ms)
    after = harness.snapshot()
    started_keys = [e[1] for e in started["events"] if e[0] == "key"]
    check("malformed-keys/safe-key-injected-early", "w" in started_keys, str(started_keys))
    check("malformed-keys/error", ex4.error is not None, str(ex4.error))
    check("malformed-keys/only-safe-keys", set(keys_pressed) <= {"w"}, str(keys_pressed))
    check("malformed-keys/no-waiting-key", "e" not in keys_pressed and "f" not in keys_pressed,
          str(keys_pressed))
    check("malformed-keys/released", after["keys"] == [], str(after["keys"]))
    print(f"  keys 段畸形  error={ex4.error!r}；注入的键={sorted(set(keys_pressed))}；"
          f"收尾后 keys={after['keys']}")
    rows.append({"case": "malformed-keys", "error": ex4.error,
                 "keys_pressed": sorted(set(keys_pressed)), "released": after["keys"]})
    return rows


def test_hybrid_e2e(chunk_ms=33):
    print(f"\n[8] HTTP 混合流式端到端（mock 服务端按 45/20/90ms 三段放行）")
    from mock_sash_stream import MockSashServer
    from live.sash_client import SashClient

    full = ("<|action_start|>3 4 0<|action_sep|> W<|action_sep|> E"
            "<|action_sep|><|action_end|>")
    pieces = [(45.0, "<|action_start|>3 4 0<|action_sep|>"),
              (20.0, " W<|action_sep|>"),
              (90.0, " E<|action_sep|><|action_end|>")]
    server = MockSashServer(pieces).start()
    try:
        client = SashClient(server.url, "mock", "推进游戏主线剧情")
        harness = Harness()
        whole = run_whole(harness, full, chunk_ms)

        harness.begin()
        ex = SegmentActionExecutor(harness._apply_slice, chunk_ms, harness.stop_event,
                                   agent_mod._stream_safe_keys())
        arrivals = []

        def on_delta(chunk):
            arrivals.append((time.perf_counter() - harness.t0, chunk))
            ex.feed(chunk)

        text, info = client.complete_stream("QUJD", on_delta=on_delta)
        ex.close()
        ex.wait_done()
        snap = harness.snapshot()
        w_at = harness.first_event_time(("key", "w", True))
        e_at = harness.first_event_time(("key", "e", True))
        tail_at = arrivals[-1][0]
        check("hybrid-e2e/text", text == full, repr(text))
        check("hybrid-e2e/equal-whole", snap == whole, diff_snapshots(whole, snap))
        check("hybrid-e2e/w-before-tail", w_at is not None and w_at < tail_at,
              f"w@{w_at} tail@{tail_at}")
        check("hybrid-e2e/e-not-before-tail", e_at is not None and e_at >= tail_at - 0.005,
              f"e@{e_at} tail@{tail_at}")
        print(f"  W 按下 {w_at * 1000:.0f}ms，E 按下 {e_at * 1000:.0f}ms，"
              f"尾段到达 {tail_at * 1000:.0f}ms；最终状态一致={snap == whole}")
        return {"w_at_ms": round(w_at * 1000, 1), "e_at_ms": round(e_at * 1000, 1),
                "tail_at_ms": round(tail_at * 1000, 1),
                "equal_whole": snap == whole, "delta_count": info.get("delta_count")}
    finally:
        server.stop()


def diff_snapshots(a, b):
    if a["events"] == b["events"]:
        return ""
    for index, (x, y) in enumerate(zip(a["events"], b["events"])):
        if x != y:
            return f"event[{index}] whole={x} seg={y} (n {len(a['events'])} vs {len(b['events'])})"
    return f"length {len(a['events'])} vs {len(b['events'])}"


# ---------------------------------------------------------------- 等价性

def test_equivalence(chunk_ms):
    print(f"\n[1] 等价性：分段执行 vs 整块执行（chunk_ms={chunk_ms}）")
    harness = Harness()
    rows = []
    for name, text, source in CASES:
        whole = run_whole(harness, text, chunk_ms)
        # (a) 服务端整轮缓冲：一个全量 delta（今天的实际情形）
        buffered, ex_b = run_segment(harness, text, chunk_ms, [text])
        check(f"{name}/buffered", buffered == whole and ex_b.active and not ex_b.error,
              diff_snapshots(whole, buffered))
        # (b) 逐段到达：13 段随机切分 + 3ms 间隔
        pieces = split_text(text, 13)
        split, ex_s = run_segment(harness, text, chunk_ms, pieces, gap_ms=3.0)
        check(f"{name}/split13", split == whole and ex_s.active and not ex_s.error,
              diff_snapshots(whole, split))
        rows.append({"case": name, "source": source, "events": len(whole["events"]),
                     "keys": whole["keys"], "mouse": whole["mouse"],
                     "ok_buffered": buffered == whole, "ok_split": split == whole})
        print(f"  {name:22s} src={source:18s} events={len(whole['events']):2d} "
              f"keys={whole['keys']} mouse={whole['mouse']} ok")
    return rows


def test_fallbacks(chunk_ms):
    print(f"\n[2] 兜底：注入前失败必须回退到整块执行")
    harness = Harness()
    rows = []

    # 滚轮步：每片分摊取决于最终片数，必须回退
    wheel_text = "<|action_start|>0 0 120<|action_sep|> W<|action_end|>"
    buffered, ex = run_segment(harness, wheel_text, chunk_ms, [wheel_text])
    check("wheel/fallback", ex.active is False and ex.fallback is True, str(ex.error))
    check("wheel/no-input", buffered["events"] == [] and buffered["keys"] == [],
          str(buffered["events"]))
    # 回退路径：调用方拿到整块后照旧整体执行，结果必须和直接整体执行一致
    harness.begin()
    _thought, actions = parse_output(first_action_block(wheel_text))
    harness._execute(actions, chunk_ms)
    after_fallback = harness.snapshot()
    whole = run_whole(harness, wheel_text, chunk_ms)
    check("wheel/fallback-equals-whole", after_fallback == whole,
          diff_snapshots(whole, after_fallback))
    rows.append({"case": "wheel", "fallback": True, "injected": False})
    print(f"  wheel          fallback={ex.fallback} injected={ex.active} -> 整体执行")

    # 鼠标段非法：parse_output 也会拒绝，两边的"整块执行"都是空动作块
    bad_text = "<|action_start|>1 2<|action_sep|> W<|action_end|>"
    _, ex2 = run_segment(harness, bad_text, chunk_ms, [bad_text])
    check("bad-mouse/fallback", ex2.active is False and ex2.fallback is True, str(ex2.error))
    print(f"  bad-mouse      fallback={ex2.fallback} injected={ex2.active} error={ex2.error}")
    rows.append({"case": "bad-mouse", "fallback": True, "injected": False,
                 "error": ex2.error})

    # 注入后才发现非法（第 2 片键名非法）：停止后续片，调用方执行空动作块收敛
    late_text = "<|action_start|>0 0 0<|action_sep|> W<|action_sep|> Foo<|action_end|>"
    snap, ex3 = run_segment(harness, late_text, chunk_ms, split_text(late_text, 9), gap_ms=2.0)
    check("late-error/detected", ex3.active is True and ex3.error is not None, str(ex3.error))
    ex3.abort()
    # 调用方按今天的错误路径收尾
    harness.begin()
    harness._execute(empty_action_batch(), chunk_ms)
    fallback_state = harness.snapshot()
    check("late-error/converges-empty", fallback_state["keys"] == [] and fallback_state["mouse"] == [0, 0, 0],
          str(fallback_state))
    print(f"  late-error     detected={ex3.error!r} 收敛后 keys={fallback_state['keys']}")
    rows.append({"case": "late-error", "injected": True, "error": ex3.error,
                 "intermediate_events": len(snap["events"])})
    return rows


def test_carry_over(chunk_ms):
    print(f"\n[3] 跨步按键保持（W 一直按着，下一步松开）")
    step1 = "<|action_start|>0 0 0<|action_sep|> W<|action_sep|> W<|action_sep|> W<|action_sep|> W<|action_sep|> W<|action_sep|> W<|action_end|>"
    step2 = "<|action_start|>0 0 0<|action_sep|><|action_end|>"
    harness = Harness()

    harness.begin()
    _, actions1 = parse_output(first_action_block(step1))
    harness._execute(actions1, chunk_ms)
    _, actions2 = parse_output(first_action_block(step2))
    harness._execute(actions2, chunk_ms)
    whole_first = harness.snapshot()

    harness.begin()
    ex1 = SegmentActionExecutor(harness._apply_slice, chunk_ms, harness.stop_event)
    ex1.feed(step1)
    ex1.close()
    ex1.wait_done()
    mid_keys = sorted(harness.active_keys)
    ex2 = SegmentActionExecutor(harness._apply_slice, chunk_ms, harness.stop_event)
    ex2.feed(step2)
    ex2.close()
    ex2.wait_done()
    seg_first = harness.snapshot()

    check("carry/keys-held-after-step1", mid_keys == ["w"], str(mid_keys))
    check("carry/final-equals", seg_first == whole_first, diff_snapshots(whole_first, seg_first))
    print(f"  第一步后按住 keys={mid_keys}；两步后 events 一致={seg_first == whole_first}")
    return {"held_after_step1": mid_keys, "equal": seg_first == whole_first}


def test_safety(chunk_ms):
    print(f"\n[4] 安全：急停（stop_event）与 abort 必须立刻停手")
    text = "<|action_start|>5 5 0<|action_sep|> W<|action_sep|> W<|action_sep|> W<|action_sep|> W<|action_sep|> W<|action_sep|> W<|action_end|>"
    harness = Harness()
    harness.begin()
    ex = SegmentActionExecutor(harness._apply_slice, 40, harness.stop_event)
    ex.feed(text)
    ex.close()
    time.sleep(0.09)                 # 大约跑过 2 片
    harness.stop_event.set()
    ex.wait_done(2.0)
    events = harness.snapshot()["events"]
    check("stop/aborts-early", len(events) < 12, f"events={len(events)}")
    check("stop/last-slice-not-completed", not ex.thread.is_alive(), "thread still alive")
    print(f"  急停后注入事件 {len(events)} 条，线程存活={ex.thread.is_alive()}")

    harness.stop_event.clear()
    harness.begin()
    ex2 = SegmentActionExecutor(harness._apply_slice, 40, harness.stop_event)
    ex2.feed(text)
    ex2.close()
    time.sleep(0.05)
    ex2.abort()
    check("abort/thread-stopped", not ex2.thread.is_alive(), "thread still alive")
    print(f"  abort() 后线程存活={ex2.thread.is_alive()}")
    return {"events_before_stop": len(events)}


# ---------------------------------------------------------------- 时序

SCHEDULE = [
    (45.0, "<|action_start|>"),
    (0.0, "3 4 0"),
    (0.0, "<|action_sep|>"),
    (20.0, " W"),
    (20.0, "<|action_sep|>"),
    (20.0, " W"),
    (15.0, "<|action_sep|>"),
    (30.0, "<|action_end|>"),
]


def test_timing_synthetic(chunk_ms=33):
    print(f"\n[5] 合成时序：同一 150ms 生成过程，两种到达方式的首个注入时刻")
    text = "".join(piece for _, piece in SCHEDULE)
    harness = Harness()

    harness.begin()
    time.sleep(sum(d for d, _ in SCHEDULE) / 1000.0)
    _, actions = parse_output(first_action_block(text))
    harness._execute(actions, chunk_ms)
    whole_first = harness.first_inject_s

    harness.begin()
    ex = SegmentActionExecutor(harness._apply_slice, chunk_ms, harness.stop_event)
    for delay, piece in SCHEDULE:
        if delay:
            time.sleep(delay / 1000.0)
        ex.feed(piece)
    ex.close()
    ex.wait_done()
    seg_first = harness.first_inject_s

    ok = seg_first is not None and whole_first is not None
    check("timing/early", ok and seg_first < whole_first - 0.05,
          f"whole={whole_first} seg={seg_first}")
    print(f"  整块到达 首个注入 {whole_first * 1000:.1f} ms；分段到达 {seg_first * 1000:.1f} ms；"
          f"提前 {(whole_first - seg_first) * 1000:.1f} ms")
    return {"whole_first_ms": whole_first * 1000, "seg_first_ms": seg_first * 1000,
            "saving_ms": (whole_first - seg_first) * 1000}


def test_timing_e2e(chunk_ms=33):
    print(f"\n[6] HTTP 端到端（mock SSE 服务端，合成节奏，无 GPU）")
    from mock_sash_stream import MockSashServer
    from live.sash_client import SashClient

    text = "".join(piece for _, piece in SCHEDULE)
    server = MockSashServer(SCHEDULE).start()
    try:
        client = SashClient(server.url, "mock", "推进游戏主线剧情", prompt_path=None)

        harness = Harness()
        harness.begin()
        reply, info = client.complete("QUJD")
        check("e2e/nonstream-text", reply == text, f"got {reply!r}")
        _, actions = parse_output(first_action_block(reply))
        harness._execute(actions, chunk_ms)
        whole_first = harness.first_inject_s

        harness.begin()
        ex = SegmentActionExecutor(harness._apply_slice, chunk_ms, harness.stop_event)
        reply2, info2 = client.complete_stream("QUJD", on_delta=ex.feed)
        ex.close()
        ex.wait_done()
        seg_first = harness.first_inject_s

        check("e2e/stream-text", reply2 == text, f"got {reply2!r}")
        check("e2e/stream-flag", info2.get("stream") is True and info2.get("delta_count") == len(SCHEDULE),
              json.dumps({k: info2.get(k) for k in ("stream", "delta_count")}))
        check("e2e/tokens", info2.get("output_tokens") == 14, str(info2.get("output_tokens")))
        check("e2e/early", seg_first < whole_first - 0.05, f"whole={whole_first} seg={seg_first}")
        print(f"  整块 {whole_first * 1000:.1f} ms / 分段 {seg_first * 1000:.1f} ms / "
              f"提前 {(whole_first - seg_first) * 1000:.1f} ms（delta 数 {info2.get('delta_count')}）")
        return {"whole_first_ms": whole_first * 1000, "seg_first_ms": seg_first * 1000,
                "saving_ms": (whole_first - seg_first) * 1000,
                "delta_count": info2.get("delta_count"),
                "server_total_ms": server.total_ms}
    finally:
        server.stop()


def main() -> int:
    parser = argparse.ArgumentParser()
    parser.add_argument("--chunk-ms", type=int, default=8)
    parser.add_argument("--no-e2e", action="store_true")
    parser.add_argument("--report", default=os.path.join(ROOT, "tmp", "action_segments_report.json"))
    args = parser.parse_args()

    report = {}
    report["equivalence"] = test_equivalence(args.chunk_ms)
    report["fallbacks"] = test_fallbacks(args.chunk_ms)
    report["carry_over"] = test_carry_over(args.chunk_ms)
    report["safety"] = test_safety(args.chunk_ms)
    report["timing_synthetic"] = test_timing_synthetic()
    report["hybrid"] = test_hybrid(args.chunk_ms)
    if not args.no_e2e:
        report["hybrid_e2e"] = test_hybrid_e2e()
    if not args.no_e2e:
        report["timing_e2e"] = test_timing_e2e()

    report["checks"] = CHECKS[0]
    report["failures"] = FAILURES
    with open(args.report, "w", encoding="utf-8") as fh:
        json.dump(report, fh, ensure_ascii=False, indent=1)
    print(f"\n检查 {CHECKS[0]} 项，失败 {len(FAILURES)} 项；报告 {args.report}")
    return 0 if not FAILURES else 1


if __name__ == "__main__":
    raise SystemExit(main())
