"""统一的模型调用层，默认走 DeepSeek，也兼容本地 Ollama。

配置优先级：环境变量 > data/llm.env 文件。

    LLM_PROVIDER=deepseek|openai|ollama   默认 deepseek
    LLM_MODEL=deepseek-flash
    LLM_BASE_URL=https://api.deepseek.com
    LLM_API_KEY=sk-...
    LLM_MAX_TOKENS=1200

DeepSeek 的 JSON Output 有两个坑，这里都处理了：
1. prompt 里必须出现 json 字样并给出格式样例（见 notes_engine.SYSTEM）
2. 官方说明有概率返回空 content，必须重试兜底
"""

import json
import os
import time
import urllib.error
import urllib.request
from pathlib import Path

from . import config


def _load_env_file():
    path = config.DATA / "llm.env"
    if not path.exists():
        return
    for raw in path.read_text(encoding="utf-8").splitlines():
        line = raw.strip()
        if not line or line.startswith("#") or "=" not in line:
            continue
        key, value = line.split("=", 1)
        os.environ.setdefault(key.strip(), value.strip())


_load_env_file()

PROVIDER = os.environ.get("LLM_PROVIDER", "deepseek").strip().lower()
MODEL = os.environ.get("LLM_MODEL", "deepseek-flash")
# 归纳压缩用更强一点的模型，flash 容易无视条数上限
SUMMARY_MODEL = os.environ.get("LLM_SUMMARY_MODEL", "deepseek-chat")
BASE_URL = os.environ.get("LLM_BASE_URL", "https://api.deepseek.com").rstrip("/")
API_KEY = os.environ.get("LLM_API_KEY") or os.environ.get("DEEPSEEK_API_KEY", "")
MAX_TOKENS = int(os.environ.get("LLM_MAX_TOKENS", "3000"))
OLLAMA_BASE = os.environ.get("OLLAMA_BASE", "http://127.0.0.1:11434").rstrip("/")
# 转写专用模式：显式禁用模型调用
DISABLED = os.environ.get("LLM_DISABLED", "").strip().lower() in {"1", "true", "yes"}

_state = {"ok": None}


def available() -> bool:
    if DISABLED:
        return False
    if _state["ok"] is not None:
        return _state["ok"]
    if PROVIDER == "ollama":
        try:
            with urllib.request.urlopen(OLLAMA_BASE + "/api/tags", timeout=3) as r:
                _state["ok"] = r.status == 200
        except Exception:
            _state["ok"] = False
    else:
        _state["ok"] = bool(API_KEY)
    return _state["ok"]


def describe() -> str:
    if PROVIDER == "ollama":
        return f"ollama · {MODEL}"
    return f"{MODEL}"


def chat(
    system: str,
    user: str,
    timeout: float = 75,
    retries: int = 1,
    model: str = "",
) -> str:
    """返回模型文本。空内容或网络错误会重试，仍失败则返回空串。

    model 为空时用配置里的默认模型；归纳类任务可以指定更强的模型。
    """
    last_error = None
    for attempt in range(retries + 1):
        try:
            if PROVIDER == "ollama":
                out = _ollama_chat(system, user, timeout)
            else:
                out = _openai_chat(system, user, timeout, model or MODEL)
            if out and out.strip():
                return out.strip()
            last_error = "empty content"
        except Exception as exc:
            last_error = exc
        if attempt < retries:
            time.sleep(1.0)
    if last_error:
        raise RuntimeError(f"模型调用失败：{last_error}")
    return ""


def _messages(system: str, user: str):
    return [
        {"role": "system", "content": system},
        {"role": "user", "content": user},
    ]


def _ollama_chat(system: str, user: str, timeout: float) -> str:
    body = {
        "model": MODEL,
        "messages": _messages(system, user),
        "stream": False,
        "format": "json",
        "options": {"temperature": 0.2, "num_predict": MAX_TOKENS},
    }
    req = urllib.request.Request(
        OLLAMA_BASE + "/api/chat",
        data=json.dumps(body).encode("utf-8"),
        headers={"Content-Type": "application/json"},
    )
    with urllib.request.urlopen(req, timeout=timeout) as r:
        data = json.loads(r.read().decode("utf-8"))
    return data.get("message", {}).get("content", "")


def _openai_chat(system: str, user: str, timeout: float, model: str) -> str:
    body = {
        "model": model,
        "messages": _messages(system, user),
        "temperature": 0.2,
        "max_tokens": MAX_TOKENS,
        "response_format": {"type": "json_object"},
        "stream": False,
        # JSON 模式下思考链会挤占输出额度，导致空内容，这里显式关闭
        "thinking": {"type": "disabled"},
    }
    headers = {
        "Content-Type": "application/json",
        "Authorization": f"Bearer {API_KEY}",
    }
    req = urllib.request.Request(
        BASE_URL + "/chat/completions",
        data=json.dumps(body).encode("utf-8"),
        headers=headers,
    )
    with urllib.request.urlopen(req, timeout=timeout) as r:
        data = json.loads(r.read().decode("utf-8"))
    return data["choices"][0]["message"]["content"]
