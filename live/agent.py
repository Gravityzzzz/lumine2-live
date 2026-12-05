"""Lumine 2 live agent loop.

One step is: newest frame -> JPEG -> chat completion -> parse action ->
inject 6x33 ms input slices -> publish timings to the overlay.
"""

from __future__ import annotations

import os
import sys
import threading
import time

import cv2

from . import win
from .capture import Capture
from .config import Config
from .context import History
from .metrics import Sample
from .model import LlamaClient, ModelError
from .sash_client import SashClient

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
VENDOR_CLIENT = os.path.join(ROOT, "vendor", "lumine2-client", "client")
PROMPT_DIR = os.path.join(VENDOR_CLIENT, "prompts")
if VENDOR_CLIENT not in sys.path:
    sys.path.insert(0, VENDOR_CLIENT)

from lumine2_client.env.windows_input import (  # noqa: E402
    move_mouse, scroll, set_key, set_mouse_button,
)

# 协议里鼠标键是 LB/RB/MB，规范化为 LMB/RMB/MMB；注入层必须走 set_mouse_button。
# 之前统一走 set_key 会被 KEYBOARD_MAPPING 静默拒绝 → 点击从未真正发出。
_MOUSE_BUTTONS = {"lmb": "left", "rmb": "right", "mmb": "middle"}
from lumine2_client.model.action_protocol import (  # noqa: E402
    NUM_CHUNK,
    _mouse_components,
    _mouse_slices,
    empty_action_batch,
    parse_keyboard,
    parse_output,
)

STOP_SEQUENCES = ["<|im_end|>"]


def _summary(actions) -> str:
    """Every key held during the step, in press order, deduplicated."""
    if not actions:
        return ""
    seen: list[str] = []
    for _, keys in actions:
        for key in keys:
            if key not in seen:
                seen.append(key)
    return " ".join(seen)   # keep <|action_end|> in the text; we trim on it

VK_F12 = 0x7B
VK_CONTROL = 0x11


def load_prompts(instruction: str, episodes: int, extra: str = "") -> str:
    with open(os.path.join(PROMPT_DIR, "games", "genshin_impact_cn.txt"), encoding="utf-8") as fh:
        game = fh.read().strip()
    with open(os.path.join(PROMPT_DIR, "modes", "reasoning.txt"), encoding="utf-8") as fh:
        mode = fh.read().strip()
    mode = mode.replace("<instruction>", instruction).replace("<history_rounds>", str(episodes))
    prompt = game + "\n\n" + mode
    if extra.strip():
        prompt += "\n\n" + extra.strip()
    return prompt


def first_action_block(text: str) -> str:
    """Keep everything up to and including the first complete action block.

    The model is trained to emit exactly one action per step, but a plain
    generate() loop happily continues past ``<|im_end|>`` and repeats the block.
    """
    start = text.find("<|action_start|>")
    if start < 0:
        return text
    end = text.find("<|action_end|>", start)
    if end < 0:
        return text
    return text[: end + len("<|action_end|>")]


DEFAULT_STREAM_SAFE_KEYS = ("W", "A", "S", "D", "Space", "Shift", "Ctrl")

ACTION_START = "<|action_start|>"
ACTION_SEP = "<|action_sep|>"
ACTION_END = "<|action_end|>"
_ABORT = object()


# 互相抵消的按键对：同时按住等于没有方向输入。
# 实测模型会用「长按 a d」伪装成活跃（733 步 / 155 s），画面纹丝不动，
# 单纯检查「有没有按键」抓不到这种坍缩。
_CANCEL_PAIRS = (("w", "s"), ("a", "d"))

# 最近一次思考里出现这些词，说明大概率停在全屏界面上 —— 此时破局只能用 Esc。
_UI_HINTS = ("地图", "菜单", "界面", "背包", "藏宝图", "派蒙", "关闭按钮", "对话框")

# 思考的时效：小模型约每 120 步才 thinking 一次，若不做时效，一条陈旧思考
# 能在上百步里持续误判成「在界面里」。实测因此有 53% 的 esc 打在大世界，
# 反而把派蒙菜单打开，形成 1.2 s 一次的开/关震荡。
_UI_THOUGHT_TTL = 10

# 画面静止判据：坍缩形态会漂移（空动作 → A+D 抵消 → A+W 恒定对角跑），
# 只看「有没有输入」抓不全。但无论哪种形态，卡住的本质都是画面不再变化，
# 所以用降采样灰度帧差做进度信号：连续 stuck_after 步几乎没有变化 = 卡住。
# 阈值 1.2/255 是实测标定值：正常跑图帧差 5~30，贴墙/界面内 < 1。
_FRAME_THUMB = (64, 36)
_STUCK_DIFF = 1.2


