"""SASH 官方服务端客户端（上下文由服务端自管）。

与 LlamaClient 的关键区别：客户端不再拼历史。每次请求只带两条消息——

    system   vendor/lumine2-ada-pr6/server/sash/assets/default_prompt.txt，
             占位符 thinking_mode 填运行模式、instruction 填当前目标；
    user     当前帧 image_url + observation_index。

服务端 SessionState 维护 KV/MTP/reasoning 历史与滑动窗口；客户端只在
新 episode 开始时调用 reset() 对齐。返回签名与 LlamaClient.complete()
对齐：(text, info)。

诚实计时：非流式响应体只有 usage 与 _latency_ms/_gpu_wall_ms，没有
prefill/decode 分项，对应字段一律置 None，不做任何推算造假。

流式：complete_stream() 走同一路径的 SSE 版本，边收边把 delta 交给回调，
供 live/agent.py 的分段执行（SegmentActionExecutor）提前注入输入。当前
官方仓库的服务端 SSE 是**整轮缓冲**的（server.py: _stream_checked_reasoning
先跑完 _handle_chat 再一次性 yield 整段回复），所以本客户端拿到的仍是
单个全量 delta，分段执行不会提前——语义与整块执行完全一致，收益为 0。
服务端将来真的按 token 流式输出时，这里无需改动。
"""

from __future__ import annotations

import json
import os
import time

import requests

from .model import ModelError

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SASH_PROMPT = os.path.join(ROOT, "vendor", "lumine2-ada-pr6", "server",
                           "sash", "assets", "default_prompt.txt")

# 与官方提示词的两个运行模式一致；服务端以 --reasoning 启动时用
# Adaptive Thinking，由服务端决定何时输出思考（--force-thinking-steps
# 周期性强制，phase_adaptive_draft 自适应草稿）。
THINKING_MODES = ("Instant", "Adaptive Thinking")


def build_system_prompt(instruction: str, thinking_mode: str = "Adaptive Thinking",
                        path: str | None = None) -> str:
    """读取官方 default_prompt.txt 并填充占位符。

    服务端不会对 <thinking_mode>/<instruction> 做二次渲染，文本原样进
    chat template，所以占位符必须在发送前替换掉（与
    tools/replay_reference_frames.py 的做法一致）。
    """
    if thinking_mode not in THINKING_MODES:
        raise ValueError(f"thinking_mode must be one of {THINKING_MODES}")
    with open(path or SASH_PROMPT, encoding="utf-8") as fh:
        prompt = fh.read()
    return prompt.replace("<thinking_mode>", thinking_mode).replace("<instruction>", instruction)


