"""Game-window capture.

Two backends:

``wgc``  Windows Graphics Capture, per-window. Keeps working when another window
         (the overlay, a browser, OBS) covers the game, which is what makes a
         single-screen setup possible: the game stays focused and controlled
         while the overlay is drawn on top of it.
``mss``  GDI BitBlt of the window's screen rectangle. Cheaper to start and works
         on older Windows, but captures whatever is *on top* of the game.

``auto`` prefers WGC and falls back to mss.
"""

from __future__ import annotations

import base64
import os
import threading
import time

import cv2
import numpy as np

from . import win


def _env_int(name: str, default: int = 0) -> int:
    """Integer env var; empty or malformed value falls back to default."""
    raw = os.environ.get(name, "").strip()
    if not raw:
        return default
    try:
        return int(float(raw))
    except ValueError:
        return default


def _env_flag(name: str) -> bool:
    """Boolean env var; unset / 0 / false / no / off all mean False."""
    raw = os.environ.get(name, "").strip().lower()
    return raw not in ("", "0", "false", "no", "off")


class Capture:
    def __init__(self, process_name: str, obs_fps: int = 5, *, jpeg_quality: int = 82,
                 input_width: int = 1280, overlay_fps: int = 6, overlay_width: int = 960,
                 backend: str = "auto", capture_hz: int | None = None,
                 overlay_offload: bool = False):
        self.process_name = process_name
        self.obs_fps = obs_fps
        # obs_fps used to serve two unrelated purposes: the WGC
        # minimum_update_interval request AND the agent's idea of "one frame per
        # loop". WGC quantises that request against the source frame rate --
        # asking for 20 fps while the game presents at ~30 fps only delivers
        # ~17 fps, because every second present is skipped. Separate the two:
        # capture_hz is what we ask the backend for; the agent keeps sampling
        # whatever the newest frame happens to be.
        #   None/0 -> keep obs_fps (default behaviour, unchanged)
        #   int    -> ask for this rate (LUMINE2_CAPTURE_HZ overrides the arg)
        env_hz = _env_int("LUMINE2_CAPTURE_HZ")
        self.capture_hz = max(1, int(capture_hz or env_hz or obs_fps))
        self.capture_hz_override = bool(capture_hz or env_hz)
        # Resize + JPEG for the overlay costs ~7 ms; run inside the WGC callback
        # it keeps the frame buffer alive while the next present waits. Off by
        # default; LUMINE2_OVERLAY_OFFLOAD=1 moves it to a worker thread.
        self.overlay_offload = bool(overlay_offload or _env_flag("LUMINE2_OVERLAY_OFFLOAD"))
        self.jpeg_quality = jpeg_quality
        self.input_width = input_width
        self.overlay_fps = overlay_fps
        self.overlay_width = overlay_width
        self.backend = backend
        self.active_backend = "none"

        self.hwnd = None
        self.rect = (0, 0, 0, 0)
        self.frame = None            # newest native-resolution BGR frame
        self.frame_ts = 0.0
        self.frame_seq = 0
        self.overlay_jpeg = None
        self.overlay_seq = 0
        self.fps_obs = 0.0
        self.error = None

        self._lock = threading.Lock()
        self._stop = threading.Event()
        self._thread = None
        self._grab_times: list[float] = []
        self._last_overlay_seq = -1
        self._last_overlay_at = 0.0
        # overlay worker (only started when overlay_offload is on)
        self._ov_cv = threading.Condition()
        self._ov_pending: np.ndarray | None = None
        self._ov_stop = False
        self._ov_thread: threading.Thread | None = None

    # -- lifecycle ---------------------------------------------------------
    def start(self) -> "Capture":
        if self.overlay_offload and self._ov_thread is None:
            self._ov_thread = threading.Thread(target=self._overlay_loop,
                                               name="overlay", daemon=True)
            self._ov_thread.start()
        self._thread = threading.Thread(target=self._run, name="capture", daemon=True)
        self._thread.start()
        return self

    def stop(self) -> None:
        self._stop.set()
        with self._ov_cv:
            self._ov_stop = True
            self._ov_cv.notify()
        if self._thread:
            self._thread.join(timeout=3.0)
        if self._ov_thread is not None:
            self._ov_thread.join(timeout=2.0)
            self._ov_thread = None

    # -- public ------------------------------------------------------------
    def latest(self) -> tuple[np.ndarray | None, float, int]:
        with self._lock:
            return self.frame, self.frame_ts, self.frame_seq

    def overlay(self) -> tuple[str | None, int]:
        with self._lock:
            return self.overlay_jpeg, self.overlay_seq

    def attach(self, hwnd) -> None:
        self.hwnd = hwnd

    # -- frame intake ------------------------------------------------------
    def _store(self, frame: np.ndarray) -> None:
        now = time.monotonic()
        seq = self.frame_seq + 1
        with self._lock:
            self.frame = frame
            self.frame_ts = now
            self.frame_seq = seq
        self._grab_times.append(now)
        while self._grab_times and now - self._grab_times[0] > 2.0:
            self._grab_times.pop(0)
        if len(self._grab_times) > 2:
            self.fps_obs = (len(self._grab_times) - 1) / max(1e-3, now - self._grab_times[0])

    def _overlay_due(self) -> bool:
        """Decide whether this frame should be encoded for the overlay.

        The legacy path keeps the frame-count decimation it always had; once a
        capture rate override is set the decimation becomes time based, so that
        overlay_fps stays a rate instead of scaling with the frame rate.
        """
        if self.capture_hz_override:
            now = time.monotonic()
            if now - self._last_overlay_at < 1.0 / max(1, self.overlay_fps):
                return False
            self._last_overlay_at = now
            return True
        every = max(1, round(self.obs_fps / max(1, self.overlay_fps)))
        if self.frame_seq - self._last_overlay_seq < every:
            return False
        self._last_overlay_seq = self.frame_seq
        return True

    def _publish_overlay(self, frame: np.ndarray) -> None:
        if not self._overlay_due():
            return
        if self.overlay_offload:
            # hand the newest frame to the worker; a frame superseded before the
            # worker gets to it is dropped, the overlay only wants the latest one
            with self._ov_cv:
                self._ov_pending = frame
                self._ov_cv.notify()
            return
        self._emit_overlay(frame)

    def _emit_overlay(self, frame: np.ndarray) -> None:
        jpeg = self._encode(frame, self.overlay_width, 70)
        with self._lock:
            self.overlay_jpeg = jpeg
            self.overlay_seq += 1

    def _overlay_loop(self) -> None:
        while True:
            with self._ov_cv:
                while self._ov_pending is None and not self._ov_stop:
                    self._ov_cv.wait(0.2)
                if self._ov_pending is None:
                    return
                frame = self._ov_pending
                self._ov_pending = None
            try:
                self._emit_overlay(frame)
            except Exception as exc:                  # noqa: BLE001
                self.error = f"overlay encode: {exc}"

    @staticmethod
    def _encode(frame: np.ndarray, width: int, quality: int) -> str | None:
        h, w = frame.shape[:2]
        if w != width:
            frame = cv2.resize(frame, (width, max(1, round(h * width / w))),
                               interpolation=cv2.INTER_AREA)
        ok, buf = cv2.imencode(".jpg", frame, [int(cv2.IMWRITE_JPEG_QUALITY), quality])
        return base64.b64encode(buf.tobytes()).decode("ascii") if ok else None

    # -- backends ----------------------------------------------------------
    def _resolve_window(self) -> bool:
        if self.hwnd is None:
            hit = win.find_by_process(self.process_name)
            if not hit:
                return False
            self.hwnd = hit[0]
        if not self.hwnd or not win.user32.IsWindow(self.hwnd):
            self.hwnd = None
            return False
        return True

    def _run(self) -> None:
        if self.backend in ("auto", "wgc"):
            try:
                self._run_wgc()
                return
            except Exception as exc:                  # noqa: BLE001 - report and fall back
                self.error = f"WGC unavailable ({type(exc).__name__}: {exc}); using mss"
                self.hwnd = None
                if self.backend == "wgc":
                    return
        self._run_mss()

    def _run_wgc(self) -> None:
        from windows_capture import WindowsCapture

        while not self._stop.is_set() and not self._resolve_window():
            self.error = f"window {self.process_name} not ready"
            self._stop.wait(0.5)
        if self._stop.is_set():
            return

        capture = WindowsCapture(
            # 必须为 True：官方客户端用 cursor_capture=True。关掉后模型看不到鼠标指针，
            # 无从判断该往哪拖、按钮有没有点中，表现为盲目连点。
            cursor_capture=True,
            draw_border=False,
            window_hwnd=int(self.hwnd),
            minimum_update_interval=max(1, int(1000 / max(1, self.capture_hz))),
        )

        @capture.event
        def on_frame_arrived(frame, capture_control):   # noqa: ANN001
            try:
                bgr = frame.convert_to_bgr()
                self._store(np.asarray(bgr.frame_buffer).copy())
                self._publish_overlay(self.frame)
            except Exception as exc:                     # noqa: BLE001
                self.error = f"wgc frame: {exc}"

        @capture.event
        def on_closed():
            self.hwnd = None
            self.error = "wgc source closed"

        self.active_backend = "wgc"
        capture.start()          # blocks until the window closes
        self.active_backend = "none"

    def _run_mss(self) -> None:
        from mss import mss

        interval = 1.0 / max(1, self.capture_hz)
        self.active_backend = "mss"
        with mss() as sct:
            while not self._stop.is_set():
                started = time.perf_counter()
                if not self._resolve_window():
                    self.error = f"window {self.process_name} not ready"
                    self._stop.wait(0.5)
                    continue
                left, top, width, height = win.client_screen_rect(self.hwnd)
                if width <= 0 or height <= 0:
                    self.error = "window minimised"
                    self._stop.wait(0.3)
                    continue
                self.rect = (left, top, width, height)
                try:
                    raw = sct.grab({"left": left, "top": top, "width": width, "height": height})
                    frame = np.asarray(raw, dtype=np.uint8)[:, :, :3]
                except Exception as exc:                 # noqa: BLE001
                    self.error = f"grab failed: {exc}"
                    self.hwnd = None
                    self._stop.wait(0.2)
                    continue
                self.error = None
                self._store(frame)
                self._publish_overlay(frame)
                elapsed = time.perf_counter() - started
                self._stop.wait(max(0.0, interval - elapsed))
        self.active_backend = "none"

    @staticmethod
    def prepare(frame: np.ndarray, width: int = 1280, quality: int = 82,
                fit: str = "pad") -> tuple[str, float]:
        """Fit the frame to 16:9 and JPEG-encode it for the model.

        ``pad`` letterboxes a non-16:9 source so HUD positions are not distorted
        (a 3:2 window stretched to 16:9 shifts every UI element). ``stretch``
        reproduces the official client's plain resize.
        """
        started = time.perf_counter()
        target_h = 9 * width // 16
        src_h, src_w = frame.shape[:2]
        if fit == "pad" and src_w and abs(src_w / src_h - 16 / 9) > 0.02:
            scale = min(width / src_w, target_h / src_h)
            new_w, new_h = max(1, round(src_w * scale)), max(1, round(src_h * scale))
            resized = cv2.resize(frame, (new_w, new_h), interpolation=cv2.INTER_AREA)
            canvas = np.zeros((target_h, width, 3), dtype=np.uint8)
            top, left = (target_h - new_h) // 2, (width - new_w) // 2
            canvas[top:top + new_h, left:left + new_w] = resized
            resized = canvas
        else:
            resized = cv2.resize(frame, (width, target_h), interpolation=cv2.INTER_LINEAR)
        ok, buf = cv2.imencode(".jpg", resized, [int(cv2.IMWRITE_JPEG_QUALITY), quality])
        if not ok:
            raise RuntimeError("JPEG encode failed")
        b64 = base64.b64encode(buf.tobytes()).decode("ascii")
        return b64, (time.perf_counter() - started) * 1000.0
