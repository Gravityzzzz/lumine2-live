#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""SASH 验证宽度 T=4 -> T=8 可复现 A/B 回放基准（纯 CPU 客户端，不碰 GPU）。

对同一批「连续实录帧」依次打两个被测服务（A=基线 T=4，B=T=8），记录：
  * 服务端 p50/p95：客户端墙钟 / 服务端自报 total / GPU wall 三个口径分开算，不混用；
  * 每轮接受 token 数、验证次数：来自服务端 JSONL 日志，按 request_id 精确对齐；
  * 动作有效率：官方 action_protocol 解析 + 空动作判定；
  * 与基线动作一致性：按键多重集 / 鼠标总量 / 回复逐位相同率。

诚实口径（重要）
----------------
官方 SASH 的 HTTP 响应体只有 usage / _latency_ms / _gpu_wall_ms
（vendor/lumine2-ada-pr6/server/sash/server.py:2246-2263）；accept_rate、n_steps、
decode_steps、emitted_tokens、mtp_phase_metrics 这些只写进 --log-file 的 JSONL
（同文件 :2123-2175）。所以本脚本给每个请求带一个确定性的 X-Evaluation-Request-Id
（服务端 :1979 接收、:2277 回显、:2125 写进日志），跑完按 request_id 把日志字段贴回
每一行。日志没给 / 字段不存在 / 对齐不上 => 一律留空 None，并在 missing_fields 里计数。
绝不推算、绝不填 0、绝不用客户端数据冒充服务端数据。

隔离纪律
--------
  * 只允许 loopback 主机；端口 8000 / 8099（线上服务）默认硬拒绝，
    必须显式 --allow-production "<理由>" 才放行；
  * 跑之前 / 之后各读一次 /health：身份指纹 + busy 检查 + total_turns 差值，
    差值 != 请求数说明有别人在打同一个服务，结果判废；
  * 只发 /v1/chat/completions（+ 可选 /reset）；不注入键鼠、不重启服务、不加载模型。

