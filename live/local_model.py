"""In-process bf16 inference backend.

Mirrors the interface of ``live.model.LlamaClient`` (``complete(messages)`` ->
``(text, info)``) but runs the HuggingFace checkpoint on the local GPU with a
hand-rolled greedy loop, so prefill and decode are timed separately for the
overlay instead of being guessed from an HTTP round-trip.
"""

from __future__ import annotations

import base64
import io
import time

import torch
from PIL import Image


def _decode_image(data_url: str) -> Image.Image:
    payload = data_url.split(",", 1)[1] if data_url.startswith("data:") else data_url
    return Image.open(io.BytesIO(base64.b64decode(payload))).convert("RGB")


class LocalModel:
    def __init__(self, model_dir: str = r"D:/ai/models/Lumine2-bf16", *,
                 max_new_tokens: int = 96, use_kernels: bool = False,
                 trust_remote_code: bool = False, dtype=torch.bfloat16):
        from transformers import AutoProcessor, AutoModelForImageTextToText

        self.max_new_tokens = max_new_tokens
        self.processor = AutoProcessor.from_pretrained(model_dir)
        t0 = time.perf_counter()
        self.model = AutoModelForImageTextToText.from_pretrained(
            model_dir, dtype=dtype, device_map="cuda", attn_implementation="sdpa",
            use_kernels=use_kernels, trust_remote_code=trust_remote_code)
        self.model.eval()
        self.load_s = time.perf_counter() - t0
        self.stop_ids = self._special_ids(["<|im_end|>", "<|action_end|>"])
        self.eos_id = self.stop_ids[0] if self.stop_ids else None

    def _special_ids(self, tokens: list[str]) -> list[int]:
        ids = []
        for token in tokens:
            out = self.processor.tokenizer(token, add_special_tokens=False)["input_ids"]
            if out:
                ids.append(out[0])
        return ids

    # -- message conversion ------------------------------------------------
    def _to_chat(self, messages: list) -> list:
        chat = []
        for message in messages:
            content = message.get("content")
            if isinstance(content, str):
                chat.append({"role": message["role"], "content": [{"type": "text", "text": content}]})
                continue
            parts = []
            for part in content or []:
                if part.get("type") == "image_url":
                    url = part["image_url"]
                    url = url.get("url") if isinstance(url, dict) else url
                    parts.append({"type": "image", "image": _decode_image(url)})
                else:
                    parts.append({"type": "text", "text": part.get("text", "")})
            chat.append({"role": message["role"], "content": parts})
        return chat

    # -- inference ---------------------------------------------------------
    @torch.no_grad()
    def complete(self, messages: list, *, max_tokens: int | None = None) -> tuple[str, dict]:
        limit = max_tokens or self.max_new_tokens
        chat = self._to_chat(messages)
        inputs = self.processor.apply_chat_template(
            chat, add_generation_prompt=True, tokenize=True,
            return_dict=True, return_tensors="pt").to("cuda")
        prompt_len = int(inputs["input_ids"].shape[1])

        started = time.perf_counter()
        out = self.model(**inputs, use_cache=True)
        prefill_ms = (time.perf_counter() - started) * 1000.0
        past = out.past_key_values
        logits = out.logits[:, -1, :]

        generated: list[int] = []
        decode_started = time.perf_counter()
        for _ in range(limit):
            next_id = int(torch.argmax(logits, dim=-1).item())
            generated.append(next_id)
            if self.eos_id is not None and next_id in self.stop_ids:
                break
            step = self.model(
                input_ids=torch.tensor([[next_id]], device="cuda"),
                past_key_values=past, use_cache=True, attention_mask=None)
            past = step.past_key_values
            logits = step.logits[:, -1, :]
        decode_ms = (time.perf_counter() - decode_started) * 1000.0

        text = self.processor.tokenizer.decode(generated, skip_special_tokens=False)
        content = [t for t in generated if t not in self.stop_ids]
        tok_s = (len(content) / (decode_ms / 1000.0)) if decode_ms > 0 and content else None
        info = {
            "latency_ms": prefill_ms + decode_ms,
            "prompt_tokens": prompt_len,
            "output_tokens": len(content),
            "prompt_ms": round(prefill_ms, 1),
            "decode_ms": round(decode_ms, 1),
            "tok_s": round(tok_s, 1) if tok_s else None,
            "finish_reason": "stop" if generated and generated[-1] in self.stop_ids else "length",
        }
        return text, info

    def state(self) -> dict:
        return {
            "load_s": round(self.load_s, 1),
            "vram_gb": round(torch.cuda.memory_allocated() / 1e9, 1),
        }