def _is_noop(actions) -> bool:
    """True 表示这个动作块没有产生任何有效输入。

    除了「不按键 / 不动鼠标 / 不滚轮」，还把互相抵消的按键对（W+S、A+D）
    视为空输入 —— 它们同时按住时等效于没有方向。
    """
    keys: set[str] = set()
    for (dx, dy, wheel), slice_keys in actions:
        if dx or dy or wheel:
            return False
        keys.update(str(k).lower() for k in slice_keys)
    for first, second in _CANCEL_PAIRS:
        if first in keys and second in keys:
            keys.discard(first)
            keys.discard(second)
    return not keys


def _stream_safe_keys():
    """与服务端同名的安全键白名单（客户端侧的二次闸门）。

    真正决定"放不放"的是服务端（sash/stream_early.py）；这里只做纵深防御：
    万一服务端把白名单外的按键提前发了，客户端也不会在校验前按下它，而是
    等流结束（= 整轮 format guard 通过）再放行。
    """
    raw = os.environ.get("LUMINE2_STREAM_SAFE_KEYS")
    names = raw.replace(",", " ").split() if raw else list(DEFAULT_STREAM_SAFE_KEYS)
    if not names:
        return frozenset()
    try:
        return frozenset(parse_keyboard(" ".join(names)))
    except ValueError:
        return frozenset()


def _stream_actions_enabled() -> bool:
    """分段提前执行开关（默认开；LUMINE2_ACTION_STREAM=0 回到整块执行）。"""
    raw = os.environ.get("LUMINE2_ACTION_STREAM", "1").strip().lower()
    return raw not in ("0", "false", "no", "off")


