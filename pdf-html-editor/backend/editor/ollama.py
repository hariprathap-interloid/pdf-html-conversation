"""Client for a local Ollama server (native /api/chat, streaming).

Measured constraints of the LAN model PC (see ../../docs/model-pc-report.md):
  * thinking must be OFF ("think": false) -- with it on, tiny answers take ~50 s or never come
  * context is 8,192 tokens for prompt + output; an over-long prompt is cut silently FROM THE START,
    so callers check the size first and repeat the instructions at the end
  * output is 5-8 tokens/s on CPU; one request at a time
The client streams so the UI can show progress, reports done_reason ("stop" / "length"), and can be
cancelled: closing the stream stops the request.
"""
from __future__ import annotations

import json
import threading
import time
from dataclasses import dataclass, field
from typing import Callable

import httpx

DEFAULT_URL = "http://192.168.1.28:11434"
DEFAULT_MODEL = "qwen3:8b"
CONTEXT = 8192
CHARS_PER_TOKEN = 2.2  # compact layout text; re-measured in CLAUDE.md


class ModelError(Exception):
    """The model server can't be reached or answered with an error."""


class Cancelled(Exception):
    pass


@dataclass
class ChatResult:
    text: str
    done_reason: str = ""
    prompt_tokens: int = 0
    output_tokens: int = 0
    seconds: float = 0.0
    load_seconds: float = 0.0

    @property
    def truncated(self) -> bool:
        return self.done_reason == "length"


@dataclass
class ModelSettings:
    url: str = DEFAULT_URL
    model: str = DEFAULT_MODEL
    num_ctx: int = CONTEXT
    temperature: float = 0.1

    def base(self) -> str:
        u = self.url.strip().rstrip("/")
        if u.endswith("/v1"):
            u = u[:-3]
        if not u.startswith(("http://", "https://")):
            u = "http://" + u
        return u


def estimate_tokens(text: str) -> int:
    return int(len(text) / CHARS_PER_TOKEN) + 8


# one model, one request at a time, for every job in this process
MODEL_LOCK = threading.Lock()


def list_models(settings: ModelSettings, timeout: float = 5) -> list[str]:
    try:
        r = httpx.get(settings.base() + "/api/tags", timeout=timeout)
        r.raise_for_status()
        return [m["name"] for m in r.json().get("models", [])]
    except (httpx.HTTPError, ValueError, KeyError) as e:
        raise ModelError(f"cannot reach the model server at {settings.base()} ({type(e).__name__}: {e})") from None


KEEP_ALIVE = "30m"   # a user reviewing a result must not pay a model reload (10-15 s) on every repair round


def chat(settings: ModelSettings, system: str, user: str, *, max_output: int,
         on_token: Callable[[int, str], None] | None = None,
         cancelled: Callable[[], bool] | None = None, timeout: float = 900,
         model: str | None = None, images: list[str] | None = None) -> ChatResult:
    """One streaming chat call. on_token(count, text_so_far) is called as output arrives.
    model overrides settings.model (design and vision models); images are base64 PNG/JPEG for a vision model."""
    msg_user: dict = {"role": "user", "content": user}
    if images:
        msg_user["images"] = list(images)
    body = {
        "model": model or settings.model,
        "messages": [{"role": "system", "content": system}, msg_user],
        "stream": True,
        "think": False,
        "keep_alive": KEEP_ALIVE,
        "options": {"num_ctx": settings.num_ctx, "num_predict": max_output, "temperature": settings.temperature},
    }
    t0 = time.perf_counter()
    parts: list[str] = []
    n = 0
    with MODEL_LOCK:
        try:
            with httpx.stream("POST", settings.base() + "/api/chat", json=body,
                              timeout=httpx.Timeout(timeout, connect=10)) as r:
                if r.status_code != 200:
                    r.read()
                    raise ModelError(f"model server answered {r.status_code}: {r.text[:300]}")
                for line in r.iter_lines():
                    if cancelled and cancelled():
                        raise Cancelled()
                    if not line.strip():
                        continue
                    try:
                        msg = json.loads(line)
                    except ValueError:
                        continue
                    if msg.get("error"):
                        raise ModelError(str(msg["error"])[:300])
                    chunk = (msg.get("message") or {}).get("content") or ""
                    if chunk:
                        parts.append(chunk)
                        n += 1
                        if on_token:
                            on_token(n, "".join(parts))
                    if msg.get("done"):
                        return ChatResult(
                            text="".join(parts), done_reason=msg.get("done_reason", ""),
                            prompt_tokens=int(msg.get("prompt_eval_count") or 0),
                            output_tokens=int(msg.get("eval_count") or n),
                            seconds=round(time.perf_counter() - t0, 1),
                            load_seconds=round((msg.get("load_duration") or 0) / 1e9, 1))
        except httpx.HTTPError as e:
            raise ModelError(f"model request failed ({type(e).__name__}: {e})") from None
    return ChatResult(text="".join(parts), done_reason="incomplete", output_tokens=n,
                      seconds=round(time.perf_counter() - t0, 1))
