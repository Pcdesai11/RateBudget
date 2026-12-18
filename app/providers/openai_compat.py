from __future__ import annotations

import json
from collections.abc import AsyncIterator
from typing import Any

import httpx

from app.providers.base import Provider, ProviderError, ProviderResult, is_retryable_status
from app.tokens import estimate_prompt_tokens, estimate_tokens


class OpenAICompatProvider(Provider):
    def __init__(
        self,
        name: str,
        base_url: str,
        api_key: str = "",
        extra_headers: dict[str, str] | None = None,
    ) -> None:
        self.name = name
        self.base_url = base_url.rstrip("/")
        self.api_key = api_key
        headers = {"Content-Type": "application/json"}
        if api_key:
            headers["Authorization"] = f"Bearer {api_key}"
        if extra_headers:
            headers.update(extra_headers)
        self.client = httpx.AsyncClient(base_url=self.base_url, headers=headers, timeout=60.0)

    async def aclose(self) -> None:
        await self.client.aclose()

    async def health(self) -> bool:
        try:
            response = await self.client.get("/models", timeout=3.0)
            return response.status_code < 500
        except httpx.HTTPError:
            return False

    async def complete(self, payload: dict[str, Any], timeout: float) -> ProviderResult:
        body = dict(payload)
        body["stream"] = False
        try:
            response = await self.client.post("/chat/completions", json=body, timeout=timeout)
        except httpx.TimeoutException as exc:
            raise ProviderError(
                f"{self.name} timed out",
                provider=self.name,
                retryable=True,
                kind="timeout",
            ) from exc
        except httpx.HTTPError as exc:
            raise ProviderError(
                f"{self.name} connection error: {exc}",
                provider=self.name,
                retryable=True,
                kind="connection",
            ) from exc

        if response.status_code >= 400:
            raise ProviderError(
                f"{self.name} returned {response.status_code}: {response.text[:400]}",
                provider=self.name,
                status_code=response.status_code,
                retryable=is_retryable_status(response.status_code),
                kind="http",
            )

        data = response.json()
        usage = data.get("usage") or {}
        prompt_tokens = int(usage.get("prompt_tokens") or estimate_prompt_tokens(payload.get("messages") or []))
        completion = ""
        choices = data.get("choices") or []
        if choices:
            completion = ((choices[0].get("message") or {}).get("content")) or ""
        completion_tokens = int(usage.get("completion_tokens") or estimate_tokens(completion))
        data.setdefault("usage", {})
        data["usage"]["prompt_tokens"] = prompt_tokens
        data["usage"]["completion_tokens"] = completion_tokens
        data["usage"]["total_tokens"] = prompt_tokens + completion_tokens
        return ProviderResult(
            provider=self.name,
            model=str(data.get("model") or payload.get("model")),
            body=data,
            prompt_tokens=prompt_tokens,
            completion_tokens=completion_tokens,
        )

    async def stream(self, payload: dict[str, Any], timeout: float) -> AsyncIterator[bytes]:
        body = dict(payload)
        body["stream"] = True
        try:
            async with self.client.stream(
                "POST", "/chat/completions", json=body, timeout=timeout
            ) as response:
                if response.status_code >= 400:
                    text = (await response.aread()).decode("utf-8", errors="replace")
                    raise ProviderError(
                        f"{self.name} returned {response.status_code}: {text[:400]}",
                        provider=self.name,
                        status_code=response.status_code,
                        retryable=is_retryable_status(response.status_code),
                        kind="http",
                    )
                async for chunk in response.aiter_bytes():
                    yield chunk
        except ProviderError:
            raise
        except httpx.TimeoutException as exc:
            raise ProviderError(
                f"{self.name} timed out",
                provider=self.name,
                retryable=True,
                kind="timeout",
            ) from exc
        except httpx.HTTPError as exc:
            raise ProviderError(
                f"{self.name} connection error: {exc}",
                provider=self.name,
                retryable=True,
                kind="connection",
            ) from exc


def parse_sse_usage(buffer: str) -> tuple[int, int, str]:
    prompt = 0
    completion = 0
    text_parts: list[str] = []
    for line in buffer.splitlines():
        if not line.startswith("data:"):
            continue
        data = line[5:].strip()
        if not data or data == "[DONE]":
            continue
        try:
            payload = json.loads(data)
        except json.JSONDecodeError:
            continue
        usage = payload.get("usage") or {}
        prompt = int(usage.get("prompt_tokens") or prompt)
        completion = int(usage.get("completion_tokens") or completion)
        for choice in payload.get("choices") or []:
            delta = (choice.get("delta") or {}).get("content")
            if delta:
                text_parts.append(delta)
    return prompt, completion, "".join(text_parts)
