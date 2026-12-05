"""Overlay server: static page, WebSocket feed, and the small JSON API.

The agent runs in its own thread; this module only moves data to the browser.
Port defaults to 8766 because 8765 is occupied on this machine by an input-method
helper that accepts TCP connections but never answers HTTP.
"""

from __future__ import annotations

import asyncio
import json
import os
import subprocess
import time
from collections import deque

from fastapi import FastAPI, WebSocket, WebSocketDisconnect
from fastapi.responses import FileResponse, JSONResponse
from fastapi.staticfiles import StaticFiles

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
WEB = os.path.join(ROOT, "web")
BENCH_FILE = os.path.join(ROOT, "bench_results.json")

LEDGER_FALLBACK = [
    {"id": f"{i:02d}", "name": name, "before": "—", "after": "—", "delta": "—", "status": "todo"}
    for i, name in enumerate([
        "抓屏后端：全屏 BitBlt → 窗口区域", "缩放：双线性 → 区域采样",
        "JPEG 质量 95 → 82", "输入宽度 1280 → 896",
        "历史帧 6 → 4", "历史帧 4 → 2",
        "思考历史 3 轮 → 0 轮", "动作分片 33ms → 自适应拉伸",
        "服务端 flash-attn 关闭 → 开启", "KV 前缀缓存关闭 → 开启",
        "上下文 32k → 16k", "批大小 2048 → 512",
        "输出上限 512 → 160 tok", "贪心 · 温度 0.0",
        "视觉投影器 f16 → Q8_0", "并发槽 4 → 1",
    ], start=1)
]


def load_ledger() -> dict:
    if os.path.exists(BENCH_FILE):
        try:
            with open(BENCH_FILE, encoding="utf-8") as fh:
                data = json.load(fh)
            return {"updated": data.get("updated", ""), "rows": data.get("rows", LEDGER_FALLBACK)}
        except (json.JSONDecodeError, OSError):
            pass
    return {"updated": "", "rows": LEDGER_FALLBACK}


def _vram_gb() -> float | None:
    """Total VRAM currently allocated on the GPU, via nvidia-smi (no torch import)."""
    try:
        out = subprocess.run(
            ["nvidia-smi", "--query-gpu=memory.used", "--format=csv,noheader,nounits"],
            capture_output=True, text=True, timeout=2)
        first = out.stdout.strip().splitlines()[0]
        return round(float(first) / 1024.0, 1)
    except Exception:
        return None


class Hub:
    """Fan-out to every connected overlay, driven from the agent thread."""

    def __init__(self):
        self.queues: set[asyncio.Queue] = set()
        self.loop: asyncio.AbstractEventLoop | None = None
        self.last: dict = {}

    def bind(self, loop: asyncio.AbstractEventLoop) -> None:
        self.loop = loop

    def publish(self, payload: dict) -> None:
        if payload.get("type") == "step":
            self.last = payload
        if self.loop is None:
            return
        try:
            self.loop.call_soon_threadsafe(self._deliver, payload)
        except RuntimeError:
            pass

    def _deliver(self, payload: dict) -> None:
        for queue in list(self.queues):
            if queue.full():
                try:
                    queue.get_nowait()          # drop the oldest frame/step
                except asyncio.QueueEmpty:
                    pass
            try:
                queue.put_nowait(payload)
            except asyncio.QueueFull:
                pass


