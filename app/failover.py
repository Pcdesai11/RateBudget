from __future__ import annotations

import logging
from collections.abc import AsyncIterator
from typing import Any

from app.config import GatewayConfig, ModelConfig, RouteHop
from app.observability import FAILOVER, PROVIDER_ERRORS, tracer
from app.providers.base import ProviderError, ProviderResult
from app.providers.registry import ProviderRegistry

logger = logging.getLogger("ratebudget.failover")


class FailoverError(Exception):
    def __init__(self, message: str, attempts: list[dict[str, Any]]) -> None:
        super().__init__(message)
        self.attempts = attempts


def resolve_routes(config: GatewayConfig, model: str, max_attempts: int) -> list[RouteHop]:
    model_cfg: ModelConfig | None = config.models.get(model)
    if model_cfg is None:
        raise KeyError(model)
    return model_cfg.routes[:max_attempts]


async def complete_with_failover(
    registry: ProviderRegistry,
    routes: list[RouteHop],
    payload: dict[str, Any],
    timeout: float,
) -> tuple[ProviderResult, list[dict[str, Any]]]:
    attempts: list[dict[str, Any]] = []
    last_error: Exception | None = None
    previous: str | None = None

    for hop in routes:
        hop_payload = {**payload, "model": hop.model}
        span_cm = tracer().start_as_current_span(f"provider.{hop.provider}.complete")
        with span_cm as span:
            span.set_attribute("llm.provider", hop.provider)
            span.set_attribute("llm.model", hop.model)
            try:
                provider = registry.get(hop.provider)
                result = await provider.complete(hop_payload, timeout=timeout)
                attempts.append(
                    {"provider": hop.provider, "model": hop.model, "ok": True}
                )
                if previous:
                    FAILOVER.labels(from_provider=previous, to_provider=hop.provider).inc()
                return result, attempts
            except ProviderError as exc:
                last_error = exc
                PROVIDER_ERRORS.labels(provider=hop.provider, kind=exc.kind).inc()
                attempts.append(
                    {
                        "provider": hop.provider,
                        "model": hop.model,
                        "ok": False,
                        "retryable": exc.retryable,
                        "error": str(exc),
                    }
                )
                logger.warning(
                    "provider_failed",
                    extra={
                        "provider": hop.provider,
                        "model": hop.model,
                        "retryable": exc.retryable,
                        "error": str(exc),
                    },
                )
                if not exc.retryable:
                    raise FailoverError(str(exc), attempts) from exc
                previous = hop.provider
            except KeyError as exc:
                last_error = exc
                attempts.append(
                    {
                        "provider": hop.provider,
                        "model": hop.model,
                        "ok": False,
                        "retryable": True,
                        "error": str(exc),
                    }
                )
                previous = hop.provider

    raise FailoverError(str(last_error) if last_error else "no providers available", attempts)


async def stream_with_failover(
    registry: ProviderRegistry,
    routes: list[RouteHop],
    payload: dict[str, Any],
    timeout: float,
) -> tuple[str, str, AsyncIterator[bytes], list[dict[str, Any]]]:
    attempts: list[dict[str, Any]] = []
    last_error: Exception | None = None
    previous: str | None = None

    for hop in routes:
        hop_payload = {**payload, "model": hop.model, "stream": True}
        try:
            provider = registry.get(hop.provider)
            iterator = provider.stream(hop_payload, timeout=timeout)
            first = await iterator.__anext__()

            async def chained(
                first_chunk: bytes = first,
                rest: AsyncIterator[bytes] = iterator,
            ) -> AsyncIterator[bytes]:
                yield first_chunk
                async for chunk in rest:
                    yield chunk

            attempts.append({"provider": hop.provider, "model": hop.model, "ok": True})
            if previous:
                FAILOVER.labels(from_provider=previous, to_provider=hop.provider).inc()
            return hop.provider, hop.model, chained(), attempts
        except StopAsyncIteration:
            last_error = ProviderError(
                f"{hop.provider} returned an empty stream",
                provider=hop.provider,
                retryable=True,
                kind="empty",
            )
            attempts.append(
                {
                    "provider": hop.provider,
                    "model": hop.model,
                    "ok": False,
                    "retryable": True,
                    "error": "empty stream",
                }
            )
            previous = hop.provider
        except ProviderError as exc:
            last_error = exc
            PROVIDER_ERRORS.labels(provider=hop.provider, kind=exc.kind).inc()
            attempts.append(
                {
                    "provider": hop.provider,
                    "model": hop.model,
                    "ok": False,
                    "retryable": exc.retryable,
                    "error": str(exc),
                }
            )
            if not exc.retryable:
                raise FailoverError(str(exc), attempts) from exc
            previous = hop.provider
        except KeyError as exc:
            last_error = exc
            attempts.append(
                {
                    "provider": hop.provider,
                    "model": hop.model,
                    "ok": False,
                    "retryable": True,
                    "error": str(exc),
                }
            )
            previous = hop.provider

    raise FailoverError(str(last_error) if last_error else "no providers available", attempts)
