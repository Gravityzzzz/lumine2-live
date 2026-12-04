#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""Lumine2 Live — 本地 mock 服务器（仅标准库，无第三方依赖）

用途
----
在没有真实推理后端时，按 docs/API.md 的契约把覆盖层页面跑起来：
    /            -> web/index.html
    /style.css   -> web/style.css
    /app.js      -> web/app.js
    /ws          -> WebSocket，单向推送 hello / frame / step / ledger / stats
    /api/state   -> 最近状态快照（与 step 同构，外加 running）
    /api/ledger  -> 与 ledger 帧同构
    /mock        -> 302 到 /?mock=1（走前端内置假数据，不需要 WS）

节奏：frame 6 fps、step 每 1.2 s、stats 每 2 s。

说明：标准库没有 JPEG 编码器，因此帧用 zlib 手写 PNG 生成；
      data-jpeg 字段里的 base64 实际是 PNG，前端按魔数自动识别 MIME。
      真实后端应发送 JPEG（web/app.js 同样兼容）。

启动：
    python tools/mock_server.py --port 8799
"""

from __future__ import annotations

import argparse
import base64
import collections
import hashlib
import json
import math
import os
import queue
import random
import select
import socket
import struct
import sys
import threading
import time
import zlib
from datetime import datetime
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

WS_GUID = "258EAFA5-E914-47DA-95CA-C5AB0DC85B11"
WEB_ROOT = Path(__file__).resolve().parent.parent / "web"

FRAME_FPS = 6.0
STEP_PERIOD = 1.2
STATS_PERIOD = 2.0

# ---------------------------------------------------------------- 假数据

THOUGHTS = [
    "前方是丘丘人营地，先别拉仇恨，从右侧岩壁后面绕过去，顺便记住火把的位置。",
    "血条已经掉到四成以下，先退回风场外侧，用甜甜花酿鸡回血，不然下一波容易翻车。",
    "地上有可拾取的晶蝶，先按 F 捡起来，再沿溪水往北走，目标点还在 120 米开外。",
    "镜头被树挡住了，先按住右键转一下视角，确认背后没有遗迹守卫再往前走。",
    "体力条只剩三分之一，冲刺过去会掉进水里，还是走桥面稳妥。",
    "传送锚点就在左前方，先标记一下，等会儿如果打不过可以直接回来。",
    "屏幕上弹出了「获得成就」，先点掉，避免挡住后续的血条读取。",
    "怪物的护盾还没破，用火元素打反应会快一点，先切香菱开大招。",
    "当前帧里有三个可交互物，最近的是右下角的宝箱，先过去看看。",
    "前方水面反光太强，画面识别置信度只有 0.61，放慢脚步重新对齐一次视角。",
    "这个方向已经走过了，掉头从台阶上二楼，地图上还有一块没探索的楔形区域。",
    "夜兰能量满了，先开元素爆发跑图，能省下大概 6 秒。",
    "刚才那一下判定好像没打中，怪还站着，绕到侧面再补一刀。",
    "看到远处的七天神像了，先过去点亮，把地图这一片解锁。",
    "队伍里有一个角色残血，趁现在没敌人，先切出来吃一口料理。",
    "楼梯口有个宝箱，按 F 打开之后继续沿右侧墙根走，能避开巡逻的愚人众。",
]

ACTIONS = ["W W W W", "Space", "LMB LMB LMB", "Q", "E E", "Shift + W", "F", ""]

LEDGER_ROWS = [
    {"id": "01", "name": "抓屏后端 BitBlt → DXGI", "before": "6.8 ms", "after": "2.1 ms", "delta": "-4.7 ms", "status": "done"},
    {"id": "02", "name": "原生 FP8 张量核注意力", "before": "3.9 ms", "after": "1.2 ms", "delta": "-2.7 ms", "status": "done"},
    {"id": "03", "name": "FP8 快速累加输出", "before": "2.1 ms", "after": "1.4 ms", "delta": "-0.7 ms", "status": "done"},
    {"id": "04", "name": "显存预填充", "before": "1200 ms", "after": "1080 ms", "delta": "-120 ms", "status": "done"},
    {"id": "05", "name": "注意力内核调优", "before": "38.4 ms", "after": "26.1 ms", "delta": "-12.3 ms", "status": "done"},
    {"id": "06", "name": "两行开头 / 首个回复", "before": "1.4 ms", "after": "0.6 ms", "delta": "-0.8 ms", "status": "done"},
    {"id": "07", "name": "主干整图 · CUDA Graph", "before": "6.5 ms", "after": "4.0 ms", "delta": "-2.5 ms", "status": "done"},
    {"id": "08", "name": "gate/up 融合", "before": "9.2 ms", "after": "6.8 ms", "delta": "-2.4 ms", "status": "done"},
    {"id": "09", "name": "长草稿解码", "before": "24.0 ms", "after": "17.0 ms", "delta": "-7.0 ms", "status": "done"},
    {"id": "10", "name": "宽越录 CUDA Graph", "before": "86.0 ms", "after": "62.0 ms", "delta": "-24.0 ms", "status": "done"},
    {"id": "11", "name": "宽越注意力", "before": "4.2 ms", "after": "3.1 ms", "delta": "-1.1 ms", "status": "done"},
    {"id": "12", "name": "按键 + 鼠标合并", "before": "0.5 ms", "after": "0.2 ms", "delta": "-0.3 ms", "status": "done"},
    {"id": "13", "name": "帧传输 · 零拷贝", "before": "1.6 ms", "after": "—", "delta": "—", "status": "todo"},
    {"id": "14", "name": "NVDEC 独立上下文", "before": "8.7 ms", "after": "3.2 ms", "delta": "-5.5 ms", "status": "done"},
    {"id": "15", "name": "解码帧直接回放", "before": "7.1 ms", "after": "2.9 ms", "delta": "-4.2 ms", "status": "done"},
    {"id": "16", "name": "客户端采集 · 6 fps", "before": "44.0 ms", "after": "—", "delta": "—", "status": "todo"},
]

# ------------------------------------------------------------ PNG 场景

SCENE_W, SCENE_H = 768, 432
HORIZON = int(SCENE_H * 0.60)


def _fill(rows, x0, y0, x1, y1, color):
    x0 = max(0, int(x0))
    y0 = max(0, int(y0))
    x1 = min(SCENE_W, int(x1))
    y1 = min(SCENE_H, int(y1))
    if x1 <= x0 or y1 <= y0:
        return
    span = bytes(color) * (x1 - x0)
    for y in range(y0, y1):
        rows[y][x0 * 3:x1 * 3] = span


def _poly(rows, pts, color):
    ys = [p[1] for p in pts]
    y0 = max(0, int(min(ys)))
    y1 = min(SCENE_H, int(max(ys)) + 1)
    n = len(pts)
    span = bytes(color)
    for y in range(y0, y1):
        xs = []
        for i in range(n):
            ax, ay = pts[i]
            bx, by = pts[(i + 1) % n]
            if (ay <= y < by) or (by <= y < ay):
                xs.append(ax + (y - ay) * (bx - ax) / (by - ay))
        if len(xs) >= 2:
            xs.sort()
            a = max(0, int(xs[0]))
            b = min(SCENE_W, int(xs[-1]) + 1)
            if b > a:
                rows[y][a * 3:b * 3] = span * (b - a)


def _disc(rows, cx, cy, r, color):
    if r <= 0:
        return
    span = bytes(color)
    for y in range(max(0, int(cy - r)), min(SCENE_H, int(cy + r) + 1)):
        dy = y - cy
        if abs(dy) > r:
            continue
        dx = math.sqrt(max(0.0, r * r - dy * dy))
        a = max(0, int(cx - dx))
        b = min(SCENE_W, int(cx + dx) + 1)
        if b > a:
            rows[y][a * 3:b * 3] = span * (b - a)


def _ring(rows, cx, cy, r, color, thickness=1.6):
    span = bytes(color)
    inner_r = max(0.0, r - thickness)
    for y in range(max(0, int(cy - r)), min(SCENE_H, int(cy + r) + 1)):
        dy = y - cy
        if abs(dy) > r:
            continue
        outer = math.sqrt(max(0.0, r * r - dy * dy))
        if abs(dy) < inner_r:
            inner = math.sqrt(max(0.0, inner_r * inner_r - dy * dy))
        else:
            inner = 0.0
        for a, b in ((cx - outer, cx - inner), (cx + inner, cx + outer)):
            xa = max(0, int(a))
            xb = min(SCENE_W, int(b) + 1)
            if xb > xa:
                rows[y][xa * 3:xb * 3] = span * (xb - xa)


def _ridge(rows, base, amp, color, phase):
    seg = bytes(color) * 2
    for x in range(0, SCENE_W, 2):
        top = int(
            base
            - amp * (0.55 + 0.45 * math.sin(x * 0.011 + phase))
            - amp * 0.4 * math.sin(x * 0.0031 + phase * 2.1)
        )
        top = max(0, top)
        bottom = min(SCENE_H, base)
        for y in range(top, bottom):
            rows[y][x * 3:x * 3 + 6] = seg


SUN_X = int(SCENE_W * 0.70)
SUN_Y = HORIZON - 62


def _build_background():
    """一次性生成静态背景：夜空 / 夕阳辉光 / 山脊 / 水面 / 石板路 / 树影。

    每帧只做一次字节拷贝，逐像素的活儿全部在这里做掉。
    """
    rows = []
    for y in range(SCENE_H):
        if y < HORIZON:
            t = y / HORIZON
            r = int(10 + 52 * t ** 2.3)
            g = int(17 + 38 * t ** 2.5)
            b = int(32 + 28 * t ** 2.1)
            color = (min(255, r), min(255, g), min(255, b))
        else:
            t = (y - HORIZON) / (SCENE_H - HORIZON)
            k = 1.0 - 0.28 * t
            color = (int(26 * k), int(36 * k), int(38 * k))
        rows.append(bytearray(bytes(color) * SCENE_W))

    # 夕阳辉光（只在天空区域叠加，避免糊到地面）
    radius = 250.0
    x0, x1 = max(0, int(SUN_X - radius)), min(SCENE_W, int(SUN_X + radius))
    y0, y1 = max(0, int(SUN_Y - radius)), min(HORIZON, int(SUN_Y + radius))
    for y in range(y0, y1):
        dy = y - SUN_Y
        row = rows[y]
        for x in range(x0, x1):
            dx = x - SUN_X
            d2 = (dx * dx + dy * dy) / (radius * radius)
            if d2 >= 1.0:
                continue
            f = (1.0 - d2) ** 2.2
            i = x * 3
            row[i] = min(255, row[i] + int(110 * f))
            row[i + 1] = min(255, row[i + 1] + int(70 * f))
            row[i + 2] = min(255, row[i + 2] + int(26 * f))

    _disc(rows, SUN_X, SUN_Y, 14, (255, 230, 182))
    _disc(rows, SUN_X, SUN_Y, 9, (255, 246, 222))

    _ridge(rows, HORIZON + 2, 46, (13, 22, 34), 0.6)
    _ridge(rows, HORIZON + 10, 30, (9, 16, 26), 2.4)

    # 远景水面
    _poly(rows, [
        (int(SCENE_W * 0.30), HORIZON), (SCENE_W, HORIZON),
        (SCENE_W - 40, HORIZON + 58), (int(SCENE_W * 0.24), HORIZON + 58),
    ], (18, 30, 34))

    # 水面上的暖色反光
    for i in range(58):
        y = HORIZON + i
        half = int(6 + i * 1.2)
        xc = SUN_X + int(math.sin(i * 0.45) * 3)
        f = 1.0 - i / 62.0
        _fill(rows, xc - half, y, xc + half, y + 1,
              (int(22 + 26 * f), int(32 + 20 * f), int(36 + 10 * f)))

    # 石板路
    _poly(rows, [
        (int(SCENE_W * 0.32), SCENE_H), (int(SCENE_W * 0.43), HORIZON + 26),
        (int(SCENE_W * 0.57), HORIZON + 26), (int(SCENE_W * 0.76), SCENE_H),
    ], (32, 41, 42))

    # 路面石板
    for i in range(7):
        t = i / 7.0
        y = HORIZON + 58 + t * t * 320
        half = 16 + t * 96
        cx = SCENE_W * 0.5
        _poly(rows, [
            (cx - half, y), (cx + half, y),
            (cx + half * 1.05, y + 5 + t * 9), (cx - half * 1.05, y + 5 + t * 9),
        ], (40, 49, 50))

    # 两侧树影
    for i in range(8):
        x = 14 + i * 104 + int(math.sin(i * 1.7) * 20)
        h = 46 + (i * 37) % 50
        base = HORIZON + 84
        w = 18 + (i % 3) * 6
        _poly(rows, [(x, base), (x + w, base - h), (x + w * 2, base)], (10, 21, 22))
        _poly(rows, [(x + w, base - h), (x + w * 2, base), (x + int(w * 1.2), base - int(h * 0.35))],
              (16, 28, 27))

    # 地平线空气透视（只在构建期做一次）
    sky_r, sky_g, sky_b = 60, 52, 56
    for i in range(30):
        y = HORIZON + i
        a = 0.34 * (1.0 - i / 30.0)
        row = rows[y]
        for x in range(0, SCENE_W * 3, 3):
            row[x] = int(row[x] + (sky_r - row[x]) * a)
            row[x + 1] = int(row[x + 1] + (sky_g - row[x + 1]) * a)
            row[x + 2] = int(row[x + 2] + (sky_b - row[x + 2]) * a)

    # 前景压暗
    for y in range(SCENE_H - 46, SCENE_H):
        f = 1.0 - (y - (SCENE_H - 46)) / 120.0
        rows[y] = rows[y].translate(bytes(min(255, int(i * f)) for i in range(256)))
    return rows


BG = _build_background()


def _build_vignette():
    """按行预生成 256 项查找表，逐帧只做 bytes.translate，成本可忽略。"""
    tables = []
    for y in range(SCENE_H):
        dy = abs(y - SCENE_H * 0.45) / (SCENE_H * 0.55)
        f = 1.0 if dy <= 0.55 else max(0.55, 1.0 - (dy - 0.55) * 0.55)
        tables.append(bytes(min(255, int(i * f)) for i in range(256)))
    return tables


VIGNETTE = _build_vignette()


def render_scene(t, step_no):
    """画一帧 768x432 的假游戏画面（第三人称 + HUD），返回 PNG 字节。"""
    rows = [bytearray(r) for r in BG]

    # 角色（轻微呼吸/走路起伏）
    bob = abs(math.sin(t * 5.2)) * 3.0
    cx = SCENE_W * 0.5 + math.sin(t * 0.9) * 46.0
    base_y = 306.0 - bob
    _disc(rows, cx, base_y + 8, 23, (15, 23, 25))
    _disc(rows, cx, base_y + 9, 15, (11, 18, 20))
    _poly(rows, [(cx - 5, base_y - 52), (cx + 18, base_y + 7), (cx - 20, base_y + 7)], (222, 233, 243))
    _poly(rows, [(cx - 4, base_y - 46), (cx + 13, base_y + 2), (cx + 7, base_y + 2), (cx - 2, base_y - 34)],
          (92, 172, 198))
    _fill(rows, cx - 9, base_y - 66, cx + 9, base_y - 46, (238, 244, 250))
    _fill(rows, cx - 15, base_y - 62, cx - 11, base_y - 36, (226, 236, 244))
    _fill(rows, cx + 11, base_y - 62, cx + 15, base_y - 36, (226, 236, 244))
    _disc(rows, cx, base_y - 74, 9, (247, 224, 200))
    _disc(rows, cx, base_y - 76, 10, (233, 194, 121))
    _fill(rows, cx - 11, base_y - 75, cx - 7, base_y - 54, (233, 194, 121))
    _fill(rows, cx + 7, base_y - 75, cx + 11, base_y - 54, (233, 194, 121))

    # HUD：小地图
    _ring(rows, 56, 54, 24, (188, 214, 228))
    _ring(rows, 56, 54, 17, (70, 120, 142))
    _disc(rows, 62, 46, 2, (255, 212, 121))

    # HUD：队伍头像
    party_colors = [(122, 217, 255), (159, 224, 196), (255, 212, 121), (240, 162, 200)]
    for i in range(4):
        x = SCENE_W - 28
        y = 42 + i * 38
        _ring(rows, x, y, 14, (148, 174, 188))
        _disc(rows, x, y, 5, party_colors[i])

    # HUD：底部中央血条（避开左下角的覆盖层标签）
    hx = SCENE_W // 2 - 72
    _fill(rows, hx, SCENE_H - 26, hx + 144, SCENE_H - 18, (5, 9, 13))
    hp = 0.58 + math.sin(t * 0.6) * 0.12
    _fill(rows, hx + 2, SCENE_H - 24, hx + 2 + int(140 * hp), SCENE_H - 20, (214, 245, 206))
    for i in range(1, 6):
        _fill(rows, hx + 2 + i * 28, SCENE_H - 25, hx + 3 + i * 28, SCENE_H - 19, (74, 92, 100))

    # HUD：右下技能点
    for i in range(3):
        _ring(rows, SCENE_W - 132 + i * 40, SCENE_H - 30, 10, (108, 128, 140))

    # 金色粒子
    for i in range(12):
        px = (i * 131 + t * 22) % SCENE_W
        py = SCENE_H - 50 - ((i * 53 + t * 30) % 120)
        c = int(140 + 80 * abs(math.sin(t + i)))
        _fill(rows, px, py, px + 2, py + 2, (min(255, c), min(255, int(c * 0.9)), 140))

    # 暗角（预生成的逐行查找表，translate 在 C 层完成）
    for y in range(SCENE_H):
        rows[y] = rows[y].translate(VIGNETTE[y])

    return _png(rows)


def _png(rows):
    raw = bytearray()
    for r in rows:
        raw.append(0)
        raw += r
    comp = zlib.compress(bytes(raw), 3)

    def chunk(tag, data):
        return struct.pack(">I", len(data)) + tag + data + struct.pack(">I", zlib.crc32(tag + data) & 0xFFFFFFFF)

    header = struct.pack(">IIBBBBB", SCENE_W, SCENE_H, 8, 2, 0, 0, 0)
    return (b"\x89PNG\r\n\x1a\n"
            + chunk(b"IHDR", header)
            + chunk(b"IDAT", comp)
            + chunk(b"IEND", b""))


# ---------------------------------------------------------------- 模拟器


def _median(values):
    if not values:
        return None
    arr = sorted(values)
    mid = len(arr) // 2
    return arr[mid] if len(arr) % 2 else (arr[mid - 1] + arr[mid]) / 2.0


class Simulation:
    def __init__(self, fps=FRAME_FPS):
        self.fps = max(1.0, min(60.0, float(fps)))
        self.started = time.time()
        self.step_no = 320
        self.seq = 0
        self.infer_hist = collections.deque(maxlen=90)
        self.total_hist = collections.deque(maxlen=90)
        self.last_step = None
        self._clients = set()
        self._lock = threading.Lock()
        self.ledger_updated = datetime.now().astimezone().isoformat(timespec="seconds")

    # -- 客户端注册 ----------------------------------------------------
    def register(self, q):
        with self._lock:
            self._clients.add(q)

    def unregister(self, q):
        with self._lock:
            self._clients.discard(q)

    def has_clients(self):
        with self._lock:
            return bool(self._clients)

    def _broadcast(self, payload):
        with self._lock:
            clients = list(self._clients)
        for q in clients:
            try:
                q.put_nowait(payload)
            except queue.Full:
                pass  # 慢客户端丢帧，不阻塞推流

    # -- 帧 ------------------------------------------------------------
    def hello(self):
        return {
            "type": "hello",
            "title": "也许是全网首发 · RTX4080 实时推理 Lumine2 实机演示",
            "game": "原神",
            "resolution": [1920, 1080],
            "model": "Lumine2 f16",
            "fps": self.fps,
        }

    def ledger(self):
        return {
            "type": "ledger",
            "updated": self.ledger_updated,
            "rows": LEDGER_ROWS,
        }

    def _make_step(self):
        self.step_no += 1
        n = self.step_no
        p50 = 736.0 + 16.0 * math.exp(-(n - 320) / 220.0) + math.sin(n / 6.5) * 4.5
        infer = p50 - 8.0 + random.uniform(-6.0, 6.0)
        capture = random.uniform(3.6, 4.9)
        encode = random.uniform(5.4, 7.2)
        queue_ms = 0.0 if random.random() < 0.25 else random.uniform(0.4, 1.5)
        tokens = random.randint(26, 46)
        prefill = None if n % 4 == 0 else random.uniform(380.0, 450.0)
        decode = None if prefill is None else random.uniform(280.0, 340.0)
        # tok/s 按「本步输出 token / 本步推理耗时」估算，和 infer_ms 自洽
        tok_s = tokens / (infer / 1000.0)
        thought = THOUGHTS[n % len(THOUGHTS)]
        action = ACTIONS[n % len(ACTIONS)]
        total = capture + encode + queue_ms + infer

        self.infer_hist.append(infer)
        self.total_hist.append(total)

        step = {
            "type": "step",
            "step": n,
            "t_unix": time.time(),
            "mode": "thinking" if tokens > 36 else "instant",
            "thought": "" if n % 7 == 0 else thought,
            "action": action,
            "mouse": [random.randint(-30, 30), random.randint(-16, 16), 0],
            "capture_ms": round(capture, 2),
            "encode_ms": round(encode, 2),
            "queue_ms": round(queue_ms, 2),
            "infer_ms": round(infer, 1),
            "prefill_ms": None if prefill is None else round(prefill, 1),
            "decode_ms": None if decode is None else round(decode, 1),
            "tokens": tokens,
            "tok_s": None if tok_s is None else round(tok_s, 1),
            "total_ms": round(total, 1),
            "p50_step_ms": round(p50, 1),
            "p50_infer_ms": round(p50 - 9.0, 1),
            "p95_step_ms": round(p50 + 120 + random.uniform(0, 90), 1),
            "steps": n,
            "uptime_s": round(time.time() - self.started + 412.0, 1),
            "fps_obs": round(5.9 + random.uniform(-0.15, 0.15), 2),
            "vram_gb": round(19.2 + random.uniform(0, 0.5), 1),
            "error": None,
        }
        self.last_step = step
        return step

    def stats(self):
        last = self.last_step
        if last is None:
            return {
                "type": "stats", "steps": self.step_no, "tok_s": None,
                "p50_step_ms": None, "p50_infer_ms": None, "fps_obs": None,
                "vram_gb": None, "uptime_s": round(time.time() - self.started, 1),
            }
        return {
            "type": "stats",
            "steps": last["steps"],
            "tok_s": last["tok_s"],
            "p50_step_ms": round(_median(self.infer_hist) + 9.0, 1) if self.infer_hist else None,
            "p50_infer_ms": round(_median(self.infer_hist), 1) if self.infer_hist else None,
            "fps_obs": last["fps_obs"],
            "vram_gb": last["vram_gb"],
            "uptime_s": last["uptime_s"],
        }

    def frame_message(self):
        self.seq += 1
        png = render_scene(time.time() - self.started, self.step_no)
        b64 = base64.b64encode(png).decode("ascii")
        return json.dumps({"type": "frame", "jpeg": b64, "seq": self.seq}, separators=(",", ":"))

    # -- HTTP 快照 -----------------------------------------------------
    def state_snapshot(self):
        if self.last_step is None:
            self._make_step()
        snap = dict(self.last_step)
        snap["running"] = True
        return snap

    # -- 主循环 --------------------------------------------------------
    def run(self):
        interval = 1.0 / self.fps
        next_frame = time.monotonic()
        next_step = next_frame + 0.4
        next_stats = next_frame + 1.0
        while True:
            now = time.monotonic()
            if now >= next_frame:
                next_frame += interval
                if next_frame < now:
                    next_frame = now + interval
                if self.has_clients():
                    self._broadcast(self.frame_message())
                else:
                    self.seq += 1
            if now >= next_step:
                next_step += STEP_PERIOD
                if next_step < now:
                    next_step = now + STEP_PERIOD
                self._broadcast(json.dumps(self._make_step(), ensure_ascii=False, separators=(",", ":")))
            if now >= next_stats:
                next_stats += STATS_PERIOD
                if next_stats < now:
                    next_stats = now + STATS_PERIOD
                self._broadcast(json.dumps(self.stats(), ensure_ascii=False, separators=(",", ":")))
            time.sleep(0.004)


# ------------------------------------------------------------ WS / HTTP


class OverlayHandler(BaseHTTPRequestHandler):
    server_version = "Lumine2Mock/1.0"
    protocol_version = "HTTP/1.1"

    # -- 基础 ----------------------------------------------------------
    def log_message(self, fmt, *args):  # 静默，避免每帧刷屏
        pass

    @property
    def sim(self):
        return self.server.sim

    def do_GET(self):
        path = self.path.split("?", 1)[0]

        if path == "/ws":
            return self._serve_ws()
        if path == "/api/state":
            return self._send_json(self.sim.state_snapshot())
        if path == "/api/ledger":
            return self._send_json(self.sim.ledger())
        if path == "/mock":
            self.send_response(302)
            self.send_header("Location", "/?mock=1")
            self.send_header("Content-Length", "0")
            self.end_headers()
            return
        if path == "/favicon.ico":
            self.send_response(204)
            self.send_header("Content-Length", "0")
            self.end_headers()
            return

        files = {"/": "index.html", "/index.html": "index.html",
                 "/style.css": "style.css", "/app.js": "app.js"}
        name = files.get(path)
        if name:
            return self._send_file(name)
        self.send_error(404, "not found")

    def _send_json(self, payload):
        body = json.dumps(payload, ensure_ascii=False).encode("utf-8")
        self.send_response(200)
        self.send_header("Content-Type", "application/json; charset=utf-8")
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    def _send_file(self, name):
        ctypes = {"index.html": "text/html; charset=utf-8",
                  "style.css": "text/css; charset=utf-8",
                  "app.js": "application/javascript; charset=utf-8"}
        try:
            body = (WEB_ROOT / name).read_bytes()
        except OSError:
            self.send_error(404, "missing " + name)
            return
        self.send_response(200)
        self.send_header("Content-Type", ctypes[name])
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", "no-store")
        self.end_headers()
        self.wfile.write(body)

    # -- WebSocket -----------------------------------------------------
    def _serve_ws(self):
        key = self.headers.get("Sec-WebSocket-Key")
        upgrade = (self.headers.get("Upgrade") or "").lower()
        if not key or upgrade != "websocket":
            self.send_error(400, "expected websocket upgrade")
            return

        accept = base64.b64encode(
            hashlib.sha1((key + WS_GUID).encode("ascii")).digest()
        ).decode("ascii")

        handshake = (
            "HTTP/1.1 101 Switching Protocols\r\n"
            "Upgrade: websocket\r\n"
            "Connection: Upgrade\r\n"
            "Sec-WebSocket-Accept: " + accept + "\r\n\r\n"
        )
        self.wfile.write(handshake.encode("ascii"))
        self.wfile.flush()
        self.close_connection = True

        conn = self.connection
        conn.settimeout(None)
        client_q = queue.Queue(maxsize=240)
        self.sim.register(client_q)

        try:
            self._ws_send(json.dumps(self.sim.hello(), ensure_ascii=False))
            self._ws_send(json.dumps(self.sim.ledger(), ensure_ascii=False))
            while True:
                try:
                    payload = client_q.get(timeout=0.25)
                except queue.Empty:
                    if not self._client_alive():
                        break
                    continue
                self._ws_send(payload)
        except (OSError, ValueError):
            pass
        finally:
            self.sim.unregister(client_q)

    def _ws_send(self, text):
        payload = text.encode("utf-8")
        n = len(payload)
        header = bytearray([0x81])  # FIN + text
        if n < 126:
            header.append(n)
        elif n < 65536:
            header.append(126)
            header += struct.pack(">H", n)
        else:
            header.append(127)
            header += struct.pack(">Q", n)
        self.connection.sendall(bytes(header) + payload)

    def _client_alive(self):
        try:
            readable, _, _ = select.select([self.connection], [], [], 0)
        except (OSError, ValueError):
            return False
        if not readable:
            return True
        try:
            chunk = self.connection.recv(4096)
        except OSError:
            return False
        if not chunk:
            return False
        # 收到 close 帧就收尾；ping / 文本帧（如 {"type":"ping"}）忽略
        return (chunk[0] & 0x0F) != 0x8


# ------------------------------------------------------------------ main


def main(argv=None):
    parser = argparse.ArgumentParser(description="Lumine2 Live mock server (stdlib only)")
    parser.add_argument("--port", type=int, default=8765, help="监听端口，默认 8765；联调常用 8799")
    parser.add_argument("--host", default="127.0.0.1", help="监听地址，默认 127.0.0.1")
    parser.add_argument("--fps", type=float, default=FRAME_FPS, help="假画面帧率，默认 6")
    args = parser.parse_args(argv)

    if not (WEB_ROOT / "index.html").is_file():
        print(f"[mock] 警告：找不到 {WEB_ROOT / 'index.html'}", file=sys.stderr)

    sim = Simulation(fps=args.fps)
    httpd = ThreadingHTTPServer((args.host, args.port), OverlayHandler)
    httpd.daemon_threads = True
    httpd.sim = sim

    worker = threading.Thread(target=sim.run, name="sim", daemon=True)
    worker.start()

    url = f"http://{args.host}:{args.port}/"
    print(f"[mock] serving web/ at {url}  (ws://{args.host}:{args.port}/ws)")
    print(f"[mock] state: {url}api/state   ledger: {url}api/ledger   mock: {url}mock")
    print("[mock] Ctrl+C 退出")

    try:
        httpd.serve_forever(poll_interval=0.2)
    except KeyboardInterrupt:
        print("\n[mock] bye")
    finally:
        httpd.shutdown()
        httpd.server_close()


if __name__ == "__main__":
    main()
