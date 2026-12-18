from __future__ import annotations

import asyncio
import json
import time
import uuid
from collections.abc import AsyncIterator
from typing import Any

from app.providers.base import Provider, ProviderError, ProviderResult
from app.tokens import estimate_prompt_tokens, estimate_tokens


class MockProvider(Provider):
    def __init__(self, name: str, fail_with: int | None = None, latency_ms: int = 40) -> None:
        self.name = name
        self.fail_with = fail_with
        self.latency_ms = latency_ms
        self.calls = 0

    async def health(self) -> bool:
        return self.fail_with is None

    def _maybe_fail(self) -> None:
        self.calls += 1
        if self.fail_with:
            raise ProviderError(
                f"{self.name} mock failure {self.fail_with}",
                provider=self.name,
                status_code=self.fail_with,
                retryable=self.fail_with >= 500 or self.fail_with == 429,
                kind="http",
            )

    def _reply_text(self, payload: dict[str, Any]) -> str:
        messages = payload.get("messages") or []
        last = ""
        for message in reversed(messages):
            if message.get("role") == "user":
                content = message.get("content") or ""
                last = content if isinstance(content, str) else str(content)
                break
        snippet = last.strip().replace("\n", " ")[:180] or "hello"
        return f"[{self.name}:{payload.get('model')}] {snippet}"

    async def complete(self, payload: dict[str, Any], timeout: float) -> ProviderResult:
        await asyncio.sleep(self.latency_ms / 1000)
        self._maybe_fail()
        text = self._reply_text(payload)
        prompt_tokens = estimate_prompt_tokens(payload.get("messages") or [])
        completion_tokens = estimate_tokens(text)
        body = {
            "id": f"chatcmpl-mock-{uuid.uuid4().hex[:16]}",
            "object": "chat.completion",
            "created": int(time.time()),
            "model": payload.get("model"),
            "choices": [
                {
                    "index": 0,
                    "message": {"role": "assistant", "content": text},
                    "finish_reason": "stop",
                }
            ],
            "usage": {
                "prompt_tokens": prompt_tokens,
                "completion_tokens": completion_tokens,
                "total_tokens": prompt_tokens + completion_tokens,
            },
        }
        return ProviderResult(
            provider=self.name,
            model=str(payload.get("model")),
            body=body,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
        )

    async def stream(self, payload: dict[str, Any], timeout: float) -> AsyncIterator[bytes]:
        await asyncio.sleep(self.latency_ms / 1000)
        self._maybe_fail()
        text = self._reply_text(payload)
        completion_id = f"chatcmpl-mock-{uuid.uuid4().hex[:16]}"
        created = int(time.time())
        model = payload.get("model")
        first = {
            "id": completion_id,
            "object": "chat.completion.chunk",
            "created": created,
            "model": model,
            "choices": [{"index": 0, "delta": {"role": "assistant"}, "finish_reason": None}],
        }
        yield f"data: {json.dumps(first)}\n\n".encode()
        for word in text.split(" "):
            chunk = {
                "id": completion_id,
                "object": "chat.completion.chunk",
                "created": created,
                "model": model,
                "choices": [
                    {"index": 0, "delta": {"content": word + " "}, "finish_reason": None}
                ],
            }
            yield f"data: {json.dumps(chunk)}\n\n".encode()
            await asyncio.sleep(0.01)
        last = {
            "id": completion_id,
            "object": "chat.completion.chunk",
            "created": created,
            "model": model,
            "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}],
        }
        yield f"data: {json.dumps(last)}\n\n".encode()
        yield b"data: [DONE]\n\n"
