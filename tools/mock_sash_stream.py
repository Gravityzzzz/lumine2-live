#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""最小 SASH 兼容 SSE 服务端，只给 tools/test_action_segments.py 用。

不是模型：按脚本化的 delta 节奏重放一段固定回复，用来在没有 GPU / 游戏 /
真实服务的情况下把客户端的流式与分段执行路径跑通并计时。

    python tools/mock_sash_stream.py            # 常驻，打印端口，ctrl-c 退出
"""
from __future__ import annotations

import json
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer


class MockSashServer:
    def __init__(self, pieces, *, prompt_tokens=1000, completion_tokens=14):
        self.pieces = list(pieces)          # [(delay_before_ms, text)]
        self.prompt_tokens = prompt_tokens
        self.completion_tokens = completion_tokens
        self.requests = []
        self._httpd = None
        self._thread = None

    @property
    def reply(self) -> str:
        return "".join(piece for _, piece in self.pieces)

    @property
    def total_ms(self) -> float:
        return float(sum(delay for delay, _ in self.pieces))

    def start(self) -> "MockSashServer":
        outer = self

        class Handler(BaseHTTPRequestHandler):
            protocol_version = "HTTP/1.1"

            def log_message(self, *args):
                pass

            def _json(self, obj, code=200):
                body = json.dumps(obj).encode()
                self.send_response(code)
                self.send_header("Content-Type", "application/json")
                self.send_header("Content-Length", str(len(body)))
                self.end_headers()
                self.wfile.write(body)

            def do_GET(self):
                if self.path == "/health":
                    self._json({"status": "ok"})
                else:
                    self._json({"error": "not found"}, 404)

            def do_POST(self):
                length = int(self.headers.get("Content-Length") or 0)
                body = json.loads(self.rfile.read(length) if length else b"{}")
                if self.path == "/reset":
                    self._json({})
                    return
                if self.path != "/v1/chat/completions":
                    self._json({"error": "not found"}, 404)
                    return
                streaming = bool(body.get("stream"))
                outer.requests.append({"stream": streaming,
                                       "t": time.perf_counter()})
                if not streaming:
                    time.sleep(outer.total_ms / 1000.0)
                    self._json({
                        "id": "mock", "object": "chat.completion",
                        "choices": [{"index": 0, "finish_reason": "stop",
                                     "message": {"role": "assistant",
                                                 "content": outer.reply}}],
                        "usage": {"prompt_tokens": outer.prompt_tokens,
                                  "completion_tokens": outer.completion_tokens},
                        "_latency_ms": outer.total_ms,
                        "_gpu_wall_ms": outer.total_ms,
                    })
                    return
                self.close_connection = True
                self.send_response(200)
                self.send_header("Content-Type", "text/event-stream")
                self.send_header("Cache-Control", "no-cache")
                self.send_header("Connection", "close")
                self.end_headers()
                base = {"id": "mock", "object": "chat.completion.chunk",
                        "created": int(time.time()), "model": "mock"}
                for delay_ms, piece in outer.pieces:
                    if delay_ms:
                        time.sleep(delay_ms / 1000.0)
                    chunk = {**base, "choices": [{"index": 0, "delta": {"content": piece},
                                                  "finish_reason": None}]}
                    self.wfile.write(f"data: {json.dumps(chunk)}\n\n".encode())
                    self.wfile.flush()
                tail = {**base, "choices": [{"index": 0, "delta": {},
                                             "finish_reason": "stop"}],
                        "usage": {"prompt_tokens": outer.prompt_tokens,
                                  "completion_tokens": outer.completion_tokens}}
                self.wfile.write(f"data: {json.dumps(tail)}\n\n".encode())
                self.wfile.write(b"data: [DONE]\n\n")
                self.wfile.flush()

        self._httpd = ThreadingHTTPServer(("127.0.0.1", 0), Handler)
        self._httpd.daemon_threads = True
        self._thread = threading.Thread(target=self._httpd.serve_forever, daemon=True)
        self._thread.start()
        return self

    @property
    def url(self) -> str:
        host, port = self._httpd.server_address[:2]
        return f"http://{host}:{port}"

    def stop(self) -> None:
        if self._httpd is not None:
            self._httpd.shutdown()
            self._httpd.server_close()
            self._httpd = None


if __name__ == "__main__":
    pieces = [(45.0, "<|action_start|>3 4 0<|action_sep|>"), (20.0, " W"),
              (20.0, "<|action_sep|>"), (20.0, " W"), (15.0, "<|action_sep|>"),
              (30.0, "<|action_end|>")]
    srv = MockSashServer(pieces).start()
    print("mock sash listening on", srv.url, flush=True)
    try:
        while True:
            time.sleep(1.0)
    except KeyboardInterrupt:
        srv.stop()