class SegmentActionExecutor:
    """按段提前执行一个动作块：鼠标段先到先注入，按键段陆续到陆续按。

    协议里一个动作块是 ``<|action_start|>dx dy wheel<|action_sep|>keys ...``，
    鼠标三个整数在第一个分隔符处就完整了；SSE 增量到达后，后续每个按键段
    也在自己的分隔符处确定。本类把它们喂给一个执行线程，**片序、片内顺序、
    chunk_ms 时间片、结束不释放按键**全部与 ``Agent._execute`` 同源（共用
    ``_apply_slice``），差别只有时间轴起点：从"整块到手"提前到"鼠标段到手"。

    等价性契约（对照 ``_execute(parse_output(text), chunk_ms)``）：
      * 固定 NUM_CHUNK 个时间片，片间 ``stop_event.wait(chunk_ms)``；
      * 片内顺序：先按键差量，再 move_mouse，再 scroll；
      * 末片之后不释放按键（协议要求保持，释放会让 W 在循环频率上抖动）；
      * 按键段少于 NUM_CHUNK 时，其后各片按键为空但鼠标位移照常分摊，
        与 ``parse_output`` 的补齐规则一致。

    安全兜底：
      * 注入前解析失败 → 一个输入都不注入，``fallback`` 置真，调用方照旧
        整体执行；"解析失败回退到整体执行"的语义不变。
      * 注入后解析失败 → 停止剩余片，错误上抛给调用方（调用方执行空动作
        块，把按键释放回今天的状态）。
      * 滚轮总量不为 0 的步不提前执行：每片分到多少滚轮取决于最终按键段
        数，整块到手才算得出来，提前执行会改变时序分配，因此直接回退。
      * ``stop_event``（Ctrl+F12 急停）在任意等待点都能打断。
    """

    def __init__(self, apply_slice, chunk_ms: int, stop_event, safe_keys=None):
        self._apply = apply_slice
        self._safe_keys = safe_keys
        self._chunk_s = max(0.0, float(chunk_ms) / 1000.0)
        self._stop = stop_event
        self._abort = threading.Event()
        self._cv = threading.Condition()
        self._buf = ""
        self._cursor = 0
        self._state = "wait_start"   # wait_start -> mouse -> slices -> done/failed
        self._slices = []
        self._parts = []
        self._closed = False
        self.error = None
        self.fallback = False        # True = 未注入任何输入，调用方走整体执行
        self.thread = None
        self.started_at = 0.0

    # -- 生产者侧：读 SSE 的线程 ------------------------------------------
    def feed(self, delta: str) -> None:
        """喂入一段增量文本（SSE 的 delta.content）。"""
        if not delta:
            return
        with self._cv:
            if self._state in ("done", "failed"):
                return
            self._buf += delta
            self._advance()
            self._cv.notify_all()

    def close(self) -> None:
        """流结束：让等待中的执行线程知道不会再有新段。"""
        with self._cv:
            self._closed = True
            self._cv.notify_all()

    # -- 消费者侧 ----------------------------------------------------------
    @property
    def active(self) -> bool:
        """执行线程已启动：此后调用方不得再整体执行同一个动作块。"""
        return self.thread is not None

    def wait_done(self, timeout=None) -> None:
        if self.thread is not None and self.thread is not threading.current_thread():
            self.thread.join(timeout=timeout)

    def abort(self, timeout: float = 1.0) -> None:
        self._abort.set()
        with self._cv:
            self._cv.notify_all()
        self.wait_done(timeout)

    # -- 增量解析 ----------------------------------------------------------
    def _advance(self) -> None:
        while True:
            state = self._state
            if state == "wait_start":
                hit = self._buf.find(ACTION_START)
                if hit < 0:
                    return
                self._cursor = hit + len(ACTION_START)
                self._state = "mouse"
            elif state == "mouse":
                sep = self._buf.find(ACTION_SEP, self._cursor)
                if sep < 0:
                    return
                head = self._buf[self._cursor:sep]
                self._cursor = sep + len(ACTION_SEP)
                if not self._begin(head):
                    return
            elif state == "slices":
                sep = self._buf.find(ACTION_SEP, self._cursor)
                end = self._buf.find(ACTION_END, self._cursor)
                if sep >= 0 and (end < 0 or sep < end):
                    piece = self._buf[self._cursor:sep]
                    self._cursor = sep + len(ACTION_SEP)
                    if not self._push(piece):
                        return
                    continue
                if end < 0:
                    return
                piece = self._buf[self._cursor:end]
                self._cursor = end + len(ACTION_END)
                if not self._push(piece):
                    return
                self._state = "done"
                return
            else:
                return

    def _begin(self, head: str) -> bool:
        try:
            values = _mouse_components(head)
        except ValueError as exc:
            self._fail(f"mouse: {exc}")
            return False
        if values[2]:
            # 滚轮总量不为 0：每片分摊多少取决于最终按键段数，必须等整块。
            self.fallback = True
            self._state = "failed"
            return False
        self._parts = list(_mouse_slices(values, NUM_CHUNK))
        self._state = "slices"
        self.started_at = time.perf_counter()
        self.thread = threading.Thread(target=self._run, name="act-seg", daemon=True)
        self.thread.start()
        return True

    def _push(self, piece: str) -> bool:
        if len(self._slices) >= NUM_CHUNK:
            self._fail("too many keyboard slices")
            return False
        try:
            self._slices.append(parse_keyboard(piece))
        except ValueError as exc:
            self._fail(f"keys: {exc}")
            return False
        return True

    def _fail(self, message: str) -> None:
        self.error = message
        self._state = "failed"
        if self.thread is None:
            self.fallback = True    # 还没注入：安全回退到整体执行
        self._cv.notify_all()

    # -- 执行线程 ----------------------------------------------------------
    def _run(self) -> None:
        for index in range(NUM_CHUNK):
            if self._stop.is_set() or self._abort.is_set():
                return
            keys = self._await_slice(index)
            if keys is _ABORT:
                return
            dx, dy, wheel = self._parts[index]
            self._apply(dx, dy, wheel, keys)
            self._stop.wait(self._chunk_s)

    def _await_slice(self, index: int):
        with self._cv:
            while True:
                if self._stop.is_set() or self._abort.is_set() or self._state == "failed":
                    return _ABORT
                if index < len(self._slices):
                    keys = self._slices[index]
                    if (self._safe_keys is None or self._closed
                            or set(keys) <= self._safe_keys):
                        return keys
                    # 白名单外的按键在整轮校验（流结束）之前一律不按：服务端
                    # 本来就不该提前发，这里再拦一道，宁晚不误触。
                elif self._closed or self._state == "done":
                    return []   # 没有更多按键段：本片按键为空，位移照常
                self._cv.wait(0.05)


class _SashHistory(History):
    """sash 后端的 History 占位：上下文由服务端自管，客户端不喂帧。

    保留对象是为了覆盖层 server.py 的 /api/reset 协议不变：网页端点仍调
    history.reset()；sash 下额外把 reset 透传到服务端 /reset，按钮语义
    在两个后端保持一致。客户端不 commit，resets 恒为 0。
    """

    def __init__(self, *args, on_reset=None, **kwargs):
        super().__init__(*args, **kwargs)
        self._on_reset = on_reset

    def reset(self) -> None:
        super().reset()
        if self._on_reset is not None:
            self._on_reset()