子命令：audit（帧包体检，不联网）/ run（跑一个或多个 arm）/ compare（两份结果并表）。
CPU 自测见 tmp/t8_replay_test.py（假服务端 + 合成帧，不碰 GPU、不碰线上端口）。
"""
from __future__ import annotations

import argparse
import base64
import hashlib
import io
import json
import re
import statistics
import sys
import time
from pathlib import Path
from urllib.parse import urlsplit
from urllib.request import build_opener, ProxyHandler, Request

ROOT = Path(__file__).resolve().parents[1]
FORBIDDEN_PORTS = (8000, 8099)                 # 线上服务，禁止打扰
LOOPBACK_HOSTS = {"127.0.0.1", "localhost", "::1", "[::1]"}
CLIENT_ROOTS = [ROOT / "vendor" / "lumine2-ada-pr6" / "client",
                ROOT / "vendor" / "lumine2-upstream" / "client",
                ROOT / "vendor" / "lumine2-client" / "client"]
DEFAULT_PROMPT = (ROOT / "vendor" / "lumine2-ada-pr6" / "server"
                  / "sash" / "assets" / "default_prompt.txt")
DEFAULT_INSTRUCTION = "推进游戏主线剧情，逐步探索和解锁地图"
SMOKE_FRAMES = ("genshin_wgc3.png", "game_t1.png", "game_t2.png", "play_now.png")

# 只能从服务端 JSONL 日志里拿到的字段（缺失 -> None）
SPEC_FIELDS = ("accept_rate", "slot_accept_rates", "n_steps", "decode_steps",
               "emitted_tokens", "prefill_ms", "decode_ms", "close_ms", "total_ms",
               "gpu_wall_ms", "turn", "cold_start", "forced_thinking",
               "started_thinking", "n_generated", "n_prefill_tok", "mtp_phase_metrics",
               "phase_decode_timing", "decode_guard", "mtp_seq", "kv_after", "n_evicted")
FINGERPRINT_KEYS = ("engine", "arch_name", "reasoning", "kv_backend", "busy",
                    "unified_decode_graph", "fused_fp8_decode", "vit_fp8_opt",
                    "mtp_reasoning_hops", "draft_vocab_count", "full_vocab_count",
                    "action_only_protocol_version", "action_temperature",
                    "reasoning_temperature", "action_top_p", "max_output_tokens",
                    "post_warmup_jit_compiles", "post_warmup_new_specializations",
                    "strict_no_post_warmup_jit", "total_turns", "kv_seq", "req_pos",
                    "decode_nsplit")

REQUIRED_RECORDING = {
    "why": "KV 前缀缓存会主导测量结果（HANDOVER 11.6：同图重复 608ms vs 4 张不同图 529ms "
           "vs 强制思考 1295ms，差 2 倍以上）。用重复截图测 T=4/T=8，测到的是缓存命中差异，"
           "不是验证宽度差异。",
    "format": [
        "来源：真实原神窗口连续采集（live/capture.py 的 WGC/mss 通路，或 OBS/ffmpeg 桌面录制）",
        "容器：mp4 / mkv / flv 均可，或已抽好的 PNG/JPEG 帧目录（文件名含递增序号）",
        "采集帧率：>= 15 fps 的连续视频（推荐 30 fps），或按 obs_fps=5 直接落盘的帧序列",
        "时长：>= 60 秒 => >= 300 帧观察帧；A/B 各跑同一批，中途不换段",
        "分辨率：>= 1280x720，16:9；overlay 窗口不要入镜（不要遮挡游戏画面）",
        "内容覆盖：移动（W/A/D）>= 30%、转向（鼠标/右键拖动）>= 20%、"
        "交互（F/对话/拾取）>= 20%，其余待机或战斗；长时间静止测不出接受率差异",
        "同一 episode：中途不切场景、不重启游戏、不开菜单再关（动作分布突变会污染一致性）",
        "录制时不要开推理接管（纯实录），否则帧与动作互相污染，A/B 不再是同一输入",
        "配套：记下录像起始时间与游戏内任务，便于复现与解释分歧帧",
    ],
    "current_material": "tmp/genshin_wgc3.png / game_t1.png / game_t2.png / play_now.png 是 4 张"
        "不同时刻截图（相邻平均像素差 23.7~32.1，连续帧通常 < 2），只够冒烟；"
        "scripts/record_test.flv（10.02s / 1920x1080 / h264 30fps）抽帧确认是覆盖层 + Windows "
        "桌面而非游戏画面，不能当基准素材。",
}


def sha16(data: bytes) -> str:
    return hashlib.sha256(data).hexdigest()[:16]


def natural_key(text: str) -> list:
    out = []
    for chunk in re.split(r"(\d+)", text):
        if chunk:
            out.append(int(chunk) if chunk.isdigit() else chunk.lower())
    return out


def percentile(values, pct: float):
    """线性插值分位，与 live/metrics.py 同口径。空样本 -> None（不造假）。"""
    clean = sorted(float(v) for v in values if v is not None)
    if not clean:
        return None
    if len(clean) == 1:
        return clean[0]
    pos = (len(clean) - 1) * pct / 100.0
    low = int(pos)
    high = min(low + 1, len(clean) - 1)
    frac = pos - low
    return clean[low] * (1 - frac) + clean[high] * frac


def stats(values) -> dict:
    clean = [float(v) for v in values if v is not None]
    if not clean:
        return {"n": 0, "p50": None, "p95": None, "mean": None, "min": None, "max": None}
    p50 = percentile(clean, 50)
    p95 = percentile(clean, 95)
    return {"n": len(clean),
            "p50": None if p50 is None else round(p50, 1),
            "p95": None if p95 is None else round(p95, 1),
            "mean": round(statistics.fmean(clean), 1),
            "min": round(min(clean), 1), "max": round(max(clean), 1)}


def mean_or_none(values):
    clean = [float(v) for v in values if v is not None]
    return round(statistics.fmean(clean), 4) if clean else None


def make_opener():
    return build_opener(ProxyHandler({}))


def http_json(opener, url: str, body=None, timeout: float = 30.0, headers=None):
    """返回 (json, 小写响应头, 客户端墙钟 ms)。body=None 走 GET。"""
    data = None if body is None else json.dumps(body).encode()
    hdr = {"Accept": "application/json"}
    if data is not None:
        hdr["Content-Type"] = "application/json"
    hdr.update(headers or {})
    req = Request(url, data=data, headers=hdr)
    started = time.perf_counter()
    with opener.open(req, timeout=timeout) as resp:
        payload = json.load(resp)
        resp_headers = {k.lower(): v for k, v in resp.headers.items()}
        ms = (time.perf_counter() - started) * 1000.0
    return payload, resp_headers, ms


def load_action_parser():
    """官方协议解析器；拿不到就把动作维度留空（不写本地近似实现）。"""
    for base in CLIENT_ROOTS:
        mod = base / "lumine2_client" / "model" / "action_protocol.py"
        if not mod.is_file():
            continue
        if str(base) not in sys.path:
            sys.path.insert(0, str(base))
        try:
            from lumine2_client.model.action_protocol import parse_output  # type: ignore
            return parse_output, str(mod)
        except Exception:
            try:
                import importlib.util
                spec = importlib.util.spec_from_file_location("_ap_probe", mod)
                module = importlib.util.module_from_spec(spec)
                spec.loader.exec_module(module)  # type: ignore
                return module.parse_output, str(mod)
            except Exception as exc:
                return None, f"action_protocol 导入失败：{type(exc).__name__}: {exc}"
    return None, "未找到 vendor/*/client/lumine2_client/model/action_protocol.py"


def encode_frame(path: Path, width: int, quality: int):
    """返回 (jpeg_bytes | None, note)。note 记录降级原因，不静默。"""
    try:
        from PIL import Image
    except Exception:
        if path.suffix.lower() in (".jpg", ".jpeg"):
            return path.read_bytes(), "PIL 不可用：原样透传 JPEG，未缩放"
        return None, "PIL 不可用且帧不是 JPEG，无法按基准口径缩放"
    try:
        with Image.open(path) as raw, io.BytesIO() as buf:
            rgb = raw.convert("RGB")
            w, h = rgb.size
            if width and w != width:
                rgb = rgb.resize((width, max(1, round(h * width / w))),
                                 Image.Resampling.BILINEAR)
            rgb.save(buf, "JPEG", quality=quality)
            return buf.getvalue(), ""
    except Exception as exc:
        return None, f"编码失败 {type(exc).__name__}: {exc}"


def read_manifest(frames_dir: Path):
    for name in ("manifest.jsonl", "frames.jsonl", "manifest.json"):
        p = frames_dir / name
        if not p.is_file():
            continue
        rows = []
        with p.open(encoding="utf-8", errors="replace") as fh:
            text = fh.read()
        if name.endswith(".json"):
            try:
                doc = json.loads(text)
            except json.JSONDecodeError:
                return None
            rows = doc.get("frames") if isinstance(doc, dict) else doc
        else:
            for line in text.splitlines():
                line = line.strip()
                if not line:
                    continue
                try:
                    rows.append(json.loads(line))
                except json.JSONDecodeError:
                    continue
        good = [r for r in (rows or []) if isinstance(r, dict) and r.get("file")]
        return good or None
    return None


def load_frames(spec: str, *, width: int, quality: int, limit: int = 0):
    """spec = 帧目录（可带 manifest.jsonl）| 逗号分隔文件列表。"""
    path = Path(spec)
    entries = []
    if path.is_dir():
        manifest = read_manifest(path)
        if manifest:
            for rec in manifest:
                f = path / rec["file"]
                if f.is_file():
                    ts = rec.get("ts", rec.get("capture_ts"))
                    entries.append((f, float(ts) if ts is not None else f.stat().st_mtime))
        else:
            files = [p for p in path.rglob("*")
                     if p.is_file() and p.suffix.lower() in (".png", ".jpg", ".jpeg")]
            files.sort(key=lambda p: natural_key(p.name))
            entries = [(f, f.stat().st_mtime) for f in files]
    else:
        for part in str(spec).split(","):
            part = part.strip()
            if not part:
                continue
            f = Path(part)
            if not f.is_file():
                raise SystemExit(f"帧文件不存在：{f}")
            entries.append((f, f.stat().st_mtime))
    if limit:
        entries = entries[:limit]
    frames, notes = [], []
    for f, ts in entries:
        blob, note = encode_frame(f, width, quality)
        if blob is None:
            notes.append(f"{f.name}: {note}")
            continue
        if note:
            notes.append(f"{f.name}: {note}")
        frames.append({"index": len(frames), "path": str(f), "name": f.name, "ts": ts,
                       "jpeg": blob, "jpeg_bytes": len(blob), "sha16": sha16(blob)})
    for n in notes[:8]:
        print(f"[frame-note] {n}", file=sys.stderr)
    if not frames:
        raise SystemExit("帧包为空（检查 --frames 路径与 PIL）")
    return frames


def adjacent_diffs(paths, size=(64, 36)):
    """相邻帧平均绝对灰度差：连续实录远小于跨场景截图。"""
    try:
        from PIL import Image, ImageChops, ImageStat
    except Exception:
        return None, "PIL 不可用：未做像素连续性检查"
    diffs = []
    prev = None
    for p in paths:
        try:
            with Image.open(p) as im:
                cur = im.convert("L").resize(size)
        except Exception as exc:
            return None, f"解码失败 {p}: {type(exc).__name__}"
        if prev is not None:
            diffs.append(round(ImageStat.Stat(ImageChops.difference(prev, cur)).mean[0], 3))
        prev = cur
    return diffs, ""


def audit_frames(frames, *, min_frames: int = 300, max_gap_s: float = 1.0,
                 still_diff: float = 0.3, cut_diff: float = 18.0) -> dict:
    reasons = []
    ts = [f["ts"] for f in frames if f.get("ts") is not None]
    gaps = [round(b - a, 3) for a, b in zip(ts, ts[1:])] if len(ts) == len(frames) else []
    if len(frames) < min_frames:
        reasons.append(f"帧数 {len(frames)} < 基准要求 {min_frames}")
    if not gaps:
        reasons.append("缺采集时间戳（manifest.ts 或 mtime 不齐），时间连续性未证实")
    else:
        over = [g for g in gaps if g > max_gap_s]
        if over:
            reasons.append(f"{len(over)} 处相邻间隔 > {max_gap_s}s（最大 {max(gaps):.1f}s），不是连续采集")
        if min(gaps) <= 0:
            reasons.append("时间戳非严格递增")
    diffs, note = adjacent_diffs([f["path"] for f in frames])
    if diffs is None:
        reasons.append(note or "像素连续性未测")
        summary = {"n": 0, "median": None, "p90": None, "max": None, "first12": []}
    elif not diffs:
        summary = {"n": 0, "median": None, "p90": None, "max": None, "first12": []}
    else:
        med = percentile(diffs, 50)
        p90 = percentile(diffs, 90)
        if med is not None and med > cut_diff:
            reasons.append(f"相邻帧平均像素差中位数 {med:.2f} > {cut_diff}：跨场景截图，不是连续帧")
        if med is not None and med < still_diff:
            reasons.append(f"相邻帧平均像素差中位数 {med:.2f} < {still_diff}：画面几乎静止，"
                           "覆盖不到移动/转向/交互")
        summary = {"n": len(diffs), "median": None if med is None else round(med, 3),
                   "p90": None if p90 is None else round(p90, 3),
                   "max": round(max(diffs), 2), "first12": diffs[:12]}
    return {"verdict": "continuous" if not reasons else "smoke_only",
            "count": len(frames), "reasons": reasons,
            "mtime_gaps_s": gaps[:24] if gaps else None,
            "adjacent_pixel_diff": summary,
            "thresholds": {"min_frames": min_frames, "max_gap_s": max_gap_s,
                           "still_diff": still_diff, "cut_diff": cut_diff},
            "frame_sha16_head": [f["sha16"] for f in frames[:8]]}



# --------------------------------------------------------------------------- #
# 地址 / 身份隔离
# --------------------------------------------------------------------------- #
def parse_kv_list(items):
    out = {}
    for item in items or []:
        if "=" not in item:
            raise SystemExit("需要 key=value 形式，收到 " + repr(item))
        k, v = item.split("=", 1)
        out[k.strip()] = v.strip()
    return out


def check_target(url, *, allow_production=None, expect_port=None, require=None,
                 timeout=10.0, opener=None):
    """显式地址检查 + /health 身份指纹。不通过就抛 IsolationError，绝不发推理请求。"""
    parts = urlsplit(url)
    if parts.scheme != "http":
        raise IsolationError("只允许 http:// 本地明文地址，收到 " + repr(parts.scheme))
    host = (parts.hostname or "").lower()
    if host not in LOOPBACK_HOSTS:
        raise IsolationError("被测服务必须是 loopback " + repr(sorted(LOOPBACK_HOSTS))
                             + "，收到 " + repr(host))
    port = parts.port or 80
    if port in FORBIDDEN_PORTS:
        if not (allow_production or "").strip():
            raise IsolationError(
                "端口 " + str(port) + " 属于线上服务（8000=SASH / 8099=llama-server）。"
                "本基准禁止向线上服务发请求或 reset；请另起一个实例，"
                "或在明确知情后用 --allow-production 给出理由")
        if len(allow_production.strip()) < 4:
            raise IsolationError("--allow-production 必须给出 >=4 字的理由，不接受空串")
    if expect_port is not None and port != expect_port:
        raise IsolationError("端口与 --expect-port=" + str(expect_port) + " 不符（实际 "
                             + str(port) + "）")
    if parts.path not in ("", "/"):
        raise IsolationError("--url 不应带路径，收到 " + repr(parts.path))
    opener = opener or make_opener()
    health, _, _ = http_json(opener, url.rstrip("/") + "/health", None, timeout)
    if not isinstance(health, dict):
        raise IsolationError("/health 返回不是对象：判定为不是被测 SASH")
    if health.get("engine") != "sash":
        raise IsolationError("engine=" + repr(health.get("engine")) + "，不是官方 SASH，拒绝继续")
    if type(health.get("reasoning")) is not bool:
        raise IsolationError("缺少官方 reasoning 布尔位：这不是 SASH 服务端，拒绝 reset/发请求"
                             "（与 tools/replay_reference_frames.py 同一防线）")
    for key, want in (require or {}).items():
        got = health.get(key, "<缺失>")
        if str(got) != want:
            raise IsolationError("/health " + key + "=" + repr(got) + "，期望 " + repr(want)
                                 + "：被测服务不是你要的那一个")
    fingerprint = {k: health.get(k) for k in FINGERPRINT_KEYS}   # 缺失 -> None，不造假
    return {"url": url, "host": host, "port": port,
            "production_override": (allow_production or None),
            "require": dict(require or {}), "fingerprint": fingerprint}


# --------------------------------------------------------------------------- #
# 服务端 JSONL 日志 join（accept_rate / n_steps 的唯一真实来源）
# --------------------------------------------------------------------------- #
def read_request_events(log_path, start_offset=0):
    """返回 ({request_id: event}, 说明)。文件缺失/读不动 -> 空表 + 说明（不造假）。"""
    if not log_path:
        return {}, "未提供 --server-log：accept_rate/n_steps/emitted_tokens 一律留空"
    path = Path(log_path)
    if not path.is_file():
        return {}, "服务端日志不存在：" + str(path) + "（相关字段留空）"
    out = {}
    try:
        with path.open("r", encoding="utf-8", errors="replace") as fh:
            fh.seek(start_offset)
            for line in fh:
                line = line.strip()
                if not line or not line.startswith("{"):
                    continue
                try:
                    row = json.loads(line)
                except json.JSONDecodeError:
                    continue
                if not isinstance(row, dict) or row.get("event") != "request":
                    continue
                rid = row.get("request_id")
                if isinstance(rid, str) and rid:
                    out[rid] = row
    except OSError as exc:
        return {}, "读取服务端日志失败 " + type(exc).__name__ + ": " + str(exc)
    return out, "索引到 " + str(len(out)) + " 条 request 事件（" + str(path) + "）"


def join_server_row(events, request_id):
    """把服务端指标贴到客户端行上；字段不存在一律 None。"""
    ev = events.get(request_id)
    joined = {("srv_" + k): (ev.get(k) if isinstance(ev, dict) and k in ev else None)
              for k in SPEC_FIELDS}
    joined["srv_log_matched"] = bool(ev)
    pm = joined.get("srv_mtp_phase_metrics")
    joined["srv_phase_steps"] = None
    joined["srv_draft_proposed"] = None
    joined["srv_draft_accepted"] = None
    joined["srv_steps_by_draft_count"] = None
    joined["srv_metrics_schema"] = None
    if isinstance(pm, dict):
        joined["srv_phase_steps"] = pm.get("steps")
        joined["srv_steps_by_draft_count"] = pm.get("steps_by_draft_count")
        joined["srv_metrics_schema"] = pm.get("schema")
        buckets = pm.get("phase_counts")
        if isinstance(buckets, dict):
            proposed = accepted = 0
            seen = False
            for bucket in buckets.values():
                if isinstance(bucket, dict) and "proposed" in bucket:
                    seen = True
                    proposed += int(bucket.get("proposed") or 0)
                    accepted += int(bucket.get("accepted") or 0)
            if seen:
                joined["srv_draft_proposed"] = proposed
                joined["srv_draft_accepted"] = accepted
    return joined


def derive_round(row):
    """每轮接受 token 数 / 验证次数：只用真实存在的字段推，缺则 None。"""
    steps = row.get("srv_decode_steps")
    if steps is None:
        steps = row.get("srv_n_steps")
    if steps is None:
        steps = row.get("srv_phase_steps")
    emitted = row.get("srv_emitted_tokens")
    row["verify_steps"] = steps
    row["accepted_tokens_per_step"] = (round(emitted / steps, 4)
                                       if isinstance(emitted, (int, float))
                                       and isinstance(steps, (int, float)) and steps else None)
    prop = row.get("srv_draft_proposed")
    acc = row.get("srv_draft_accepted")
    row["draft_accept_ratio"] = (round(acc / prop, 4)
                                 if isinstance(prop, (int, float)) and prop
                                 and isinstance(acc, (int, float)) else None)
    return row



class IsolationError(RuntimeError):
    """隔离检查不通过：绝不发推理请求，直接失败退出。"""

def score_action(text, parse_output):
    """官方协议解析 -> kind / action_valid / action_empty / keys / mouse 总量。"""
    row = {"kind": "invalid", "action_valid": False, "action_empty": None,
           "keys": None, "mouse_total": None, "action_error": None}
    if parse_output is None:
        row["action_error"] = "action_protocol 不可用，动作维度未测（不造假）"
        return row
    body = text or ""
    if body.startswith("<think>") and "</think>" in body:
        scaffold, remainder = body.split("</think>", 1)
        if not scaffold[len("<think>"):].strip():
            body = remainder.lstrip()
    body = body.replace("<|im_end|>", "")
    if body.startswith("<|thought_start|"):
        body = body[len("<|thought_start|"):]
    try:
        thought, actions = parse_output(body)
    except Exception as exc:
        row["action_error"] = type(exc).__name__ + ": " + str(exc)[:180]
        return row
    keys = [k for _, ks in actions for k in ks]
    try:
        mouse = [sum(m[i] for m, _ in actions) for i in range(3)]
    except Exception as exc:
        row["action_error"] = "mouse 解析失败 " + type(exc).__name__
        return row
    row["kind"] = "thought" if thought else "action"
    row["action_valid"] = True
    row["action_empty"] = not (any(keys) or any(mouse))
    row["keys"] = sorted(keys)
    row["mouse_total"] = mouse
    return row

def build_system_prompt(mode, instruction, prompt_file=None):
    path = Path(prompt_file) if prompt_file else DEFAULT_PROMPT
    if not path.is_file():
        raise SystemExit('找不到官方 prompt：' + str(path) + '（不要凭记忆重写提示词）')
    text = path.read_text(encoding='utf-8')
    thinking = 'Instant' if mode == 'instant' else 'Adaptive Thinking'
    return (text.replace('<thinking_mode>', thinking)
                .replace('<instruction>', instruction))


def build_payload(*, model, prompt, jpeg, observation_index, max_tokens, mode, backend):
    url = 'data:image/jpeg;base64,' + base64.b64encode(jpeg).decode()
    messages = [{'role': 'system', 'content': prompt},
                {'role': 'user', 'content': [{'type': 'image_url',
                                              'image_url': {'url': url}}],
                 'observation_index': observation_index}]
    if backend == 'sash':
        return {'model': model, 'max_tokens': max_tokens, 'stream': False,
                'action_only': mode == 'instant', 'messages': messages}
    return {'model': model, 'max_tokens': max_tokens, 'stream': False,
            'temperature': 0.0, 'stop': ['<|im_end|>'],
            'chat_template_kwargs': {'enable_thinking': mode == 'forced'},
            'messages': messages}


def prepare_frames(paths, width, quality):
    frames = []
    for p in paths:
        blob, note = encode_frame(Path(p), width, quality)
        if blob is None:
            raise SystemExit('帧编码失败：' + str(p) + ' ' + note)
        if note:
            print('[frame-note] ' + str(p) + ': ' + note, file=sys.stderr)
        frames.append({'name': Path(p).name, 'path': str(p), 'jpeg': blob,
                       'jpeg_bytes': len(blob), 'sha16': sha16(blob)})
    if not frames:
        raise SystemExit('帧包为空')
    return frames


# --------------------------------------------------------------------------- #
# 单个 arm 的跑批
# --------------------------------------------------------------------------- #
def arm_requires(label, require_items):
    """--require 支持 'arm_label:key=value'（只约束该臂）与 'key=value'（两臂都约束）。
    修复：此前 label: 前缀被原样当 health key，双臂模式下会误拒另一个臂。"""
    out = []
    for item in require_items or []:
        if "=" not in item:
            raise SystemExit("需要 key=value 形式，收到 " + repr(item))
        k = item.split("=", 1)[0].strip()
        if ":" in k:
            lbl, _ = k.split(":", 1)
            if lbl != label:
                continue
            out.append(k.split(":", 1)[1] + "=" + item.split("=", 1)[1])
        else:
            out.append(item)
    return out


def run_arm(args, arm, frames, parse_output, prompt):
    opener = make_opener()
    target = check_target(arm['url'], allow_production=args.allow_production,
                          expect_port=args.expect_port,
                          require=parse_kv_list(arm_requires(arm['label'], args.require)),
                          timeout=args.timeout, opener=opener)
    base = arm['url'].rstrip('/')
    if args.wait_idle:
        deadline = time.perf_counter() + args.wait_idle
        while time.perf_counter() < deadline:
            health, _, _ = http_json(opener, base + '/health', None, args.timeout)
            if not health.get('busy'):
                break
            time.sleep(0.5)
        else:
            raise IsolationError('被测服务持续 busy：避免与别的客户端串扰，退出')
    log_path = Path(arm['server_log']) if arm.get('server_log') else None
    log_offset = log_path.stat().st_size if (log_path and log_path.is_file()) else 0
    rows = []
    errors = []
    for rep in range(args.reps):
        if args.reset and rep == 0:
            try:
                http_json(opener, base + '/reset', {}, args.timeout)
            except Exception as exc:
                raise SystemExit('[' + arm['label'] + '] reset 失败，中止以保证可复现：' + str(exc))
        if args.reset and rep > 0 and not args.continuous_session:
            http_json(opener, base + '/reset', {}, args.timeout)
        for step, fr in enumerate(frames):
            obs = rep * len(frames) + step
            if obs < args.warmup:
                continue          # 形状/JIT 预热步：不进统计
            rid = 't8bench-' + arm['label'] + '-' + fr['sha16'][:8] + '-' + str(obs)
            payload = build_payload(model=args.model, prompt=prompt, jpeg=fr['jpeg'],
                                    observation_index=obs, max_tokens=args.max_tokens,
                                    mode=args.mode, backend=args.backend)
            row = {'arm': arm['label'], 'rep': rep, 'step': obs, 'frame': fr['name'],
                   'frame_sha16': fr['sha16'], 'jpeg_bytes': fr['jpeg_bytes'],
                   'request_id': rid, 'input_width': args.width,
                   'jpeg_quality': args.quality, 'mode': args.mode,
                   'max_tokens': args.max_tokens, 'warmup': False}
            t_send = time.perf_counter()
            try:
                result, hdrs, client_ms = http_json(opener, base + '/v1/chat/completions',
                                                    payload, args.timeout,
                                                    headers={'X-Evaluation-Request-Id': rid})
            except Exception as exc:
                row.update(error=type(exc).__name__ + ': ' + str(exc)[:240], client_ms=None)
                rows.append(row)
                errors.append('obs=' + str(obs) + ' 请求失败：' + str(exc)[:160])
                continue
            choice = (result.get('choices') or [{}])[0]
            text = (choice.get('message') or {}).get('content') or ''
            usage = result.get('usage') or {}
            row.update(client_ms=round(client_ms, 2),
                       server_total_ms=result.get('_latency_ms'),
                       gpu_wall_ms=result.get('_gpu_wall_ms'),
                       prompt_tokens=usage.get('prompt_tokens'),
                       output_tokens=usage.get('completion_tokens'),
                       finish_reason=choice.get('finish_reason'),
                       reply_sha16=sha16(text.encode('utf-8', 'replace')),
                       reply_head=text[:160],
                       echoed_request_id=hdrs.get('x-evaluation-request-id'),
                       error=None)
            row.update(score_action(text, parse_output))
            rows.append(row)
            if args.verbose:
                print(json.dumps({k: row.get(k) for k in ('step', 'frame', 'client_ms',
                                     'gpu_wall_ms', 'kind', 'keys')}, ensure_ascii=False), flush=True)
            if args.pace_ms:
                time.sleep(max(0.0, args.pace_ms / 1000.0 - (time.perf_counter() - t_send)))
    events, log_note = read_request_events(log_path, log_offset)
    for row in rows:
        row.update(join_server_row(events, row['request_id']))
        derive_round(row)
    health_after, _, _ = http_json(opener, base + '/health', None, args.timeout)
    after = {k: health_after.get(k) for k in FINGERPRINT_KEYS}
    jit_delta = None
    b_jit = target['fingerprint'].get('post_warmup_jit_compiles')
    a_jit = after.get('post_warmup_jit_compiles')
    if isinstance(b_jit, int) and isinstance(a_jit, int):
        jit_delta = a_jit - b_jit
    turn_delta = None
    b_turn = target['fingerprint'].get('total_turns')
    a_turn = after.get('total_turns')
    if isinstance(b_turn, int) and isinstance(a_turn, int):
        turn_delta = a_turn - b_turn
    return {'label': arm['label'], 'target': target, 'frames_total': len(frames),
            'warmup_skipped': args.warmup, 'reps': args.reps, 'rows': rows,
            'errors': errors, 'server_log': str(log_path) if log_path else None,
            'server_log_note': log_note,
            'server_log_events_matched': sum(1 for r in rows if r.get('srv_log_matched')),
            'health_before': target['fingerprint'], 'health_after': after,
            'post_warmup_jit_delta': jit_delta, 'total_turns_delta': turn_delta,
            'turn_mtp_counts_after': health_after.get('turn_mtp_counts'),
            'declared_env': arm.get('env')}


# --------------------------------------------------------------------------- #
# 汇总
# --------------------------------------------------------------------------- #
MISSING_TRACKED = ('server_total_ms', 'gpu_wall_ms', 'srv_accept_rate', 'verify_steps',
                   'accepted_tokens_per_step', 'draft_accept_ratio', 'srv_prefill_ms',
                   'srv_decode_ms', 'srv_log_matched', 'action_empty', 'echoed_request_id')


def _key_freq(rows):
    freq = {}
    for r in rows:
        for k in (r.get('keys') or []):
            freq[k] = freq.get(k, 0) + 1
    return dict(sorted(freq.items(), key=lambda kv: -kv[1]))

def _verify_profile(rows):
    """从服务端 phase_decode_timing 里取每趟 verify 的真实草案数与耗时。"""
    steps, pure, drafts = [], [], {}
    rounds = 0
    pdt = None
    for r in rows:
        pdt = r.get("srv_phase_decode_timing")
        if not isinstance(pdt, dict):
            continue
        items = pdt.get("steps") or []
        if items:
            rounds += 1
        for s in items:
            if not isinstance(s, dict):
                continue
            if isinstance(s.get("step_ms"), (int, float)):
                steps.append(float(s["step_ms"]))
            if s.get("category") == "pure_action" and isinstance(s.get("step_ms"),
                                                             (int, float)):
                pure.append(float(s["step_ms"]))
            d = s.get("drafts")
            if isinstance(d, int):
                drafts[d] = drafts.get(d, 0) + 1
    return {
        "rounds_with_timing": rounds,
        "drafts_per_step_hist": dict(sorted(drafts.items())),
        "implied_verify_width": (max(drafts) + 1) if drafts else None,
        "step_ms_all": stats(steps),
        "step_ms_pure_action": stats(pure),
        "unit": (pdt.get("unit") if isinstance(pdt, dict) else None),
        "source": "srv_phase_decode_timing（CUDA event，仅 decode 趟）",
    }

def summarize_arm(res):
    rows = res['rows']
    missing = {k: sum(1 for r in rows if r.get(k) is None) for k in MISSING_TRACKED}
    valid = [r for r in rows if r.get('action_valid')]
    return {
        'label': res['label'],
        'url': res['target']['url'],
        'declared_env': res.get('declared_env'),
        'n_rows': len(rows),
        'errors': res['errors'],
        'server_log': res['server_log'],
        'server_log_note': res.get('server_log_note'),
        'server_log_events_matched': res['server_log_events_matched'],
        'latency_ms': {
            'client_wall': stats([r.get('client_ms') for r in rows]),
            'server_total': stats([r.get('server_total_ms') for r in rows]),
            'server_gpu_wall': stats([r.get('gpu_wall_ms') for r in rows]),
            'server_decode': stats([r.get('srv_decode_ms') for r in rows]),
            'server_prefill': stats([r.get('srv_prefill_ms') for r in rows]),
        },
        'cold_first_step': stats([r.get('client_ms') for r in rows if r.get('step') == 0]),
        'speculative': {
            'verify_steps_total': (sum(r['verify_steps'] for r in rows
                                       if isinstance(r.get('verify_steps'), (int, float)))
                                   or None),
            'verify_steps_per_round_mean': mean_or_none([r.get('verify_steps') for r in rows]),
            'accepted_tokens_per_step_mean': mean_or_none(
                [r.get('accepted_tokens_per_step') for r in rows]),
            'accept_rate_mean': mean_or_none([r.get('srv_accept_rate') for r in rows]),
            'draft_accept_ratio_mean': mean_or_none([r.get('draft_accept_ratio') for r in rows]),
            'draft_proposed_total': (sum(r['srv_draft_proposed'] for r in rows
                                        if isinstance(r.get('srv_draft_proposed'), int)) or None),
            'draft_accepted_total': (sum(r['srv_draft_accepted'] for r in rows
                                         if isinstance(r.get('srv_draft_accepted'), int)) or None),
            'slot_accept_rates_last': rows[-1].get('srv_slot_accept_rates') if rows else None,
            'turn_mtp_counts_after': res.get('turn_mtp_counts_after'),
        },
        'actions': {
            'valid_rate': round(len(valid) / len(rows), 4) if rows else None,
            'empty_rate_among_valid': (round(sum(1 for r in valid if r.get('action_empty'))
                                            / len(valid), 4) if valid else None),
            'invalid': len(rows) - len(valid),
            'thought_rows': sum(1 for r in rows if r.get('kind') == 'thought'),
            'empty_rows': sum(1 for r in rows if r.get('action_empty')),
            'key_freq': _key_freq(rows),
        },
        'verify_profile': _verify_profile(rows),
        'tokens': {'output_mean': mean_or_none([r.get('output_tokens') for r in rows]),
                   'prompt_mean': mean_or_none([r.get('prompt_tokens') for r in rows])},
        'health_fingerprint': {'before': res['health_before'], 'after': res['health_after']},
        'post_warmup_jit_delta': res.get('post_warmup_jit_delta'),
        'total_turns_delta': res.get('total_turns_delta'),
        'missing_fields': missing,
    }


# --------------------------------------------------------------------------- #
# A/B 比较
# --------------------------------------------------------------------------- #
def compare_arms(base, test, *, mouse_tol=4):
    """按 (rep, step, frame_sha16) 对齐：两边必须是同一批帧字节，否则拒绝出结论。"""
    b_rows = {(r['rep'], r['step'], r['frame_sha16']): r for r in base['rows']}
    t_rows = {(r['rep'], r['step'], r['frame_sha16']): r for r in test['rows']}
    common = sorted(set(b_rows) & set(t_rows))
    if not common:
        return {'aligned': 0, 'reason': '没有任何 (rep, step, frame_sha16) 相同的行：'
                '两边帧包不是同一批字节，拒绝给出一致性数字'}
    out_of_scope = len(b_rows) - len(common) + len(t_rows) - len(common)
    exact = keys_same = mouse_close = reply_same = 0
    jac = []
    diverge = []
    for key in common:
        b, t = b_rows[key], t_rows[key]
        kb, kt = list(b.get('keys') or []), list(t.get('keys') or [])
        union = set(kb) | set(kt)
        jac.append(len(set(kb) & set(kt)) / len(union) if union else 1.0)
        same_keys = kb == kt
        mb, mt = b.get('mouse_total'), t.get('mouse_total')
        close = (isinstance(mb, list) and isinstance(mt, list)
                 and len(mb) == len(mt)
                 and all(abs(x - y) <= mouse_tol for x, y in zip(mb, mt)))
        both_valid = bool(b.get('action_valid')) and bool(t.get('action_valid'))
        if both_valid and same_keys and close:
            exact += 1
        if same_keys:
            keys_same += 1
        if close:
            mouse_close += 1
        if b.get('reply_sha16') and b.get('reply_sha16') == t.get('reply_sha16'):
            reply_same += 1
        if not (same_keys and close) and len(diverge) < 24:
            diverge.append({'rep': key[0], 'step': key[1], 'frame': t.get('frame'),
                            'base_keys': kb, 'test_keys': kt,
                            'base_mouse': mb, 'test_mouse': mt,
                            'base_error': b.get('error'), 'test_error': t.get('error')})
    n = len(common)
    return {'aligned': n, 'unaligned_rows': out_of_scope, 'mouse_tol': mouse_tol,
            'exact_action_rate': round(exact / n, 4),
            'keys_identical_rate': round(keys_same / n, 4),
            'mouse_close_rate': round(mouse_close / n, 4),
            'reply_bit_identical_rate': round(reply_same / n, 4),
            'key_set_jaccard_mean': round(statistics.fmean(jac), 4) if jac else None,
            'divergences': diverge,
            'caveat': '一致性受服务端采样温度与 RNG 消耗次序影响（见 health 指纹的 '
                      'action_temperature / reasoning_temperature）；两边采样参数不同或'
                      '图内 RNG 次序不同（HANDOVER 13.3 第 4 条）时，不能把分歧直接当回归'}


DELTA_PATHS = (
    ('client_p50_ms', ('latency_ms', 'client_wall', 'p50')),
    ('client_p95_ms', ('latency_ms', 'client_wall', 'p95')),
    ('server_total_p50_ms', ('latency_ms', 'server_total', 'p50')),
    ('server_total_p95_ms', ('latency_ms', 'server_total', 'p95')),
    ('gpu_wall_p50_ms', ('latency_ms', 'server_gpu_wall', 'p50')),
    ('gpu_wall_p95_ms', ('latency_ms', 'server_gpu_wall', 'p95')),
    ('decode_ms_p50', ('latency_ms', 'server_decode', 'p50')),
    ('verify_steps_per_round', ('speculative', 'verify_steps_per_round_mean')),
    ('accepted_tokens_per_step', ('speculative', 'accepted_tokens_per_step_mean')),
    ('accept_rate', ('speculative', 'accept_rate_mean')),
    ('draft_accept_ratio', ('speculative', 'draft_accept_ratio_mean')),
    ('action_valid_rate', ('actions', 'valid_rate')),
    ('action_empty_rate', ('actions', 'empty_rate_among_valid')),
    ('output_tokens_mean', ('tokens', 'output_mean')),
)


def delta_table(base, test):
    out = {}
    for name, path in DELTA_PATHS:
        def pick(arm, p=path):
            cur = arm
            for key in p:
                cur = (cur or {}).get(key)
            return cur
        b, t = pick(base), pick(test)
        cell = {'base': b, 'test': t}
        if isinstance(b, (int, float)) and isinstance(t, (int, float)):
            cell['delta'] = round(t - b, 4)
            cell['ratio'] = round(t / b, 4) if b else None
        else:
            cell['delta'] = None
            cell['ratio'] = None
        out[name] = cell
    return out


def render_markdown(base_sum, test_sum, ab, audit):
    L = []
    L.append('# SASH 验证宽度 A/B 回放基准（基线 vs 被测）')
    L.append('')
    L.append('- 帧包判定：**%s**（%s 帧）；原因：%s' % (
        audit.get('verdict'), audit.get('count'),
        '；'.join(audit.get('reasons') or []) or '无'))
    L.append('- 基线 arm：`%s` -> %s' % (base_sum['label'], base_sum['url']))
    L.append('- 被测 arm：`%s` -> %s' % (test_sum['label'], test_sum['url']))
    for arm in (base_sum, test_sum):
        L.append('- `%s` 行数 %s，日志 join 命中 %s，测量期间 post-warmup JIT 增量 %s，' 
                 'total_turns 增量 %s（JIT 增量>0 说明计时混入形状特化冷缓存，读数作废）' % (
            arm['label'], arm['n_rows'], arm['server_log_events_matched'],
            arm['post_warmup_jit_delta'], arm.get('total_turns_delta')))
    L += ['', '| 指标 | 基线 | 被测 | 差值 | 比值 |', '|---|---:|---:|---:|---:|']
    for name, cell in ab['delta'].items():
        L.append('| %s | %s | %s | %s | %s |' % (name, cell['base'], cell['test'],
                                                 cell['delta'], cell['ratio']))
    cons = ab['consistency']
    L += ['', '## 与基线动作一致性']
    if cons.get('reason'):
        L.append('- 一致性未测：' + cons['reason'])
    else:
        L.append('- 对齐行数：%s（未对齐 %s 行）' % (cons.get('aligned'),
                                                    cons.get('unaligned_rows')))
        L.append('- 完全一致率（按键+鼠标）：%s' % cons.get('exact_action_rate'))
        L.append('- 按键序列一致率：%s' % cons.get('keys_identical_rate'))
        L.append('- 鼠标总量接近率（±%s）：%s' % (cons.get('mouse_tol'),
                                                 cons.get('mouse_close_rate')))
        L.append('- 回复逐位相同率：%s' % cons.get('reply_bit_identical_rate'))
        L.append('- 按键集合 Jaccard 均值：%s' % cons.get('key_set_jaccard_mean'))
        if cons.get('divergences'):
            L.append('- 前 %d 个分歧帧：%s' % (len(cons['divergences']),
                                             json.dumps(cons['divergences'][:6],
                                                        ensure_ascii=False)))
        L.append('- 注意：' + cons.get('caveat', ''))
    L += ['', '## 缺失字段计数（留空不造假）',
          '- 基线：' + json.dumps(base_sum['missing_fields'], ensure_ascii=False),
          '- 被测：' + json.dumps(test_sum['missing_fields'], ensure_ascii=False),
          '- 基线日志说明：' + str(base_sum.get('server_log_note')),
          '- 被测日志说明：' + str(test_sum.get('server_log_note'))]
    L += ['', '## 服务端身份指纹（被测服务隔离证据）',
          '- 基线 before：' + json.dumps(base_sum['health_fingerprint']['before'],
                                        ensure_ascii=False),
          '- 被测 before：' + json.dumps(test_sum['health_fingerprint']['before'],
                                        ensure_ascii=False)]
    L += ['', '## 所需真实录像格式', '- ' + REQUIRED_RECORDING['why']]
    L += ['- ' + item for item in REQUIRED_RECORDING['format']]
    L.append('- 现有素材判定：' + REQUIRED_RECORDING['current_material'])
    L.append('')
    return '\n'.join(L)


# --------------------------------------------------------------------------- #
# CLI
# --------------------------------------------------------------------------- #
def collect_frames(args):
    if args.files:
        missing = [p for p in args.files if not Path(p).is_file()]
        if missing:
            raise SystemExit('帧文件不存在：' + repr(missing))
        return [Path(p) for p in args.files]
    path = Path(args.frames)
    if path.is_dir():
        files = [p for p in path.rglob('*')
                 if p.is_file() and p.suffix.lower() in ('.png', '.jpg', '.jpeg')]
        files.sort(key=lambda p: natural_key(p.name))
        manifest = read_manifest(path)
        if manifest:
            files = [path / r['file'] for r in manifest if (path / r['file']).is_file()]
        if not files:
            raise SystemExit(str(path) + ' 下没有帧')
        return files[:args.max_frames] if args.max_frames else files
    parts = [p.strip() for p in str(args.frames).split(',') if p.strip()]
    missing = [p for p in parts if not Path(p).is_file()]
    if missing:
        raise SystemExit('帧文件不存在：' + repr(missing))
    return [Path(p) for p in parts][:args.max_frames or None]


def arm_specs(args):
    logs = parse_kv_list(args.server_log)
    envs = parse_kv_list(args.arm_env)
    urls = parse_kv_list(args.arm)
    if not urls:
        raise SystemExit('至少要一个 --arm label=http://127.0.0.1:<port>')
    return [{'label': label, 'url': url, 'server_log': logs.get(label),
             'env': envs.get(label)} for label, url in urls.items()]


def cmd_audit(args):
    paths = collect_frames(args)
    frames = load_frames(','.join(str(p) for p in paths),
                         width=args.width, quality=args.quality)
    audit = audit_frames(frames, min_frames=args.min_frames, max_gap_s=args.max_gap_s,
                         still_diff=args.still_diff, cut_diff=args.cut_diff)
    audit['frame_source'] = str(args.frames)
    print(json.dumps(audit, ensure_ascii=False, indent=2))
    print('')
    print('== 所需真实录像格式 ==')
    print(json.dumps(REQUIRED_RECORDING, ensure_ascii=False, indent=2))
    if args.out:
        Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.out).write_text(json.dumps(audit, ensure_ascii=False, indent=2),
                                  encoding='utf-8')
    if audit['verdict'] != 'continuous':
        print('结论：当前帧包只够冒烟，不能用于 T=4/T=8 的延迟与接受率结论。')
    return 0


def cmd_run(args):
    paths = collect_frames(args)
    frames = load_frames(','.join(str(p) for p in paths), width=args.width,
                         quality=args.quality)
    audit = audit_frames(frames, min_frames=args.min_frames, max_gap_s=args.max_gap_s,
                         still_diff=args.still_diff, cut_diff=args.cut_diff)
    arms = arm_specs(args)
    plan = {'frame_audit': audit, 'arms': [{k: v for k, v in a.items() if k != 'env'}
                                           for a in arms],
            'reps': args.reps, 'warmup': args.warmup, 'mode': args.mode,
            'max_tokens': args.max_tokens, 'requests_planned':
            max(0, args.reps * len(frames) - args.warmup)}
    print(json.dumps(plan, ensure_ascii=False, indent=2))
    if audit['verdict'] != 'continuous' and not args.accept_smoke_only:
        print('')
        print('拒绝开跑：帧包不是连续实录（加 --accept-smoke-only 可强行冒烟）。')
        return 2
    if args.dry_run:
        print('')
        print('--dry-run：只做地址/帧包检查，未发出任何推理请求。')
        return 0
    parse_output, src = load_action_parser()
    print('[action_protocol] ' + str(src), flush=True)
    if parse_output is None:
        print('[warn] 官方解析器不可用 -> 动作维度全部留空', file=sys.stderr)
    prompt = build_system_prompt(args.mode, args.instruction, args.prompt_file)
    prepared = prepare_frames(paths, args.width, args.quality)
    print('帧字节定稿：%d 帧，width=%d q=%d；sha16 列表用于 A/B 对齐' % (
        len(prepared), args.width, args.quality), flush=True)
    out_dir = Path(args.out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    results = {}
    for arm in arms:
        print('')
        print('== arm %s -> %s ==' % (arm['label'], arm['url']), flush=True)
        res = run_arm(args, arm, prepared, parse_output, prompt)
        results[arm['label']] = res
        rows_path = out_dir / ('rows_' + arm['label'] + '.jsonl')
        with rows_path.open('w', encoding='utf-8') as fh:
            for row in res['rows']:
                fh.write(json.dumps(row, ensure_ascii=False) + '\n')
        summary = summarize_arm(res)
        (out_dir / ('summary_' + arm['label'] + '.json')).write_text(
            json.dumps(summary, ensure_ascii=False, indent=2), encoding='utf-8')
        (out_dir / ('arm_' + arm['label'] + '.json')).write_text(
            json.dumps(res, ensure_ascii=False, indent=2), encoding='utf-8')
        print('  行数 %d，日志 join %d，JIT 增量 %s，错误 %d' % (
            len(res['rows']), res['server_log_events_matched'],
            res['post_warmup_jit_delta'], len(res['errors'])), flush=True)
        print('  产物 %s' % rows_path, flush=True)
    labels = list(results)
    if len(labels) == 1:
        print(json.dumps(summarize_arm(results[labels[0]]), ensure_ascii=False, indent=2))
    if len(labels) >= 2:
        base_label, test_label = labels[0], labels[1]
        bsum, tsum = summarize_arm(results[base_label]), summarize_arm(results[test_label])
        ab = {'base': base_label, 'test': test_label,
              'delta': delta_table(bsum, tsum),
              'consistency': compare_arms(results[base_label], results[test_label],
                                          mouse_tol=args.mouse_tol),
              'frame_audit': audit}
        (out_dir / 'ab.json').write_text(json.dumps(ab, ensure_ascii=False, indent=2),
                                          encoding='utf-8')
        md = render_markdown(bsum, tsum, ab, audit)
        (out_dir / 'ab_report.md').write_text(md, encoding='utf-8')
        print('')
        print(md)
    return 0


def cmd_compare(args):
    base = json.loads(Path(args.base_arm).read_text(encoding='utf-8'))
    test = json.loads(Path(args.test_arm).read_text(encoding='utf-8'))
    audit = {'verdict': 'unknown', 'count': 0, 'reasons': ['未提供帧包体检']}
    if args.audit_json:
        audit = json.loads(Path(args.audit_json).read_text(encoding='utf-8'))
    bsum, tsum = summarize_arm(base), summarize_arm(test)
    ab = {'delta': delta_table(bsum, tsum),
          'consistency': compare_arms(base, test, mouse_tol=args.mouse_tol)}
    md = render_markdown(bsum, tsum, ab, audit)
    if args.out:
        Path(args.out).parent.mkdir(parents=True, exist_ok=True)
        Path(args.out).write_text(md, encoding='utf-8')
    print(md)
    return 0


def add_frames_args(p):
    p.add_argument('--frames', default=str(ROOT / 'tmp'),
                   help='帧目录（默认 tmp/），或逗号分隔的帧文件列表')
    p.add_argument('--files', nargs='*', help='显式帧文件列表，优先于 --frames')
    p.add_argument('--max-frames', type=int, default=0, help='截断帧数，0 为不截断')
    p.add_argument('--min-frames', type=int, default=300, help='连续性判定最少帧数')
    p.add_argument('--max-gap-s', type=float, default=1.0)
    p.add_argument('--still-diff', type=float, default=0.3)
    p.add_argument('--cut-diff', type=float, default=18.0)
    p.add_argument('--width', type=int, default=896, help='缩放宽度，高按比例')
    p.add_argument('--quality', type=int, default=82)
    p.add_argument('--out-dir', default=str(ROOT / 'tmp' / 't8_ab'))


def build_parser():
    ap = argparse.ArgumentParser(description='SASH T=4/T=8 A/B 回放基准（纯 CPU 客户端）')
    sub = ap.add_subparsers(dest='cmd', required=True)
    p = sub.add_parser('audit', help='只做帧包连续性体检（不联网）')
    add_frames_args(p)
    p.add_argument('--out', help='把体检结果写成 JSON')
    p.set_defaults(func=cmd_audit)
    p = sub.add_parser('run', help='跑一个或多个 arm 的回放基准')
    add_frames_args(p)
    p.add_argument('--arm', action='append', default=[],
                   help='label=http://127.0.0.1:<port>，可重复，第一个当基线')
    p.add_argument('--server-log', action='append', default=[],
                   help='label=<服务端 JSONL 路径>，accept_rate/n_steps 的唯一来源')
    p.add_argument('--arm-env', action='append', default=[],
                   help='label=<环境说明>，只登记不校验')
    p.add_argument('--require', action='append', default=[],
                   help='key=value，对 /health 做硬指纹校验，可重复')
    p.add_argument('--expect-port', type=int, default=None)
    p.add_argument('--allow-production', default=None, metavar='REASON',
                   help='显式理由后才允许打 8000/8099，默认禁止')
    p.add_argument('--model', default='Lumine2')
    p.add_argument('--mode', choices=['adaptive', 'instant'], default='adaptive')
    p.add_argument('--backend', choices=['sash', 'llama'], default='sash')
    p.add_argument('--instruction', default=DEFAULT_INSTRUCTION)
    p.add_argument('--prompt-file', default=None)
    p.add_argument('--max-tokens', type=int, default=192)
    p.add_argument('--reps', type=int, default=1)
    p.add_argument('--warmup', type=int, default=2, help='丢弃前 N 个观察步（预热）')
    p.add_argument('--timeout', type=float, default=30.0)
    p.add_argument('--wait-idle', type=float, default=15.0)

    p.add_argument('--pace-ms', type=float, default=0.0, help='每步最小间隔，0 为背靠背')
    p.add_argument('--no-reset', dest='reset', action='store_false',
                   help='不发 /reset（默认 episode 前 reset 一次）')
    p.add_argument('--continuous-session', action='store_true',
                   help='多 reps 之间不 reset，串成一个长 session')
    p.add_argument('--accept-smoke-only', action='store_true')
    p.add_argument('--dry-run', action='store_true', help='只做检查，不发推理请求')
    p.add_argument('--mouse-tol', type=int, default=4)
    p.add_argument('--verbose', action='store_true')
    p.set_defaults(func=cmd_run, reset=True)
    p = sub.add_parser('compare', help='把两份 arm_*.json 并成 A/B 表')
    p.add_argument('--base-arm', required=True)
    p.add_argument('--test-arm', required=True)
    p.add_argument('--audit-json')
    p.add_argument('--mouse-tol', type=int, default=4)
    p.add_argument('--out')
    p.set_defaults(func=cmd_compare)
    return ap


def main(argv=None):
    args = build_parser().parse_args(argv)
    try:
        return args.func(args)
    except IsolationError as exc:
        print('[隔离拒绝] ' + str(exc), file=sys.stderr)
        return 3


if __name__ == '__main__':
    raise SystemExit(main())