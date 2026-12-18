from __future__ import annotations

from collections.abc import AsyncIterator
from dataclasses import dataclass, field
from typing import Any


class ProviderError(Exception):
    def __init__(
        self,
        message: str,
        *,
        provider: str,
        status_code: int | None = None,
        retryable: bool = False,
        kind: str = "error",
    ) -> None:
        super().__init__(message)
        self.provider = provider
        self.status_code = status_code
        self.retryable = retryable
        self.kind = kind


@dataclass
class ProviderResult:
    provider: str
    model: str
    body: dict[str, Any]
    prompt_tokens: int
    completion_tokens: int
    raw_headers: dict[str, str] = field(default_factory=dict)


class Provider:
    name: str

    async def complete(self, payload: dict[str, Any], timeout: float) -> ProviderResult:
        raise NotImplementedError

    async def stream(
        self, payload: dict[str, Any], timeout: float
    ) -> AsyncIterator[bytes]:
        raise NotImplementedError
        yield b""  # pragma: no cover

    async def health(self) -> bool:
        return True

    async def aclose(self) -> None:
        return None


RETRYABLE_STATUS = {408, 409, 425, 429, 500, 502, 503, 504}


def is_retryable_status(status_code: int) -> bool:
    return status_code in RETRYABLE_STATUS
