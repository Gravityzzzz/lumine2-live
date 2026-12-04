"""Thin OpenAI-compatible client for llama-server with vision input."""

from __future__ import annotations

import json
import time
import uuid

import requests


class ModelError(RuntimeError):
    pass


def _strip_think_scaffold(text: str) -> str:
    """Drop the empty <think> block the template wraps a continued turn in.

    Without this the scaffold would be written back into the history and the
    next render would nest another one.
    """
    if not text.startswith("<think>"):
        return text
    end = text.find("</think>")
    if end < 0:
        return text
    return text[end + len("</think>"):].lstrip("\n")


class LlamaClient:
    def __init__(self, url: str, model: str, *, max_tokens: int = 192,
                 timeout_s: float = 25.0, temperature: float = 0.0):
        self.base = url.rstrip("/")
        self.model = model
        self.max_tokens = max_tokens
        self.timeout_s = timeout_s
        self.temperature = temperature
        self.session = requests.Session()
        self.session.trust_env = False        # the local server must not go through a proxy
        self.last_timings: dict = {}

    def health(self) -> dict:
        resp = self.session.get(f"{self.base}/health", timeout=3)
        resp.raise_for_status()
        return resp.json()

    def props(self) -> dict:
        resp = self.session.get(f"{self.base}/props", timeout=5)
        resp.raise_for_status()
        return resp.json()

    def complete(self, messages: list, *, max_tokens: int | None = None,
                 stop: list[str] | None = None,
                 prefill: str | None = None) -> tuple[str, dict]:
        """Run one completion.

        prefill continues a partly written assistant turn, which is the only way
        to put the model into a specific output channel. Lumine2 answers the pure
        no-op on almost every frame unless it is pushed into its thinking channel
        first, which the official server does server-side. llama.cpp only honours
        it when add_generation_prompt is cleared *inside* chat_template_kwargs;
        passing continue_final_message on its own is rejected as contradictory.
        """
        messages = list(messages)
        template_kwargs = {"enable_thinking": False}
        if prefill:
            messages.append({"role": "assistant", "content": prefill})
            template_kwargs["add_generation_prompt"] = False
            template_kwargs["continue_final_message"] = True
        payload = {
            "model": self.model,
            "messages": messages,
            "max_tokens": max_tokens or self.max_tokens,
            "temperature": self.temperature,
            "top_p": 1.0,
            "stream": False,
            "cache_prompt": True,
            "id_slot": 0,
            "chat_template_kwargs": template_kwargs,
        }
        if stop:
            payload["stop"] = stop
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
        if prefill:
            text = _strip_think_scaffold(text)
        usage = data.get("usage") or {}
        timings = data.get("timings") or {}
        info = {
            "text": text,
            "latency_ms": elapsed_ms,
            "prompt_tokens": usage.get("prompt_tokens") or timings.get("prompt_n"),
            "output_tokens": usage.get("completion_tokens") or timings.get("predicted_n"),
            "prompt_ms": timings.get("prompt_ms"),
            "decode_ms": timings.get("predicted_ms"),
            "tok_s": (timings.get("predicted_per_second")
                      or (1000.0 * timings["predicted_n"] / timings["predicted_ms"]
                          if timings.get("predicted_ms") else None)),
            "finish_reason": choices[0].get("finish_reason"),
        }
        self.last_timings = info
        return text, info

    @staticmethod
    def image_part(b64: str) -> dict:
        return {"type": "image_url", "image_url": {"url": f"data:image/jpeg;base64,{b64}"}}

    @staticmethod
    def new_request_id() -> str:
        return uuid.uuid4().hex[:8]
