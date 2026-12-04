#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""服务端"混合流式"放行器的离线单测（不需要 GPU / 模型 / 服务）。

被测对象是 sash/stream_early.py 的 EarlyActionReleaser：它只依赖 tokenizer 的
decode 回调，所以这里用一个假 tokenizer（id -> 文本片段）就能把分层规则、封口
条件、重试作废全部跑一遍。

    python tools/test_stream_early_server.py
"""
from __future__ import annotations

import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SERVER = os.path.join(ROOT, "vendor", "lumine2-ada-pr6", "server")
for path in (SERVER, ROOT):
    if path not in sys.path:
        sys.path.insert(0, path)

from sash.special_tokens import ACTION_END_ID, ACTION_START_ID          # noqa: E402
from sash.stream_early import EarlyActionReleaser, safe_keys_from_env   # noqa: E402

SEP_ID = 248079
FAILURES = []
CHECKS = [0]


def check(name, ok, detail=""):
    CHECKS[0] += 1
    if not ok:
        FAILURES.append(name)
        print(f"  [FAIL] {name} {detail}")
    return ok


class FakeTokenizer:
    """把 token id 还原成文本片段：给每段文本分配一个自增 id。"""

    def __init__(self):
        self.text = {
            ACTION_START_ID: "<|action_start|>",
            ACTION_END_ID: "<|action_end|>",
            SEP_ID: "<|action_sep|>",
        }
        self._next = 9000

    def token(self, text):
        if text == "<|action_start|>":
            return ACTION_START_ID
        if text == "<|action_end|>":
            return ACTION_END_ID
        if text == "<|action_sep|>":
            return SEP_ID
        self.text[self._next] = text
        self._next += 1
        return self._next - 1

    def decode(self, ids):
        return "".join(self.text[i] for i in ids)

    def stream(self, pieces):
        return [self.token(piece) for piece in pieces]


def run(pieces, safe_keys=None, feed_order=None):
    """喂一串片段，返回 (放行文本, 结尾补发文本, releaser)。"""
    tok = FakeTokenizer()
    ids = tok.stream(pieces)
    releaser = EarlyActionReleaser(tok.decode, SEP_ID,
                                   safe_keys if safe_keys is not None else frozenset())
    released = ""
    order = feed_order if feed_order is not None else list(range(len(ids)))
    for index in order:
        for chunk in releaser.feed(ids[index]):
            released += chunk
    reply = "".join(pieces)
    tail = releaser.finish(reply)
    return released, tail, releaser


BLOCK_HEAD = "<|action_start|>"


def main():
    # 1) 全零无操作块：鼠标放行后，空按键段一路放到底
    released, tail, rel = run([BLOCK_HEAD, "0 0 0", "<|action_sep|>",
                               "<|action_sep|>", "<|action_sep|>", "<|action_sep|>",
                               "<|action_sep|>", "<|action_sep|>", "<|action_end|>"])
    check("noop/mouse-released", released.endswith("<|action_sep|>"), repr(released[-40:]))
    check("noop/tail-is-end", tail == "<|action_end|>", repr(tail))
    check("noop/full-text-identical", released + tail ==
          "<|action_start|>0 0 0<|action_sep|><|action_sep|><|action_sep|>"
          "<|action_sep|><|action_sep|><|action_sep|><|action_end|>", repr(released + tail))
    print(f"  noop         放行 {len(released)} 字，封口={rel.sealed}")

    # 2) 安全键 W：随片放行
    released, tail, rel = run([BLOCK_HEAD, "-7 0 0", "<|action_sep|>",
                               " W", "<|action_sep|>", " W", "<|action_sep|>", "<|action_end|>"],
                              safe_keys=frozenset({"w"}))
    check("safe-keys/released", released.endswith(" W<|action_sep|>"), repr(released[-30:]))
    print(f"  safe-keys   放行 {len(released)} 字，封口={rel.sealed}")

    # 3) 不安全键 E：到它之前就封口，整段等校验
    released, tail, rel = run([BLOCK_HEAD, "0 0 0", "<|action_sep|>",
                               " W", "<|action_sep|>", " E", "<|action_sep|>", "<|action_end|>"],
                              safe_keys=frozenset({"w"}))
    check("unsafe/sealed", rel.sealed == "unsafe-key", str(rel.sealed))
    check("unsafe/no-e-leaked", "E" not in released, repr(released))
    check("unsafe/tail-completes", released + tail ==
          "<|action_start|>0 0 0<|action_sep|> W<|action_sep|> E<|action_sep|><|action_end|>",
          repr(released + tail))
    print(f"  unsafe-key   放行 {len(released)} 字，封口={rel.sealed}，补发 {len(tail)} 字")

    # 4) 同一片里 安全+不安全 混合：整片不放
    released, tail, rel = run([BLOCK_HEAD, "0 0 0", "<|action_sep|>", " W E", "<|action_sep|>",
                               "<|action_end|>"], safe_keys=frozenset({"w"}))
    check("mixed-slice/sealed", rel.sealed == "unsafe-key", str(rel.sealed))
    check("mixed-slice/no-keys", released == "<|action_start|>0 0 0<|action_sep|>", repr(released))
    print(f"  mixed-slice  放行到鼠标为止，封口={rel.sealed}")

    # 5) 鼠标按钮 LB/RB/MB 一律不放行
    for button in ("LB", "RB", "MB"):
        released, tail, rel = run([BLOCK_HEAD, "0 0 0", "<|action_sep|>", f" {button}",
                                   "<|action_sep|>", "<|action_end|>"],
                                  safe_keys=frozenset({"w", "a", "s", "d"}))
        check(f"button/{button}-sealed", rel.sealed == "unsafe-key", str(rel.sealed))

    # 6) 鼠标段畸形：一个字都不放
    released, tail, rel = run([BLOCK_HEAD, "1 2", "<|action_sep|>", " W", "<|action_end|>"],
                              safe_keys=frozenset({"w"}))
    check("bad-mouse/sealed", rel.sealed == "bad-mouse", str(rel.sealed))
    check("bad-mouse/nothing-released", released == "", repr(released))
    check("bad-mouse/tail-is-full", tail == "<|action_start|>1 2<|action_sep|> W<|action_end|>",
          repr(tail))

    # 7) 滚轮非零：整块等校验（客户端按片数均摊，提前放会改变分配）
    released, tail, rel = run([BLOCK_HEAD, "0 0 120", "<|action_sep|>", " W", "<|action_end|>"],
                              safe_keys=frozenset({"w"}))
    check("wheel/sealed", rel.sealed == "wheel", str(rel.sealed))
    check("wheel/nothing-released", released == "", repr(released))

    # 8) guard 重试：已放行的前缀作废，补发整段新回复
    tok = FakeTokenizer()
    rel = EarlyActionReleaser(tok.decode, SEP_ID, frozenset({"w"}))
    first = tok.stream([BLOCK_HEAD, "0 0 0", "<|action_sep|>", " W", "<|action_sep|>",
                        "<|action_end|>"])
    released = "".join("".join(rel.feed(i)) for i in first)
    rel.restart()
    second_pieces = ["<|thought_start|>", "换个走法", "<|thought_end|>", BLOCK_HEAD,
                     "0 0 0", "<|action_sep|>", " W", "<|action_sep|>", "<|action_end|>"]
    second = tok.stream(second_pieces)
    after = "".join("".join(rel.feed(i)) for i in second)
    tail = rel.finish("".join(second_pieces))
    check("retry/torn", rel.torn is True, str(rel.torn))
    check("retry/stops-releasing", after == "", repr(after))
    check("retry/tail-is-whole-new-reply", tail == "".join(second_pieces), repr(tail[:40]))
    check("retry/concatenation-is-invalid",
          (released + tail).count("<|action_start|>") == 2, "客户端应判非法")
    print(f"  retry        放行 {len(released)} 字后重试；拼接后 action_start 出现 2 次")

    # 9) 环境变量覆盖安全键集合
    os.environ["LUMINE2_STREAM_SAFE_KEYS"] = "W A"
    keys = safe_keys_from_env()
    check("env/safe-keys", keys == frozenset({"w", "a"}), str(sorted(keys)))
    os.environ["LUMINE2_STREAM_SAFE_KEYS"] = "W,Shift"
    check("env/comma", safe_keys_from_env() == frozenset({"w", "shift"}),
          str(sorted(safe_keys_from_env())))
    del os.environ["LUMINE2_STREAM_SAFE_KEYS"]
    check("env/default", safe_keys_from_env() ==
          frozenset({"w", "a", "s", "d", "space", "shift", "ctrl"}),
          str(sorted(safe_keys_from_env())))

    # 10) 不变量：放行文本永远是最终回复的前缀
    for pieces in (
        [BLOCK_HEAD, "0 0 0", "<|action_sep|>", " W", "<|action_end|>"],
        ["<|thought_start|>", "想一想", "<|thought_end|>", BLOCK_HEAD, "3 4 0",
         "<|action_sep|>", " Space", "<|action_sep|>", " Shift", "<|action_end|>"],
    ):
        released, tail, rel = run(pieces, safe_keys=frozenset({"w", "space", "shift"}))
        check("prefix-invariant", "".join(pieces).startswith(released), repr(released))

    print(f"\n检查 {CHECKS[0]} 项，失败 {len(FAILURES)} 项")
    return 0 if not FAILURES else 1


if __name__ == "__main__":
    raise SystemExit(main())