class SashClient:
    """一个游戏实例对应一个 SASH 服务端进程（服务端只有单一 SessionState）。"""

    def __init__(self, url: str, model: str, instruction: str, *,
                 max_tokens: int = 192, timeout_s: float = 25.0,
                 thinking_mode: str = "Adaptive Thinking",
                 prompt_path: str | None = None):
        self.base = url.rstrip("/")
        self.model = model
        self.max_tokens = max_tokens
        self.timeout_s = timeout_s
        self.system_prompt = build_system_prompt(instruction, thinking_mode, prompt_path)
        self.session = requests.Session()
        self.session.trust_env = False        # 本地服务不得走系统代理
        self.last_timings: dict = {}
        # 观察序号：客户端创建起单调递增，用于把服务端日志里的 cached turn
        # 对回本地帧。reset() 不回绕（服务端的 total_turns 同样单调），
        # 仅做帧对齐标识。
        self.observation_index = 0
        # 服务端在 HTTP 层不认 stream 时置真，之后一律走非流式。
        self.stream_unsupported = False

    # -- endpoints ----------------------------------------------------------
    def health(self) -> dict:
        resp = self.session.get(f"{self.base}/health", timeout=5)
        resp.raise_for_status()
        return resp.json()

    def reset(self) -> None:
        """POST /reset：清空服务端 KV/MTP/reasoning 历史（新 episode 开始）。"""
        try:
            resp = self.session.post(f"{self.base}/reset", json={}, timeout=(5, 15))
        except requests.RequestException as exc:
            raise ModelError(f"reset failed: {exc}") from exc
        if resp.status_code == 409:
            raise ModelError("slot busy (reset)")
        if resp.status_code != 200:
            raise ModelError(f"reset HTTP {resp.status_code}: {resp.text[:200]}")

    # -- inference ----------------------------------------------------------
    def _payload(self, image_b64: str, max_tokens: int | None,
                 hint: str | None = None) -> dict:
        """请求体：非流式与 SSE 共用，只有 stream 字段由调用方改写。

        ``hint`` 是外部注入的一句话（操作者或观众）。它作为当前 user 消息里的
        一个 text 片段放在图像**之前**：服务端自管 KV，只要前缀不变就只算新增
        token，插入几十个字几乎免费；反过来改 system prompt 会作废整个前缀，
        代价是一整段 re-prefill（1280 下约 118 ms）。
        """
        return {
            "model": self.model,
            "max_tokens": int(max_tokens or self.max_tokens),
            "stream": False,
            # Adaptive Thinking：不由客户端强制 action-only，交给服务端
            # （reasoning 模式下服务端自管思考节奏与缓存压实）。
            "action_only": False,
            "messages": [
                {"role": "system", "content": self.system_prompt},
                {
                    "role": "user",
                    "content": [
                        *([{"type": "text", "text": hint}] if hint else []),
                        {"type": "image_url",
                         "image_url": {"url": f"data:image/jpeg;base64,{image_b64}"}},
                    ],
                    # 官方格式：observation_index 挂在最后一条 user 消息上。
                    "observation_index": self.observation_index,
                },
            ],
        }
    def complete(self, image_b64: str, *, max_tokens: int | None = None,
                 hint: str | None = None) -> tuple[str, dict]:
        """发送单帧 [system, user(image)]，返回 (text, info)。

        info 与 LlamaClient.complete() 同键：latency_ms / prompt_tokens /
        output_tokens / prompt_ms / decode_ms / tok_s / finish_reason / text；
        服务端不提供的项目字段为 None。另附 http_status、server_latency_ms、
        gpu_wall_ms、observation_index 供覆盖层与验收使用。
        """
        payload = self._payload(image_b64, max_tokens, hint)
        started = time.perf_counter()
        try:
            resp = self.session.post(f"{self.base}/v1/chat/completions", json=payload,
                                     timeout=(5, self.timeout_s))
        except requests.RequestException as exc:
            raise ModelError(f"request failed: {exc}") from exc
        elapsed_ms = (time.perf_counter() - started) * 1000.0
        if resp.status_code == 409:
            raise ModelError("slot busy")
        if resp.status_code != 200:
            raise ModelError(f"HTTP {resp.status_code}: {resp.text[:300]}")
        try:
            data = resp.json()
        except json.JSONDecodeError as exc:
            raise ModelError(f"bad json: {resp.text[:200]}") from exc

        choices = data.get("choices") or []
        if not choices:
            raise ModelError("empty choices")
        text = (choices[0].get("message") or {}).get("content") or ""
        usage = data.get("usage") or {}
        info = {
            "text": text,
            # 客户端墙钟，与 LlamaClient 的 latency_ms 同口径；
            # 服务端自报的 _latency_ms/_gpu_wall_ms 一并保留作对照。
            "latency_ms": elapsed_ms,
            "http_status": resp.status_code,
            "server_latency_ms": data.get("_latency_ms"),
            "gpu_wall_ms": data.get("_gpu_wall_ms"),
            "prompt_tokens": usage.get("prompt_tokens"),
            "output_tokens": usage.get("completion_tokens"),
            # 非流式响应体没有 prefill/decode 分项与吞吐，置 None（不得造假）。
            "prompt_ms": None,
            "decode_ms": None,
            "tok_s": None,
            "finish_reason": choices[0].get("finish_reason"),
            "observation_index": payload["messages"][-1]["observation_index"],
        }
        # 请求成功才算消耗了一次观察；失败路径不推进序号。
        self.observation_index += 1
        self.last_timings = info
        return text, info

    def complete_stream(self, image_b64: str, *, max_tokens: int | None = None,
                        hint: str | None = None, on_delta=None) -> tuple[str, dict]:
        """SSE 流式版本：边收边把增量交给 on_delta，返回 (text, info)。

        返回键与非流式 complete() 对齐，另加 stream / first_delta_ms /
        delta_count 供验收。服务端在 HTTP 层不认 stream（400/404/405/422/501）
        时自动退回 complete()，并把 stream_unsupported 置真，之后不再尝试。
        SSE 分块里没有 _latency_ms/_gpu_wall_ms，这两个字段一律 None。
        """
        if self.stream_unsupported:
            return self.complete(image_b64, max_tokens=max_tokens, hint=hint)
        payload = self._payload(image_b64, max_tokens, hint)
        payload["stream"] = True
        started = time.perf_counter()
        first_delta_ms = None
        deltas = 0
        parts: list[str] = []
        usage: dict = {}
        finish_reason = None
        try:
            resp = self.session.post(f"{self.base}/v1/chat/completions", json=payload,
                                     timeout=(5, self.timeout_s), stream=True)
        except requests.RequestException as exc:
            raise ModelError(f"request failed: {exc}") from exc
        try:
            if resp.status_code in (400, 404, 405, 422, 501):
                # 服务端不支持 stream：退回非流式，之后不再尝试。
                self.stream_unsupported = True
                return self.complete(image_b64, max_tokens=max_tokens)
            if resp.status_code == 409:
                raise ModelError("slot busy")
            if resp.status_code != 200:
                raise ModelError(f"HTTP {resp.status_code}: {resp.text[:300]}")
            finished = False
            pending = bytearray()

            def _emit(line: bytes) -> None:
                """处理一条 SSE 行；收到 [DONE] 时置 finished。"""
                nonlocal first_delta_ms, deltas, usage, finish_reason, finished
                text_line = line.decode("utf-8", "replace")
                if not text_line.startswith("data:"):
                    return
                body = text_line[5:].strip()
                if not body:
                    return
                if body == "[DONE]":
                    finished = True
                    return
                try:
                    event = json.loads(body)
                except json.JSONDecodeError as exc:
                    raise ModelError(f"bad sse json: {body[:200]}") from exc
                if isinstance(event, dict) and event.get("error"):
                    detail = event["error"]
                    if isinstance(detail, dict):
                        detail = detail.get("message") or detail
                    raise ModelError(f"stream error: {detail}")
                choices = event.get("choices") or []
                if choices:
                    choice = choices[0]
                    piece = (choice.get("delta") or {}).get("content")
                    if piece:
                        deltas += 1
                        if first_delta_ms is None:
                            first_delta_ms = (time.perf_counter() - started) * 1000.0
                        parts.append(piece)
                        if on_delta is not None:
                            on_delta(piece)
                    if choice.get("finish_reason"):
                        finish_reason = choice["finish_reason"]
                if event.get("usage"):
                    usage = event["usage"]

            for block in _sse_blocks(resp):
                pending.extend(block)
                while not finished:
                    newline = pending.find(b"\n")
                    if newline < 0:
                        break
                    line = bytes(pending[:newline])
                    del pending[:newline + 1]
                    _emit(line)
                if finished:
                    break
        finally:
            resp.close()
        elapsed_ms = (time.perf_counter() - started) * 1000.0
        text = "".join(parts)
        info = {
            "text": text,
            "latency_ms": elapsed_ms,
            "http_status": resp.status_code,
            # SSE 分块里没有服务端自报耗时，置 None（不得造假）。
            "server_latency_ms": None,
            "gpu_wall_ms": None,
            "prompt_tokens": usage.get("prompt_tokens"),
            "output_tokens": usage.get("completion_tokens"),
            "prompt_ms": None,
            "decode_ms": None,
            "tok_s": None,
            "finish_reason": finish_reason,
            "observation_index": payload["messages"][-1]["observation_index"],
            "stream": True,
            "first_delta_ms": first_delta_ms,
            "delta_count": deltas,
        }
        self.observation_index += 1
        self.last_timings = info
        return text, info


def _sse_blocks(resp):
    """按"到一块读一块"的方式产出 SSE 字节块。

    requests 的 iter_lines()/iter_content() 默认 chunk_size=512，会为了凑满
    缓冲而阻塞，把服务端已经发出的分段增量吞成一大块（mock 实测首段从 45ms
    拖到 118ms）。这里优先用 urllib3 的 read1：有多少返回多少，不为凑满 amt
    阻塞；没有 read1、或响应体被压缩（read1 会绕过解压）时，退化成
    iter_content(chunk_size=1)。行切分在外面按字节做，多字节 UTF-8 不会被
    截断。
    """
    raw = getattr(resp, "raw", None)
    read1 = getattr(raw, "read1", None)
    encoding = (resp.headers.get("Content-Encoding") or "").strip().lower()
    if read1 is not None and encoding in ("", "identity"):
        while True:
            block = read1(65536)
            if not block:
                return
            yield block
    else:
        yield from resp.iter_content(chunk_size=1)
