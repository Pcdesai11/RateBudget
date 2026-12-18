from __future__ import annotations

import json
import time
import uuid
from collections.abc import AsyncIterator
from typing import Any

import httpx

from app.providers.base import Provider, ProviderError, ProviderResult, is_retryable_status
from app.tokens import estimate_prompt_tokens, estimate_tokens


def to_anthropic_payload(payload: dict[str, Any]) -> dict[str, Any]:
    system_parts: list[str] = []
    messages: list[dict[str, Any]] = []
    for message in payload.get("messages") or []:
        role = message.get("role")
        content = message.get("content", "")
        if role == "system":
            if isinstance(content, str):
                system_parts.append(content)
            continue
        mapped_role = "assistant" if role == "assistant" else "user"
        messages.append({"role": mapped_role, "content": content})
    body: dict[str, Any] = {
        "model": payload["model"],
        "messages": messages or [{"role": "user", "content": ""}],
        "max_tokens": int(payload.get("max_tokens") or payload.get("max_completion_tokens") or 1024),
        "stream": bool(payload.get("stream")),
    }
    if system_parts:
        body["system"] = "\n".join(system_parts)
    if payload.get("temperature") is not None:
        body["temperature"] = payload["temperature"]
    if payload.get("top_p") is not None:
        body["top_p"] = payload["top_p"]
    if payload.get("stop") is not None:
        stop = payload["stop"]
        body["stop_sequences"] = stop if isinstance(stop, list) else [stop]
    return body


def from_anthropic_response(data: dict[str, Any], requested_model: str) -> dict[str, Any]:
    text_parts: list[str] = []
    for block in data.get("content") or []:
        if isinstance(block, dict) and block.get("type") == "text":
            text_parts.append(block.get("text") or "")
    usage = data.get("usage") or {}
    prompt_tokens = int(usage.get("input_tokens") or 0)
    completion_tokens = int(usage.get("output_tokens") or 0)
    finish = data.get("stop_reason") or "stop"
    finish_reason = "stop" if finish in {"end_turn", "stop_sequence", "stop"} else finish
    return {
        "id": data.get("id") or f"chatcmpl-{uuid.uuid4().hex[:24]}",
        "object": "chat.completion",
        "created": int(time.time()),
        "model": data.get("model") or requested_model,
        "choices": [
            {
                "index": 0,
                "message": {"role": "assistant", "content": "".join(text_parts)},
                "finish_reason": finish_reason,
            }
        ],
        "usage": {
            "prompt_tokens": prompt_tokens,
            "completion_tokens": completion_tokens,
            "total_tokens": prompt_tokens + completion_tokens,
        },
    }


class AnthropicProvider(Provider):
    name = "anthropic"

    def __init__(self, base_url: str, api_key: str) -> None:
        self.base_url = base_url.rstrip("/")
        self.client = httpx.AsyncClient(
            base_url=self.base_url,
            headers={
                "x-api-key": api_key,
                "anthropic-version": "2023-06-01",
                "content-type": "application/json",
            },
            timeout=60.0,
        )

    async def aclose(self) -> None:
        await self.client.aclose()

    async def health(self) -> bool:
        try:
            response = await self.client.get("/v1/models", timeout=3.0)
            return response.status_code < 500
        except httpx.HTTPError:
            return False

    async def complete(self, payload: dict[str, Any], timeout: float) -> ProviderResult:
        body = to_anthropic_payload({**payload, "stream": False})
        try:
            response = await self.client.post("/v1/messages", json=body, timeout=timeout)
        except httpx.TimeoutException as exc:
            raise ProviderError(
                "anthropic timed out",
                provider=self.name,
                retryable=True,
                kind="timeout",
            ) from exc
        except httpx.HTTPError as exc:
            raise ProviderError(
                f"anthropic connection error: {exc}",
                provider=self.name,
                retryable=True,
                kind="connection",
            ) from exc

        if response.status_code >= 400:
            raise ProviderError(
                f"anthropic returned {response.status_code}: {response.text[:400]}",
                provider=self.name,
                status_code=response.status_code,
                retryable=is_retryable_status(response.status_code),
                kind="http",
            )

        converted = from_anthropic_response(response.json(), str(payload.get("model")))
        usage = converted["usage"]
        if not usage["prompt_tokens"]:
            usage["prompt_tokens"] = estimate_prompt_tokens(payload.get("messages") or [])
        if not usage["completion_tokens"]:
            usage["completion_tokens"] = estimate_tokens(
                converted["choices"][0]["message"]["content"]
            )
            usage["total_tokens"] = usage["prompt_tokens"] + usage["completion_tokens"]
        return ProviderResult(
            provider=self.name,
            model=converted["model"],
            body=converted,
            prompt_tokens=usage["prompt_tokens"],
            completion_tokens=usage["completion_tokens"],
        )

    async def stream(self, payload: dict[str, Any], timeout: float) -> AsyncIterator[bytes]:
        body = to_anthropic_payload({**payload, "stream": True})
        completion_id = f"chatcmpl-{uuid.uuid4().hex[:24]}"
        created = int(time.time())
        model = str(payload.get("model"))
        try:
            async with self.client.stream(
                "POST", "/v1/messages", json=body, timeout=timeout
            ) as response:
                if response.status_code >= 400:
                    text = (await response.aread()).decode("utf-8", errors="replace")
                    raise ProviderError(
                        f"anthropic returned {response.status_code}: {text[:400]}",
                        provider=self.name,
                        status_code=response.status_code,
                        retryable=is_retryable_status(response.status_code),
                        kind="http",
                    )
                yield _openai_chunk(completion_id, created, model, {"role": "assistant"}, None)
                async for line in response.aiter_lines():
                    if not line.startswith("data:"):
                        continue
                    raw = line[5:].strip()
                    if not raw:
                        continue
                    try:
                        event = json.loads(raw)
                    except json.JSONDecodeError:
                        continue
                    event_type = event.get("type")
                    if event_type == "content_block_delta":
                        delta = event.get("delta") or {}
                        text = delta.get("text")
                        if text:
                            yield _openai_chunk(
                                completion_id, created, model, {"content": text}, None
                            )
                    elif event_type == "message_delta":
                        stop_reason = (event.get("delta") or {}).get("stop_reason")
                        if stop_reason:
                            yield _openai_chunk(
                                completion_id, created, model, {}, "stop"
                            )
                    elif event_type == "message_stop":
                        yield b"data: [DONE]\n\n"
        except ProviderError:
            raise
        except httpx.TimeoutException as exc:
            raise ProviderError(
                "anthropic timed out",
                provider=self.name,
                retryable=True,
                kind="timeout",
            ) from exc
        except httpx.HTTPError as exc:
            raise ProviderError(
                f"anthropic connection error: {exc}",
                provider=self.name,
                retryable=True,
                kind="connection",
            ) from exc


def _openai_chunk(
    completion_id: str,
    created: int,
    model: str,
    delta: dict[str, Any],
    finish_reason: str | None,
) -> bytes:
    payload = {
        "id": completion_id,
        "object": "chat.completion.chunk",
        "created": created,
        "model": model,
        "choices": [{"index": 0, "delta": delta, "finish_reason": finish_reason}],
    }
    return f"data: {json.dumps(payload)}\n\n".encode("utf-8")