def create_app(agent=None, cfg=None) -> FastAPI:
    app = FastAPI(title="Lumine2 Live")
    hub: Hub = agent.hub if agent is not None else Hub()
    recent = deque(maxlen=200)

    @app.on_event("startup")
    async def _startup():
        hub.bind(asyncio.get_running_loop())

        async def stats_loop():
            while True:
                await asyncio.sleep(2.0)
                if agent is not None:
                    st = agent.state()
                    hub.publish({
                        "type": "stats",
                        "steps": st.get("step"),
                        "tok_s": st.get("tok_s"),
                        "p50_step_ms": st.get("p50_step_ms"),
                        "p50_infer_ms": st.get("p50_infer_ms"),
                        "p95_step_ms": agent.s_step.snapshot()["p95"],
                        "fps_obs": st.get("fps_obs"),
                        "uptime_s": st.get("uptime_s"),
                        "vram_gb": _vram_gb(),
                    })

        asyncio.create_task(stats_loop())

    @app.get("/api/state")
    async def api_state():
        base = agent.state() if agent is not None else {"running": False}
        return JSONResponse({**base, "last_step": hub.last or None})

    @app.get("/api/ledger")
    async def api_ledger():
        return JSONResponse(load_ledger())

    @app.get("/api/log")
    async def api_log():
        return JSONResponse({"lines": list(recent)})

    @app.post("/api/pause")
    async def api_pause():
        if agent is not None:
            agent.paused = True
        return {"paused": True}

    @app.post("/api/resume")
    async def api_resume():
        if agent is not None:
            agent.paused = False
        return {"paused": False}

    @app.post("/api/stop")
    async def api_stop():
        # 优雅停机：先松键再停线程。进程被 kill/TerminateProcess 时 finally 不会执行，
        # 按住的键会永久留在系统里 —— 实测后果是角色一直对着墙走。
        if agent is not None:
            agent.stop()
        return {"stopped": True}

    @app.post("/api/reset")
    async def api_reset():
        if agent is not None:
            agent.history.reset()
        return {"reset": True}

    @app.post("/api/consult")
    async def api_consult(payload: dict | None = None):
        """Ask the advisor directly and inject its answer on the next round.

        Same path the model's own confused thoughts take (_consult_advisor);
        exposed so the link can be tested without waiting for the model to
        happen to feel unsure, and so an operator can borrow the second opinion.
        """
        text = str((payload or {}).get("text") or "").strip()
        if agent is None or not text:
            return {"asked": False}
        agent._consult_advisor(text, text, source="manual")
        return {"asked": True, "text": text[:120]}

    @app.post("/api/say")
    async def api_say(payload: dict | None = None):
        """Inject one line into the next inference round.

        The message rides in as a text part of the *current* user message, in
        front of the image: the server's KV prefix stays intact, so this costs a
        few extra tokens instead of a re-prefill. Consumed once, never repeated.
        """
        text = str((payload or {}).get("text") or "").strip()
        if agent is not None and text:
            agent.say(text)
        return {"queued": bool(text), "text": text[:120]}

    @app.websocket("/ws")
    async def ws_endpoint(ws: WebSocket):
        await ws.accept()
        queue: asyncio.Queue = asyncio.Queue(maxsize=32)
        hub.queues.add(queue)
        cfg_o = cfg.overlay if cfg is not None else None
        try:
            await ws.send_json({
                "type": "hello",
                "title": cfg_o.title if cfg_o else "Lumine2 Live",
                "game": cfg_o.game if cfg_o else "原神",
                "model": cfg_o.model if cfg_o else "",
                "resolution": [1920, 1080],
                "fps": cfg.capture.overlay_fps if cfg else 6,
            })
            await ws.send_json({"type": "ledger", **load_ledger()})

            fps = max(1, cfg.capture.overlay_fps) if cfg else 6
            last_seq = -1

            async def ticker():
                nonlocal last_seq
                while True:
                    if agent is not None:
                        jpeg, seq = agent.capture.overlay()
                        if jpeg and seq != last_seq:
                            last_seq = seq
                            await queue.put({"type": "frame", "jpeg": jpeg, "seq": seq})
                    await asyncio.sleep(1.0 / fps)

            task = asyncio.create_task(ticker())
            try:
                while True:
                    payload = await queue.get()
                    await ws.send_json(payload)
            finally:
                task.cancel()
        except WebSocketDisconnect:
            pass
        except Exception:
            pass
        finally:
            hub.queues.discard(queue)

    if os.path.isdir(WEB):
        # The page references style.css / app.js relatively, so serve the folder
        # at the root as well; /static stays available for explicit paths.
        app.mount("/static", StaticFiles(directory=WEB), name="static")

        @app.get("/")
        async def index():
            return FileResponse(os.path.join(WEB, "index.html"))

        @app.get("/style.css")
        async def styles():
            return FileResponse(os.path.join(WEB, "style.css"), media_type="text/css")

        @app.get("/app.js")
        async def script():
            return FileResponse(os.path.join(WEB, "app.js"), media_type="application/javascript")

        @app.get("/say")
        async def say_page():
            return FileResponse(os.path.join(WEB, "say.html"))

    return app


def serve(agent, cfg) -> None:
    import uvicorn

    app = create_app(agent, cfg)
    uvicorn.run(app, host=cfg.server.host, port=cfg.server.port, log_level="warning")


if __name__ == "__main__":
    from .config import Config

    serve(None, Config.load())