class Agent:
    def __init__(self, cfg: Config, hub=None):
        self.cfg = cfg
        self.hub = hub
        self.capture = Capture(
            cfg.game.process,
            cfg.loop.obs_fps,
            jpeg_quality=cfg.capture.jpeg_quality,
            input_width=cfg.capture.input_width,
            overlay_fps=cfg.capture.overlay_fps,
            overlay_width=cfg.capture.overlay_width,
            backend=cfg.capture.backend,
            capture_hz=cfg.capture.capture_hz,
            overlay_offload=cfg.capture.overlay_offload,
        )
        # 双后端：llama = 客户端 History 拼上下文（现状，行为零变化）；
        # sash   = 官方 SASH 服务端自管上下文，此时 url 应指向 8000。
        self.backend = (cfg.model.backend or "llama").strip().lower()
        if self.backend not in ("llama", "sash"):
            raise ValueError(f"unknown model backend {cfg.model.backend!r}: use 'llama' or 'sash'")
        system_prompt = load_prompts(cfg.game.instruction, cfg.loop.episodes, cfg.game.extra_prompt)
        if self.backend == "sash":
            self.model = SashClient(
                cfg.model.url, cfg.model.name, cfg.game.instruction,
                max_tokens=cfg.model.max_tokens,
                timeout_s=cfg.model.timeout_s,
            )
            self.history = _SashHistory(
                system_prompt,
                max_frames=cfg.loop.history_frames,
                max_episodes=cfg.loop.episodes,
                on_reset=self._server_reset,
            )
        else:
            self.model = LlamaClient(
                cfg.model.url, cfg.model.name,
                max_tokens=cfg.model.max_tokens,
                timeout_s=cfg.model.timeout_s,
                temperature=cfg.model.temperature,
            )
            self.history = History(
                system_prompt,
                max_frames=cfg.loop.history_frames,
                max_episodes=cfg.loop.episodes,
            )
        self.stop_event = threading.Event()
        self.thread = None
        self.running = False
        self.paused = False

        self.step = 0
        self.started_at = 0.0
        self.active_keys: set[str] = set()
        self.mouse = [0, 0, 0]
        self.last_error = None
        self.steps_since_thought = 0
        self.noop_streak = 0
        self.stuck_streak = 0
        self.last_frame_diff = 0.0
        self._prev_thumb = None
        self._action_sig = None
        self.repeat_streak = 0
        self.repeat_hits = 0
        self.repeat_ineffective = 0
        self._last_repeat_sig = None
        self.nudge_count = 0
        self._nudge_flip = False
        self._last_thought = ""
        self.nudge_esc_count = 0
        self._thought_step = -1
        self._esc_since_thought = 0

        self.s_step = Sample()
        self.s_infer = Sample()
        self.s_capture = Sample()
        self.s_encode = Sample()
        self.s_tok = Sample()
        self._exec_thread: threading.Thread | None = None

    # -- lifecycle ---------------------------------------------------------
    def start(self) -> None:
        self.capture.start()
        if not self.running:
            self.running = True
            self.started_at = time.time()
            self.thread = threading.Thread(target=self._run, name="agent", daemon=True)
            self.thread.start()

    def stop(self) -> None:
        self.stop_event.set()
        if getattr(self, "_exec_thread", None) is not None:
            self._exec_thread.join(timeout=2.0)
        self.capture.stop()
        if self.thread:
            self.thread.join(timeout=3.0)
        self.running = False
        self._release_all()

    # -- publishing --------------------------------------------------------
    def _publish(self, payload: dict) -> None:
        if self.hub is not None:
            self.hub.publish(payload)

    def state(self) -> dict:
        return {
            "running": self.running,
            "backend": self.backend,
            "paused": self.paused,
            "step": self.step,
            "uptime_s": round(time.time() - self.started_at, 1) if self.started_at else 0.0,
            "p50_step_ms": self.s_step.snapshot()["p50"],
            "p50_infer_ms": self.s_infer.snapshot()["p50"],
            "tok_s": self.s_tok.snapshot()["p50"],
            "p50_capture_ms": self.s_capture.snapshot()["p50"],
            "p50_encode_ms": self.s_encode.snapshot()["p50"],
            "fps_obs": round(self.capture.fps_obs, 2),
            "noop_streak": self.noop_streak,
            "nudge_count": self.nudge_count,
            "nudge_esc_count": self.nudge_esc_count,
            "stuck_streak": self.stuck_streak,
            "last_frame_diff": round(self.last_frame_diff, 2),
            "repeat_streak": self.repeat_streak,
            "repeat_hits": self.repeat_hits,
            "repeat_ineffective": self.repeat_ineffective,
            # surface both: a missing frame is more useful than "not focused"
            "error": self.capture.error or self.last_error,
        }

    # -- input -------------------------------------------------------------
    def _release_all(self) -> None:
        if not self.cfg.input.enabled:
            self.active_keys.clear()
            return
        for key in list(self.active_keys):
            try:
                self._press(key, False)
            except Exception:
                pass
        self.active_keys.clear()

    def _press(self, key: str, down: bool) -> None:
        """按下一个键：鼠标键走 set_mouse_button，其余走 set_key。"""
        name = _MOUSE_BUTTONS.get(str(key).strip().lower())
        if name is not None:
            set_mouse_button(name, down)
        else:
            set_key(key, down)

    def _apply_keys(self, keys: list[str]) -> None:
        if not self.cfg.input.enabled:
            return
        desired = set(keys)
        for key in self.active_keys - desired:
            self._press(key, False)
        for key in desired - self.active_keys:
            self._press(key, True)
        self.active_keys = desired

    def _apply_slice(self, dx: int, dy: int, wheel: int, keys) -> None:
        """注入一片动作。整体执行与分段执行共用，保证语义同源。"""
        self._apply_keys(keys)
        if self.cfg.input.enabled:
            if dx or dy:
                move_mouse(int(dx), int(dy))
            if wheel:
                scroll(int(wheel))
        self.mouse = [int(dx), int(dy), int(wheel)]

    def _wait_settle(self, thread, settle_ms: float) -> float:
        """决定这一步在动作之后还要等多久，返回计入单步的执行耗时。

        settle_ms < 0 表示自动：一直等到动作真正执行完，再加 3ms 让最后一帧
        画面能反映动作结果。settle_ms >= 0 则沿用旧的固定等待。
        """
        if settle_ms < 0:
            started = time.perf_counter()
            thread.join(timeout=3.0)
            waited = (time.perf_counter() - started) * 1000.0
            self.stop_event.wait(0.003)
            return waited + 3.0
        self._settle(settle_ms)
        return settle_ms

    def _execute(self, actions, chunk_ms: int) -> None:
        for (dx, dy, wheel), keys in actions:
            if self.stop_event.is_set():
                break
            self._apply_slice(dx, dy, wheel, keys)
            # ActionTimer-style wait: sleep the slice, abortable.
            self.stop_event.wait(chunk_ms / 1000.0)
        # Do not release here: the last slice's keys stay held until the next
        # step's action says otherwise, which is how the protocol defines them.
        # Releasing every step would make W chatter at the loop rate.

    def _in_ui(self) -> bool:
        """用最近一次思考里的关键词判断当前是不是停在全屏界面上。

        实测：卡在地图界面时看门狗触发 74 次全是无效功（S 和转视角在界面里
        没有任何意义），白烧 8.5% 墙钟；界面里唯一有效的是 Esc。
        """
        text = self._last_thought
        if not text or self._thought_step < 0:
            return False
        if self.step - self._thought_step > _UI_THOUGHT_TTL:
            return False        # 思考过期：画面可能早就变了
        if self._esc_since_thought >= 1:
            return False        # 一条思考只允许一次 esc 破局，防开/关震荡
        return any(hint in text for hint in _UI_HINTS)

    def _nudge_batch(self, kind: str = "stuck", base=None):
        """破局动作：界面内按一次 Esc 退出；世界里后退 + 转视角。

        形态与 parse_output 的输出一致：NUM_CHUNK 个 ((dx, dy, wheel), keys)，
        片内顺序仍是先按键、再 move_mouse、再 scroll，与 _apply_slice 同源。
        """
        batch = []
        if self._in_ui():
            # 界面里只按一次 Esc —— 连按两次会把派蒙菜单打开，实测踩过。
            self.nudge_esc_count += 1
            self._esc_since_thought += 1
            for index in range(NUM_CHUNK):
                batch.append(((0, 0, 0), ["esc"] if index == 0 else []))
            return batch
        # 轻推无效时只加大转动幅度（纯视角，不产生位移），不后退。
        _mag = 60 + 60 * min(self.repeat_ineffective, 3)
        turn = _mag if self._nudge_flip else -_mag
        if kind == "repeat":
            # 轻量破局：只转视角，且**保留当前按键**。
            # 早先写成空按键，结果 _apply_keys([]) 把 W 松掉了 —— 每抖一次镜头
            # 白丢约 200 ms 行程（实测 45 次 ≈ 9 s）。这里沿用原动作的按键，
            # 只把第 0 片的位移换成转向。
            self._nudge_flip = not self._nudge_flip
            for index in range(NUM_CHUNK):
                keys = list(base[index][1]) if base is not None and index < len(base) else []
                if index == 0:
                    batch.append(((turn, -8, 0), keys))
                else:
                    batch.append(((0, 0, 0), keys))
            return batch
        turn = 18 if self._nudge_flip else -18
        self._nudge_flip = not self._nudge_flip
        for index in range(NUM_CHUNK):
            # NUM_CHUNK 是 6（ACTION_FPS//OBS_FPS），写死 8 会让 turn 分支永远
            # 不可达、转向能力丢失。最后一篇留给转向。
            if index < NUM_CHUNK - 1:
                # 必须小写：windows_input.set_key 走 KEYBOARD_MAPPING.get(key)
                # 精确匹配，大写 S 查不到会静默返回 False（实测已验证）。
                # 2 片只有 66 ms，角色几乎不动；5 片 = 165 ms 才有可见位移。
                batch.append(((0, 0, 0), ["s"]))
            else:
                batch.append(((turn, -6, 0), []))
        return batch

    def _settle(self, ms: float) -> None:
        """settle_ms 等待：等下一帧拍到动作生效再发请求（可被急停打断）。"""
        settle_end = time.perf_counter() + ms / 1000.0
        while time.perf_counter() < settle_end and not self.stop_event.is_set():
            time.sleep(0.005)

    # -- loop --------------------------------------------------------------
    def _chunk_ms(self) -> int:
        if self.cfg.loop.chunk_ms:
            return int(self.cfg.loop.chunk_ms)
        p50 = self.s_step.snapshot()["p50"] or 0.0
        target = p50 / 6.0 if p50 else self.cfg.loop.min_chunk_ms
        return int(max(self.cfg.loop.min_chunk_ms, min(self.cfg.loop.max_chunk_ms, target)))

    def _stop_requested(self) -> bool:
        user32 = win.user32
        ctrl = user32.GetAsyncKeyState(VK_CONTROL) & 0x8000
        f12 = user32.GetAsyncKeyState(VK_F12) & 0x8000
        return bool(ctrl and f12)

    def _seed_history(self) -> None:
        """Give the model a couple of turns of ordinary movement to build on."""
        count = max(0, int(self.cfg.loop.seed_turns))
        action = (self.cfg.loop.seed_action or "").strip()
        if not count or not action:
            return
        deadline = time.time() + 10.0
        frame = None
        while time.time() < deadline and frame is None:
            frame, _ts, _seq = self.capture.latest()
            if frame is None:
                time.sleep(0.2)
        if frame is None:
            return
        try:
            b64, _ = Capture.prepare(frame, self.cfg.capture.input_width,
                                     self.cfg.capture.jpeg_quality)
        except Exception:
            return
        before = self.history.resets
        for _ in range(count):
            self.history.commit(b64, action, "")
        # commit() may itself trip the overflow reset; re-prime until it sticks
        if self.history.resets != before:
            for _ in range(count):
                self.history.commit(b64, action, "")
        print(f"[seed] history primed with {count} turn(s)", flush=True)

    def _server_reset(self) -> None:
        """调 SASH 服务端 /reset（新 episode 开始 / 覆盖层 reset 按钮）。"""
        try:
            self.model.reset()
        except ModelError as exc:
            self.last_error = f"server reset: {exc}"

    def _run(self) -> None:
        if self.backend == "sash":
            # 新 episode 开始：清空服务端 KV/MTP/reasoning 历史；
            # llama 的 seed 策略不适用于服务端自管上下文的场景。
            self._server_reset()
        else:
            self._seed_history()
        last_seq = -1
        failures = 0
        while not self.stop_event.is_set():
            if self._stop_requested():
                self.last_error = "stopped by Ctrl+F12"
                self.stop_event.set()
                break
            if self.paused:
                if self.active_keys:
                    self._release_all()
                self.stop_event.wait(0.1)
                continue

            frame, ts, seq = self.capture.latest()
            if frame is None or seq == last_seq:
                self.stop_event.wait(0.02)
                continue
            last_seq = seq

            if self.cfg.game.require_focus and self.capture.hwnd:
                if not win.user32.IsWindow(self.capture.hwnd):
                    self.capture.hwnd = None       # process died; let capture re-resolve
                    self.last_error = f"window {self.cfg.game.process} gone"
                    self.stop_event.wait(0.3)
                    continue
                if not win.foreground_is(self.capture.hwnd):
                    self.last_error = "game window not focused"
                    self.stop_event.wait(0.2)
                    continue

            capture_ms = (time.monotonic() - ts) * 1000.0
            # 画面静止看门狗：降采样灰度帧差作为「有没有进展」的信号。
            # 覆盖「有输入但一动不动」的坍缩（长按 A+W 贴墙跑等）。~0.1 ms。
            if self.cfg.loop.stuck_nudge:
                _thumb = cv2.resize(cv2.cvtColor(frame, cv2.COLOR_BGR2GRAY),
                                    _FRAME_THUMB, interpolation=cv2.INTER_AREA)
                if self._prev_thumb is not None:
                    self.last_frame_diff = float(
                        cv2.absdiff(_thumb, self._prev_thumb).mean())
                    if self.last_frame_diff < _STUCK_DIFF:
                        self.stuck_streak += 1
                    else:
                        self.stuck_streak = 0
                self._prev_thumb = _thumb
            # 时间片只用上一步的 p50 估算，与本次解析无关，提前算好供分段执行用。
            chunk_ms = self._chunk_ms()
            segment = None
            try:
                if self.backend == "sash":
                    # 对齐官方 process_frame：stretch 到 1280x720、JPEG 质量 95；
                    # 请求只含 [system, 当前帧]，历史与思考通道由服务端自管。
                    # 宽度走配置（默认 896）：1280 会让图像 token 翻倍，prefill 从 ~75ms 升到 ~145ms
                    b64, encode_ms = Capture.prepare(
                        frame, self.cfg.capture.input_width,
                        self.cfg.capture.jpeg_quality, fit="stretch")
                    if _stream_actions_enabled():
                        # 流式 + 分段执行：鼠标段先到先动，按键段陆续到陆续按。
                        segment = SegmentActionExecutor(self._apply_slice, chunk_ms,
                                                       self.stop_event,
                                                       _stream_safe_keys())
                        try:
                            text, info = self.model.complete_stream(b64,
                                                                   on_delta=segment.feed)
                        finally:
                            segment.close()
                        if not segment.active:
                            segment = None      # 一个键鼠事件都没注入，走整体执行
                    else:
                        text, info = self.model.complete(b64)
                else:
                    b64, encode_ms = Capture.prepare(frame, self.cfg.capture.input_width,
                                                     self.cfg.capture.jpeg_quality)
                    messages = self.history.build(b64)
                    prefill = ("<|thought_start|>" if self.cfg.loop.prefill_thought
                               else None)
                    text, info = self.model.complete(messages, stop=STOP_SEQUENCES,
                                                     prefill=prefill)
                thought, actions = parse_output(first_action_block(text))
                if thought:
                    self._last_thought = thought
                    self._thought_step = self.step
                    # 新思考 = 新的判断依据，重新给一次 esc 破局额度。
                    self._esc_since_thought = 0
            except ModelError as exc:
                failures += 1
                self.last_error = str(exc)
                if segment is not None:
                    # 半截流：停掉已经启动的分段执行，并把这一轮提前按下的键松开，
                    # 不要在退避/重试期间还按着。
                    segment.abort()
                    segment = None
                    self._release_all()
                self._publish({"type": "step", "step": self.step, "error": str(exc),
                               "total_ms": capture_ms, "p50_step_ms": self.s_step.snapshot()["p50"]})
                self.stop_event.wait(min(2.0, 0.2 * failures))
                continue
            except ValueError as exc:          # malformed action block
                failures += 1
                self.last_error = f"parse: {exc}"
                text = ""
                thought = ""
                if segment is not None:
                    # 增量解析过了、整块校验没过（例如块尾还有杂字）：停掉分段
                    # 执行，交给下面的空动作块把按键释放回今天的状态。
                    segment.abort()
                    segment = None
                actions = empty_action_batch()
            else:
                failures = 0
                self.last_error = None

            resets_before = self.history.resets
            if self.backend == "sash":
                # 上下文由服务端自管（action 窗口滑动与 reasoning 压实都在
                # 服务端 cycle_reset 里完成），客户端 History 不喂帧。
                pass
            else:
                self.history.commit(b64, text, thought)
            if self.history.resets != resets_before:
                # the window rolled over: without a nudge the model falls back
                # to "do nothing" and then reinforces it from its own history
                # （sash 下不 commit，此分支只对 llama 触发；sash 的
                # overflow-reset 由服务端窗口滑动承担，这里留好接点。）
                if self.backend == "sash":
                    self._server_reset()
                else:
                    self._seed_history()
            # Let the previous action finish before the next one starts, then
            # play this one in the background so its ~200 ms of key holds overlap
            # the next request's prefill instead of idling the pipeline.
            if self._exec_thread is not None:
                self._exec_thread.join(timeout=3.0)
                self._exec_thread = None

            if segment is not None and segment.error:
                # 已注入之后才发现动作块非法：停掉剩余片，再按今天的错误路径
                # 执行一个空动作块（释放按键、不再移动），让最终状态与整块执行
                # 一致；已经按下的那几下键收不回来，这一点记在文档里。
                segment.abort()
                segment = None
                actions = empty_action_batch()

            # 空动作看门狗：模型判断"被卡住 → 等待"时会把空动作一直输出下去
            # （实测 362 步 / 72 s，任务距离全程不变）。提示词改不动这个策略，
            # 所以在客户端主动插一个破局动作。流式分段执行已经起跑时不介入。
            # 重复动作检测：动作块文本连续不变就是策略坍缩的直接证据，
            # 不依赖画面是否在动（本作的草木云会让画面一直动）。
            _sig = _summary(actions)
            if _sig == self._action_sig:
                self.repeat_streak += 1
            else:
                self.repeat_streak = 0
                self._action_sig = _sig

            if self.cfg.loop.noop_nudge:
                if _is_noop(actions):
                    self.noop_streak += 1
                else:
                    self.noop_streak = 0
                _noop_hit = self.noop_streak >= max(2, int(self.cfg.loop.noop_nudge_after))
                _stuck_hit = (self.cfg.loop.stuck_nudge
                              and self.stuck_streak >= max(4, int(self.cfg.loop.stuck_after)))
                _repeat_hit = (self.cfg.loop.repeat_nudge
                               and self.repeat_streak >= max(4, int(self.cfg.loop.repeat_after)))
                if _noop_hit or _stuck_hit or _repeat_hit:
                    # 空动作块在分段执行里也会起线程（解析到鼠标三元组就 start），
                    # 但它一个输入都没注入，所以这里可以安全地丢掉 segment、
                    # 改走整块执行路径。判据必须是「动作块是否为空」，
                    # 不能是 segment is None —— 流式下那是永远为假的。
                    if segment is not None:
                        # 空动作块一个输入都没注入；abort 让线程在下一个时间片退出
                        # 即可（每片 33 ms），不要 wait_done —— 白等满 6 片约 198 ms。
                        segment.abort(0.2)
                        segment = None
                    # 分级：真空/静止卡住 → 后退+转向（重）；只是动作重复 →
                    # 只转视角（轻）。后者可能在正常长跑时触发，不该把进度推回去。
                    _kind = "repeat" if (_repeat_hit and not (_noop_hit or _stuck_hit)) else "stuck"
                    if _kind == "repeat":
                        # 升级：连续几次 repeat 都没改变动作，说明轻推无效 → 换重档。
                        self.repeat_hits += 1
                        if self._last_repeat_sig is not None and _sig == self._last_repeat_sig:
                            self.repeat_ineffective += 1
                        else:
                            self.repeat_ineffective = 0
                        self._last_repeat_sig = _sig
                        # 不再把 repeat 升级成后退档。实测这样做是负反馈：
                        # 模型看到画面在后退，下一轮自己也开始输出 S，形成
                        # s+w 抵消对 —— 既被判成空输入，又让净推进从兜圈
                        # 恶化到 −154 m 并阵亡一次。
                        # 升级只加大纯视角转动幅度，绝不产生位移。
                    actions = self._nudge_batch(_kind, base=actions)
                    self.nudge_count += 1
                    self.repeat_streak = 0
                    self._action_sig = None
                    self.stuck_streak = 0
                    self.last_error = "noop nudge #%d after %d silent steps" % (
                        self.nudge_count, self.noop_streak)
                    self.noop_streak = 0

            overlap = bool(self.cfg.loop.overlap)
            settle_ms = float(self.cfg.loop.settle_ms)
            if segment is not None:
                # 分段执行在流式读取期间就起好了；这里只接管收尾与计时。
                self._exec_thread = segment.thread
                if overlap:
                    exec_ms = self._wait_settle(segment.thread, settle_ms)
                else:
                    segment.wait_done()
                    exec_ms = (time.perf_counter() - segment.started_at) * 1000.0
            elif overlap:
                self._exec_thread = threading.Thread(
                    target=self._execute, args=(actions, chunk_ms), name="act", daemon=True)
                self._exec_thread.start()
                exec_ms = self._wait_settle(self._exec_thread, settle_ms)
            else:
                started = time.perf_counter()
                self._execute(actions, chunk_ms)
                exec_ms = (time.perf_counter() - started) * 1000.0

            self.step += 1
            self.steps_since_thought = 0 if thought else self.steps_since_thought + 1
            total_ms = capture_ms + encode_ms + (info.get("latency_ms") or 0) + exec_ms

            self.s_step.add(total_ms)
            self.s_infer.add(info.get("latency_ms"))
            self.s_capture.add(capture_ms)
            self.s_encode.add(encode_ms)
            self.s_tok.add(info.get("tok_s"))

            self._publish({
                "type": "step",
                "step": self.step,
                "t_unix": time.time(),
                "mode": "thinking" if thought else "instant",
                "thought": thought,
                "action": _summary(actions),
                "mouse": self.mouse,
                "capture_ms": round(capture_ms, 1),
                "encode_ms": round(encode_ms, 1),
                "queue_ms": 0.0,
                "infer_ms": round(info.get("latency_ms") or 0.0, 1),
                "prefill_ms": round(info["prompt_ms"], 1) if info.get("prompt_ms") else None,
                "decode_ms": round(info["decode_ms"], 1) if info.get("decode_ms") else None,
                "tokens": info.get("output_tokens"),
                "prompt_tokens": info.get("prompt_tokens"),
                "tok_s": round(info["tok_s"], 1) if info.get("tok_s") else None,
                "total_ms": round(total_ms, 1),
                "chunk_ms": chunk_ms,
                "p50_step_ms": self.s_step.snapshot()["p50"],
                "p50_infer_ms": self.s_infer.snapshot()["p50"],
                "p95_step_ms": self.s_step.snapshot()["p95"],
                "steps": self.step,
                "uptime_s": round(time.time() - self.started_at, 1),
                "fps_obs": round(self.capture.fps_obs, 2),
                "vram_gb": None,
                "error": self.last_error,
            })
        self._release_all()
        self.running = False
