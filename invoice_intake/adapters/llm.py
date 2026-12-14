"""Minimal client for any OpenAI-compatible chat API (set LLM_BASE_URL and LLM_API_KEY).

- one process-wide concurrency limit (AI providers cap parallel requests per account)
- retries with backoff on 429 / 5xx / timeouts; 402 (wallet) fails fast
- every call is metered (tokens, latency, USD where the price is known)
"""

from __future__ import annotations

import os
import random
import re
import threading
import time
from dataclasses import dataclass

import httpx

from ..settings import Settings

# USD per 1M tokens (input, output), provider price list as of 2026-12. None = price not published.
PRICES: dict[str, tuple[float, float] | None] = {
    "openai/gpt-6-luna": (0.20, 0.80),
    "anthropic/claude-haiku-5.5": (0.20, 1.00),
    "zhipu/glm-5.3-flash": (0.30, 1.00),
    "minimax/minimax-m3": (0.60, 1.80),
    "moonshot/kimi-k2.7-code": (1.00, 2.00),
    "deepseek/deepseek-v4.1-flash": None,
    "muse/muse-ember": None,
}



_KEYLIKE = re.compile(r"\b(sk|pk|rk|key|tok)[-_][A-Za-z0-9._*\-]{3,}", re.IGNORECASE)
_BEARER = re.compile(r"Bearer\s+\S+", re.IGNORECASE)


def scrub_secrets(text: str) -> str:
    """Error text from the AI service is saved and shown in the app: never let the key (or part of it) through."""
    key = os.environ.get("LLM_API_KEY", "")
    out = str(text).replace(key, "[hidden]") if key else str(text)
    return _KEYLIKE.sub("[hidden]", _BEARER.sub("Bearer [hidden]", out))


class LLMError(RuntimeError):
    def __init__(self, message: str = ""):
        super().__init__(scrub_secrets(message))


@dataclass
class ChatResponse:
    content: str
    usage: dict


def _api_key() -> str:
    key = os.environ.get("LLM_API_KEY", "")
    if not key:
        raise LLMError("LLM_API_KEY is not set")
    return key


def cost_usd(model: str, tokens_in: int, tokens_out: int) -> float | None:
    price = PRICES.get(model)
    if not price:
        return None
    return (tokens_in * price[0] + tokens_out * price[1]) / 1_000_000


class GatewayClient:
    """The real AI client. Call it like a function: client(model, messages) -> ChatResponse.

    Build one per process (the concurrency limit is per instance). The API key is read from the
    environment at call time and never stored on the object or in Settings."""

    def __init__(self, settings: Settings):
        self.base_url = settings.llm_base_url
        self.max_attempts = settings.llm_max_attempts
        self._slots = threading.BoundedSemaphore(settings.llm_max_concurrency)
        self._http = httpx.Client(timeout=settings.llm_timeout_s)

    def __call__(self, model: str, messages: list[dict], max_tokens: int = 8000) -> ChatResponse:
        if not self.base_url:
            raise LLMError("LLM_BASE_URL is not set")
        body = {"model": model, "messages": messages, "temperature": 0, "max_tokens": max_tokens}
        headers = {"Authorization": f"Bearer {_api_key()}", "Content-Type": "application/json"}
        last_error = ""
        for attempt in range(1, self.max_attempts + 1):
            started = time.monotonic()
            try:
                with self._slots:
                    started = time.monotonic()
                    resp = self._http.post(f"{self.base_url}/chat/completions", json=body, headers=headers)
                latency = time.monotonic() - started
                if resp.status_code == 200:
                    return _parse_ok(model, resp.json(), latency, attempt)
                if resp.status_code == 402:
                    raise LLMError(f"402 payment required for {model} (AI account budget)")
                last_error = f"HTTP {resp.status_code}: {resp.text[:200]}"
                if resp.status_code not in (408, 409, 425, 429) and resp.status_code < 500:
                    raise LLMError(last_error)
            except (httpx.TimeoutException, httpx.TransportError) as exc:
                last_error = f"{type(exc).__name__}: {exc}"
            except LLMError as exc:
                if "402" in str(exc) or "HTTP 4" in str(exc):
                    raise
                last_error = str(exc)
            if attempt < self.max_attempts:
                time.sleep(min(60, 4 * 2 ** (attempt - 1)) + random.uniform(0, 2))
        raise LLMError(f"{model}: gave up after {self.max_attempts} attempts ({last_error})")


def _parse_ok(model: str, data: dict, latency: float, attempt: int) -> ChatResponse:
    if "error" in data:
        raise LLMError(f"provider error: {str(data['error'])[:200]}")
    content = data["choices"][0]["message"].get("content") or ""
    if not content.strip():
        raise LLMError("empty completion")
    usage = data.get("usage") or {}
    tokens_in = int(usage.get("prompt_tokens") or 0)
    tokens_out = int(usage.get("completion_tokens") or 0)
    return ChatResponse(content, {
        "model": model, "tokens_in": tokens_in, "tokens_out": tokens_out,
        "latency_s": round(latency, 2), "usd": cost_usd(model, tokens_in, tokens_out), "attempts": attempt,
    })
