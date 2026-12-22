"""Minimal client for any OpenAI-compatible /chat/completions endpoint."""

from __future__ import annotations

import json
import os
import time
import urllib.error
import urllib.request
from dataclasses import dataclass


class LLMError(RuntimeError):
    pass


@dataclass(frozen=True)
class Reply:
    text: str
    prompt_tokens: int
    completion_tokens: int
    latency_ms: float


class ChatClient:
    def __init__(self, model: str, base_url: str, api_key: str | None = None,
                 timeout: float = 60, retries: int = 3, backoff: float = 0.5):
        self.model = model
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key or os.environ.get("OPENAI_API_KEY", "")
        self.timeout, self.retries, self.backoff = timeout, retries, backoff

    def complete(self, messages: list[dict]) -> Reply:
        body = json.dumps({
            "model": self.model,
            "messages": messages,
            "response_format": {"type": "json_object"},
        }).encode()
        request = urllib.request.Request(
            self.base_url + "/chat/completions", data=body, method="POST",
            headers={"Content-Type": "application/json",
                     "Authorization": f"Bearer {self.api_key}"})
        started = time.perf_counter()
        for attempt in range(self.retries + 1):
            try:
                with urllib.request.urlopen(request, timeout=self.timeout) as response:
                    data = json.load(response)
                break
            except urllib.error.HTTPError as error:
                retryable = error.code == 429 or error.code >= 500
                if not retryable or attempt == self.retries:
                    raise LLMError(f"model endpoint returned {error.code}") from error
            except (urllib.error.URLError, TimeoutError) as error:
                if attempt == self.retries:
                    raise LLMError(f"model endpoint unreachable: {error}") from error
            time.sleep(self.backoff * 2 ** attempt)
        usage = data.get("usage") or {}
        try:
            text = data["choices"][0]["message"]["content"] or ""
        except (KeyError, IndexError, TypeError) as error:
            raise LLMError("model endpoint returned an unexpected body") from error
        return Reply(text, usage.get("prompt_tokens", 0), usage.get("completion_tokens", 0),
                     (time.perf_counter() - started) * 1000)
