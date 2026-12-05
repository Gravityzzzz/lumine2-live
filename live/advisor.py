"""Answer the model's own questions with an external LLM.

The agent prints "[问] ..." inside its reasoning when it is genuinely stuck (see
agent.split_questions). This module turns that question into one short answer and
hands it back for injection on the next round, so the loop closes without a human.

Credentials are never copied into the repo. The key comes from, in order:

    1. LUMINE2_ADVISOR_KEY / DEEPSEEK_API_KEY / OPENAI_API_KEY  (env or advisor.env)
    2. DSH's own credential store, ~/.dsh/.credentials.yaml, refs: section
       (same keys this agent already runs on -- no second copy to maintain)

Endpoint defaults to DeepSeek. Override with LUMINE2_ADVISOR_BASE / OPENAI_API_BASE,
model with LUMINE2_ADVISOR_MODEL / OPENAI_MODEL (default deepseek-chat).
Set LUMINE2_ADVISOR=0 to switch the whole thing off.
"""

from __future__ import annotations

import json
import os
import threading
import urllib.request

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
ENV_FILE = os.path.join(ROOT, "advisor.env")
DSH_CREDENTIALS = os.path.expanduser(os.path.join("~", ".dsh", ".credentials.yaml"))

SYSTEM = (
    "你是原神玩家的副手。玩家现在由你给一条即时建议。"
    "只输出一个可执行的动作指令，不超过 40 字，不要解释、不要寒暄、不要列选项。"
)

JUDGE_SYSTEM = (
    "你在看一个原神 AI 玩家刚写下的内心独白，判断它是不是卡住或困惑了。"
    "严格输出两行：第一行只能是 STUCK 或 OK；"
    "第二行仅在 STUCK 时写一条不超过 40 字、能立刻执行的动作建议，否则留空。"
    "判断标准：反复失败、迷路、看不懂界面、目标不清、或者明显在瞎试，都算 STUCK。"
)

_lock = threading.Lock()
_env = None
_refs = None


def _read_env_file():
    out = {}
    try:
        with open(ENV_FILE, encoding="utf-8") as fh:
            for line in fh:
                line = line.strip()
                if not line or line.startswith("#") or "=" not in line:
                    continue
                k, v = line.split("=", 1)
                out[k.strip()] = v.strip().strip('"').strip("'")
    except FileNotFoundError:
        pass
    return out


def _read_dsh_refs():
    """Named API keys from DSH's own store (read-only).

    The file is a small flat YAML; only the refs: mapping matters here, so a full
    YAML parser would be overkill and one more dependency.
    """
    out = {}
    in_refs = False
    try:
        with open(DSH_CREDENTIALS, encoding="utf-8", errors="replace") as fh:
            for raw in fh:
                line = raw.rstrip("\n")
                if not line.strip() or line.lstrip().startswith("#"):
                    continue
                if not line[:1].isspace():
                    in_refs = line.strip() == "refs:"
                    continue
                if not in_refs:
                    continue
                key, _, val = line.strip().partition(":")
                val = val.strip().strip('"').strip("'")
                if key and val:
                    out[key.strip()] = val
    except OSError:
        return {}
    return out


def settings():
    """Resolved endpoint settings; credential file refreshed once per process."""
    global _env, _refs
    with _lock:
        if _env is None:
            _env = _read_env_file()
        if _refs is None:
            _refs = _read_dsh_refs()
        file_env, refs = _env, _refs

    def pick(*names, default=""):
        for n in names:
            v = file_env.get(n) or os.environ.get(n)
            if v:
                return v
        return default

    key, source = "", None
    for name in ("LUMINE2_ADVISOR_KEY", "DEEPSEEK_API_KEY", "OPENAI_API_KEY"):
        v = file_env.get(name) or os.environ.get(name)
        if v:
            key, source = v, name
            break
    if not key:
        preferred = [pick("LUMINE2_ADVISOR_KEY_REF", default="DEEPSEEK_API_KEY"),
                     "DS_API_KEY", "TOKENRHYTHM_API_KEY", "CODEX_API_KEY"]
        for name in preferred:
            if refs.get(name):
                key, source = refs[name], "dsh:" + name
                break

    return {
        "enabled": pick("LUMINE2_ADVISOR", default="1").lower() not in ("0", "false", "no", "off"),
        "key": key,
        "source": source,
        "base": pick("LUMINE2_ADVISOR_BASE", "DEEPSEEK_BASE_URL", "OPENAI_API_BASE",
                     default="https://api.deepseek.com/v1").rstrip("/"),
        "model": pick("LUMINE2_ADVISOR_MODEL", "DEEPSEEK_MODEL", "OPENAI_MODEL",
                      default="deepseek-chat"),
    }


def available():
    s = settings()
    return bool(s["enabled"] and s["key"])


def status():
    s = settings()
    return {
        "available": available(),
        "model": s["model"],
        "base": s["base"],
        "key_source": s["source"] if s["key"] else None,
    }


def _chat(system, user, max_tokens, temperature, timeout_s):
    """One chat completion, or None on any error. Never raises into the caller."""
    s = settings()
    if not (s["enabled"] and s["key"] and user):
        return None
    body = {
        "model": s["model"],
        "messages": [
            {"role": "system", "content": system},
            {"role": "user", "content": user},
        ],
        "max_tokens": max_tokens,
        "temperature": temperature,
        "stream": False,
    }
    req = urllib.request.Request(
        s["base"] + "/chat/completions",
        data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json",
                 "Authorization": "Bearer " + s["key"]},
        method="POST",
    )
    try:
        with urllib.request.urlopen(req, timeout=timeout_s) as resp:
            data = json.loads(resp.read().decode("utf-8"))
        return (data.get("choices") or [{}])[0].get("message", {}).get("content", "") or ""
    except Exception:
        return None


def ask(question, context="", timeout_s=15.0):
    """One short answer, or None when unavailable / on any error."""
    user = (context + "\n\n问题：" + question).strip() if context else "问题：" + question
    text = _chat(SYSTEM, user, 80, 0.4, timeout_s)
    if not text:
        return None
    return " ".join(text.split())[:80] or None

def review(thought, context="", timeout_s=15.0):
    """Judge one chunk of reasoning: is the character stuck?

    Returns {"stuck": bool, "advice": str} or None when unavailable. Callers
    must only act on the stuck flag -- an OK verdict means leave it alone,
    which is the common case.
    """
    user = (context + chr(10) + chr(10) + "独白：" + thought).strip() if context else "独白：" + thought
    text = _chat(JUDGE_SYSTEM, user, 70, 0.2, timeout_s)
    if text is None:
        return None
    lines = [ln.strip() for ln in text.splitlines() if ln.strip()]
    tag = lines[0].upper() if lines else ""
    advice = lines[1] if len(lines) > 1 else ""
    stuck = tag.startswith("STUCK")
    return {"stuck": stuck, "advice": (advice[:80] if stuck else ""), "raw": text[:120]}

