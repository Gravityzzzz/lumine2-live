"""Configuration loading for the Lumine2 live rig.

Single JSON file next to the project root keeps the launcher scripts and the
web overlay in sync without a YAML dependency.
"""

from __future__ import annotations

import json
import os
from dataclasses import dataclass, field

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
DEFAULT_CONFIG = os.path.join(ROOT, "config.json")


@dataclass
class ModelConfig:
    # 推理后端：llama = llama.cpp /v1（客户端 History 拼上下文，现状默认）；
    # sash = 官方 SASH 服务端（上下文由服务端自管，此时 url 指向 8000）。
    backend: str = "llama"
    url: str = "http://127.0.0.1:8099"
    name: str = "Lumine2"
    max_tokens: int = 192
    timeout_s: float = 25.0
    temperature: float = 0.0


@dataclass
class GameConfig:
    process: str = "YuanShen.exe"
    instruction: str = "推进游戏主线剧情，逐步探索和解锁地图"
    require_focus: bool = False
    # Appended after the game + mode prompts. The vendor prompt never tells the
    # model to leave a menu it opened, and in practice it will happily keep
    # pressing W inside the bag screen.
    extra_prompt: str = (
        "**界面状态**\n"
        "- 如果你当前停留在背包、地图、角色、任务、设置等菜单界面，"
        "第一优先是按 Esc 关闭菜单回到游戏画面，再进行其他操作。\n"
        "- 除非当前任务明确要求，不要打开背包、地图或角色界面。\n"
        "- 普通跑图时优先保持移动，只有需要交互时再停下按键。"
    )


@dataclass
class InputConfig:
    enabled: bool = True          # False = dry run, never touch the real keyboard/mouse


@dataclass
class LoopConfig:
    obs_fps: int = 5
    history_frames: int = 4
    episodes: int = 3
    chunk_ms: int | None = None       # None -> stretch from measured p50
    min_chunk_ms: int = 33
    max_chunk_ms: int = 160
    force_thought_every: int = 90
    # 空动作看门狗：模型被地形或怪物模型挡住时会持续输出空动作
    # （实测一段 362 步 / 72 s，任务距离全程不变），提示词改不动。
    # 连续 noop_nudge_after 步无任何输入时，主动插一个"后退 + 转视角"
    # 的小动作把角色挪开。置 noop_nudge=False 回到原行为。
    noop_nudge: bool = True
    noop_nudge_after: int = 6
    # 画面静止看门狗：覆盖「有输入但一动不动」的坍缩（长按 A+W 贴墙跑等）。
    # 判据是降采样灰度帧差，不需要读游戏状态。
    stuck_nudge: bool = True
    stuck_after: int = 12
    # 重复动作看门狗：坍缩的本质是「策略不再变化」。实测模型会连续上百步
    # 输出完全相同的动作块（空动作 / A+D / A+W），而画面可能一直在动
    # （草、云、光照），所以「画面静止」判据经常打不着。改为直接看动作文本。
    repeat_nudge: bool = True
    repeat_after: int = 20
    # Cold start: with an empty history the model answers "do nothing" and then
    # reinforces it, because every recorded action is also a no-op. Seeding one
    # or two turns of ordinary movement gives it momentum; this mirrors a real
    # session where the player was already playing when the agent took over.
    seed_turns: int = 2
    seed_action: str = ("<|action_start|>-10 0 0<|action_sep|> W<|action_sep|> W"
                        "<|action_sep|> W<|action_sep|> W<|action_sep|> W<|action_sep|> W"
                        "<|action_end|>")
    max_idle_s: float = 30.0
    # Overlap the ~200 ms action with the next request's prefill. settle_ms is
    # how long to wait for a frame that shows the action in effect before the
    # next request goes out (one frame interval at obs_fps=10 is 100 ms).
    overlap: bool = True
    settle_ms: int = 100
    # Push the model into its thinking channel before it answers. Without this
    # it replies with the pure no-op on nearly every frame; see tools/probe_force.py.
    prefill_thought: bool = True


@dataclass
class CaptureConfig:
    backend: str = "auto"          # auto | wgc | mss
    jpeg_quality: int = 82
    input_width: int = 1280           # model expects 1280x720
    overlay_fps: int = 6
    overlay_width: int = 960
    # 抓帧请求速率（Hz）。None/0 = 沿用 loop.obs_fps（与改动前完全一致）。
    # WGC 的 minimum_update_interval 会按源帧率量化：本机游戏约 30fps，请求
    # 20fps（间隔 50ms）实测只拿到 ~17fps，请求 40-60fps 才能拿满 ~30fps。
    # 环境变量 LUMINE2_CAPTURE_HZ 也能覆盖（无需改 config.json）。
    capture_hz: int | None = None
    # overlay 的缩放 + JPEG 编码是否移出 WGC 回调线程（默认关，老行为）。
    # 开关：LUMINE2_OVERLAY_OFFLOAD=1 或 config.json 的 capture.overlay_offload。
    overlay_offload: bool = False


@dataclass
class ServerConfig:
    host: str = "127.0.0.1"
    port: int = 8765


@dataclass
class OverlayConfig:
    title: str = "Lumine2 实时推理 · 原神实机演示"
    game: str = "原神"
    model: str = ""


@dataclass
class Config:
    model: ModelConfig = field(default_factory=ModelConfig)
    game: GameConfig = field(default_factory=GameConfig)
    loop: LoopConfig = field(default_factory=LoopConfig)
    input: InputConfig = field(default_factory=InputConfig)
    capture: CaptureConfig = field(default_factory=CaptureConfig)
    server: ServerConfig = field(default_factory=ServerConfig)
    overlay: OverlayConfig = field(default_factory=OverlayConfig)

    @staticmethod
    def load(path: str | None = None) -> "Config":
        path = path or os.environ.get("LUMINE2_CONFIG") or DEFAULT_CONFIG
        with open(path, "r", encoding="utf-8") as fh:
            raw = json.load(fh)
        cfg = Config(
            model=ModelConfig(**raw.get("model", {})),
            game=GameConfig(**raw.get("game", {})),
            loop=LoopConfig(**raw.get("loop", {})),
            input=InputConfig(**raw.get("input", {})),
            capture=CaptureConfig(**raw.get("capture", {})),
            server=ServerConfig(**raw.get("server", {})),
            overlay=OverlayConfig(**raw.get("overlay", {})),
        )
        return cfg
