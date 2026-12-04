"""Rolling context for llama-server.

Lumine 2 was trained against a server that owns the context (SASH: a short
sawtooth window of recent frames plus a sliding set of reasoning episodes). With
llama.cpp we own that policy on the client side, so this module rebuilds an
equivalent, size-bounded message list on every step:

    system      game prompt + mode prompt (never changes -> stable KV prefix)
    episode x N image + thought/action, oldest first   (only steps that thought)
    recent  x M image + action                         (sawtooth, cleared on think)
    current     the frame about to be acted on

Keeping the prefix byte-identical between steps is what lets llama-server reuse
the KV cache instead of re-prefilling every image.
"""

from __future__ import annotations

import threading
from dataclasses import dataclass


@dataclass
class Turn:
    image_b64: str
    text: str            # assistant reply as produced (action or thought+action)
    thought: str


class History:
    def __init__(self, system_prompt: str, *, max_frames: int = 4, max_episodes: int = 3,
                 overflow_reset: bool = True):
        self.system_prompt = system_prompt
        self.max_frames = max_frames
        self.max_episodes = max_episodes
        # A sliding window invalidates the KV prefix on every step: llama.cpp can
        # only reuse the *common* prefix, so dropping the oldest frame forces a
        # full re-prefill of every remaining image. Growing the window and then
        # clearing it wholesale costs one re-prefill every `max_frames` steps and
        # keeps the other steps to a single new image.
        self.overflow_reset = overflow_reset
        self.resets = 0
        self.recent: list[Turn] = []
        self.episodes: list[Turn] = []
        self._lock = threading.Lock()

    def reset(self) -> None:
        with self._lock:
            self.recent.clear()
            self.episodes.clear()

    def build(self, current_image_b64: str) -> list:
        with self._lock:
            episodes = list(self.episodes[-self.max_episodes:])
            recent = list(self.recent[-self.max_frames:])

        messages = [{"role": "system", "content": self.system_prompt}]
        for index, turn in enumerate(episodes, 1):
            messages.append({
                "role": "user",
                "content": [
                    {"type": "text", "text": f"[第 {index} 轮历史思考，仅供参考]"},
                    LlamaImage(turn.image_b64),
                ],
            })
            messages.append({"role": "assistant", "content": turn.text})
        for turn in recent:
            messages.append({"role": "user", "content": [LlamaImage(turn.image_b64)]})
            messages.append({"role": "assistant", "content": turn.text})
        messages.append({"role": "user", "content": [LlamaImage(current_image_b64)]})
        return messages

    def commit(self, image_b64: str, reply: str, thought: str) -> None:
        """Record a completed step, mirroring SASH's sawtooth reset on a thought."""
        with self._lock:
            turn = Turn(image_b64, reply, thought)
            if thought:
                self.episodes.append(turn)
                self.recent.clear()
            else:
                self.recent.append(turn)
            if len(self.episodes) > self.max_episodes:
                del self.episodes[: len(self.episodes) - self.max_episodes]
            if self.overflow_reset:
                if len(self.recent) >= max(1, self.max_frames):
                    self.recent.clear()
                    self.resets += 1
            elif len(self.recent) > self.max_frames:
                del self.recent[: len(self.recent) - self.max_frames]


def LlamaImage(b64: str) -> dict:  # noqa: N802 - reads like a message part constructor
    return {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64}"}}
