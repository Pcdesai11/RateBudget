from __future__ import annotations

import json
import logging
import time
import uuid
from typing import Any

from fastapi import APIRouter, Header, HTTPException, Request, Response
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, Field

from app.auth import extract_bearer, require_admin, resolve_team
from app.failover import FailoverError, complete_with_failover, resolve_routes, stream_with_failover
from app.observability import (
    BUDGET_CAP,
    BUDGET_REJECTED,
    BUDGET_SPENT,
    COST,
    INFLIGHT,
    LATENCY,
    RATE_LIMITED,
    REQUESTS,
    TOKENS,
    tracer,
)
from app.pricing import cost_usd, estimate_request_cost
from app.providers.openai_compat import parse_sse_usage
from app.rate_limit import headers_for
from app.tokens import estimate_prompt_tokens, estimate_tokens

logger = logging.getLogger("ratebudget.api")
router = APIRouter()


class ChatMessage(BaseModel):
    role: str
    content: Any


class ChatCompletionRequest(BaseModel):
    model: str
    messages: list[ChatMessage]
    stream: bool = False
    temperature: float | None = None
    top_p: float | None = None
    max_tokens: int | None = None
    max_completion_tokens: int | None = None
    stop: str | list[str] | None = None
    user: str | None = None

    model_config = {"extra": "allow"}


def _error(status: int, message: str, code: str, headers: dict[str, str] | None = None) -> JSONResponse:
    return JSONResponse(
        status_code=status,
        content={"error": {"message": message, "type": code, "code": code}},
        headers=headers,
    )


@router.get("/health")
async def health() -> dict[str, str]:
    return {"status": "ok"}


@router.get("/ready")
async def ready(request: Request) -> JSONResponse:
    backend_ok = await request.app.state.backend.ping()
    providers = await request.app.state.registry.health()
    ready_ok = backend_ok and any(providers.values())
    return JSONResponse(
        status_code=200 if ready_ok else 503,
        content={"ready": ready_ok, "redis": backend_ok, "providers": providers},
    )


@router.get("/v1/models")
async def list_models(
    request: Request, authorization: str | None = Header(default=None)
) -> dict[str, Any]:
    team = resolve_team(request.app.state.config, extract_bearer(authorization))
    data = []
    for model_id in team.allowed_models or list(request.app.state.config.models):
        if model_id in request.app.state.config.models:
            data.append({"id": model_id, "object": "model", "owned_by": "ratebudget"})
    return {"object": "list", "data": data}


@router.post("/v1/chat/completions")
async def chat_completions(
    request: Request,
    body: ChatCompletionRequest,
    authorization: str | None = Header(default=None),
    x_request_id: str | None = Header(default=None),
):
    started = time.perf_counter()
    request_id = x_request_id or f"rb-{uuid.uuid4().hex[:16]}"
    config = request.app.state.config
    team = resolve_team(config, extract_bearer(authorization))
    payload = body.model_dump(exclude_none=True)
    messages = [m.model_dump() for m in body.messages]

    if team.allowed_models and body.model not in team.allowed_models:
        REQUESTS.labels(team=team.id, model=body.model, provider="none", status="403").inc()
        return _error(403, f"Model '{body.model}' is not enabled for team {team.id}", "model_not_allowed")

    if body.model not in config.models:
        REQUESTS.labels(team=team.id, model=body.model, provider="none", status="404").inc()
        return _error(404, f"Unknown model '{body.model}'", "model_not_found")

    prompt_tokens = estimate_prompt_tokens(messages)
    max_completion = body.max_tokens or body.max_completion_tokens or 1024
    estimated_tokens = prompt_tokens + max_completion

    decision = await request.app.state.rate_limiter.check(team, estimated_tokens)
    rl_headers = headers_for(decision, team)
    rl_headers["X-Request-Id"] = request_id
    if not decision.allowed:
        RATE_LIMITED.labels(team=team.id, reason=decision.reason or "unknown").inc()
        REQUESTS.labels(team=team.id, model=body.model, provider="none", status="429").inc()
        rl_headers["Retry-After"] = str(max(1, int(decision.retry_after) + 1))
        return _error(429, f"Rate limit exceeded ({decision.reason})", "rate_limit_exceeded", rl_headers)

    routes = resolve_routes(config, body.model, config.listen.max_failover_attempts)
    primary = routes[0]
    reserved = estimate_request_cost(
        config, primary.provider, primary.model, prompt_tokens, max_completion
    )
    allowed, snapshot = await request.app.state.budgets.reserve(team, reserved)
    BUDGET_SPENT.labels(team=team.id).set(snapshot.spent_usd)
    BUDGET_CAP.labels(team=team.id).set(snapshot.cap_usd)
    budget_headers = {
        **rl_headers,
        "X-RateBudget-Team": team.id,
        "X-RateBudget-Spent-USD": f"{snapshot.spent_usd:.6f}",
        "X-RateBudget-Remaining-USD": f"{snapshot.remaining_usd:.6f}",
        "X-RateBudget-Budget-USD": f"{snapshot.cap_usd:.2f}",
    }
    if snapshot.warn:
        budget_headers["X-RateBudget-Warning"] = "budget_threshold"
    if not allowed:
        BUDGET_REJECTED.labels(team=team.id).inc()
        REQUESTS.labels(team=team.id, model=body.model, provider="none", status="402").inc()
        return _error(
            402,
            f"Monthly budget exhausted for team {team.id}",
            "budget_exhausted",
            budget_headers,
        )

    timeout = config.listen.request_timeout_seconds
    INFLIGHT.inc()
    handed_off = False
    try:
        if body.stream:
            response = await _stream_response(
                request, team, body, payload, routes, reserved, budget_headers, timeout, started, request_id
            )
            if isinstance(response, StreamingResponse):
                original = response.body_iterator

                async def guarded():
                    try:
                        async for chunk in original:
                            yield chunk
                    finally:
                        INFLIGHT.dec()

                response.body_iterator = guarded()
                handed_off = True
            return response
        return await _complete_response(
            request, team, body, payload, routes, reserved, budget_headers, timeout, started, request_id
        )
    except Exception:
        await request.app.state.budgets.refund(team, reserved)
        raise
    finally:
        if not handed_off:
            INFLIGHT.dec()


async def _complete_response(
    request: Request,
    team,
    body: ChatCompletionRequest,
    payload: dict[str, Any],
    routes,
    reserved: float,
    headers: dict[str, str],
    timeout: float,
    started: float,
    request_id: str,
):
    config = request.app.state.config
    with tracer().start_as_current_span("chat.complete") as span:
        span.set_attribute("team.id", team.id)
        span.set_attribute("llm.model", body.model)
        span.set_attribute("request.id", request_id)
        try:
            result, attempts = await complete_with_failover(
                request.app.state.registry, routes, payload, timeout
            )
        except FailoverError as exc:
            await request.app.state.budgets.refund(team, reserved)
            REQUESTS.labels(team=team.id, model=body.model, provider="none", status="502").inc()
            return _error(502, f"All providers failed: {exc}", "provider_failover_exhausted", headers)

        actual_cost = cost_usd(
            config.price_for(result.provider, result.model),
            result.prompt_tokens,
            result.completion_tokens,
        )
        snapshot = await request.app.state.budgets.settle(team, reserved, actual_cost)
        elapsed = time.perf_counter() - started
        _record_success(team.id, body.model, result.provider, False, elapsed, result.prompt_tokens, result.completion_tokens, actual_cost)
        await _record_event(
            request,
            team.id,
            {
                "request_id": request_id,
                "model": body.model,
                "provider": result.provider,
                "stream": False,
                "prompt_tokens": result.prompt_tokens,
                "completion_tokens": result.completion_tokens,
                "cost_usd": actual_cost,
                "latency_ms": round(elapsed * 1000, 2),
                "attempts": attempts,
            },
        )
        out_headers = {
            **headers,
            "X-RateBudget-Provider": result.provider,
            "X-RateBudget-Upstream-Model": result.model,
            "X-RateBudget-Failover-Count": str(max(0, len(attempts) - 1)),
            "X-RateBudget-Cost-USD": f"{actual_cost:.8f}",
            "X-RateBudget-Spent-USD": f"{snapshot.spent_usd:.6f}",
            "X-RateBudget-Remaining-USD": f"{snapshot.remaining_usd:.6f}",
        }
        result.body["id"] = result.body.get("id") or request_id
        return JSONResponse(content=result.body, headers=out_headers)


async def _stream_response(
    request: Request,
    team,
    body: ChatCompletionRequest,
    payload: dict[str, Any],
    routes,
    reserved: float,
    headers: dict[str, str],
    timeout: float,
    started: float,
    request_id: str,
):
    config = request.app.state.config
    try:
        provider, upstream_model, iterator, attempts = await stream_with_failover(
            request.app.state.registry, routes, payload, timeout
        )
    except FailoverError as exc:
        await request.app.state.budgets.refund(team, reserved)
        REQUESTS.labels(team=team.id, model=body.model, provider="none", status="502").inc()
        return _error(502, f"All providers failed: {exc}", "provider_failover_exhausted", headers)

    async def generate():
        collected: list[str] = []
        try:
            async for chunk in iterator:
                collected.append(chunk.decode("utf-8", errors="replace"))
                yield chunk
        finally:
            buffer = "".join(collected)
            prompt_tokens, completion_tokens, text = parse_sse_usage(buffer)
            if not prompt_tokens:
                prompt_tokens = estimate_prompt_tokens([m.model_dump() for m in body.messages])
            if not completion_tokens:
                completion_tokens = estimate_tokens(text)
            actual_cost = cost_usd(
                config.price_for(provider, upstream_model),
                prompt_tokens,
                completion_tokens,
            )
            snapshot = await request.app.state.budgets.settle(team, reserved, actual_cost)
            elapsed = time.perf_counter() - started
            _record_success(
                team.id,
                body.model,
                provider,
                True,
                elapsed,
                prompt_tokens,
                completion_tokens,
                actual_cost,
            )
            BUDGET_SPENT.labels(team=team.id).set(snapshot.spent_usd)
            await _record_event(
                request,
                team.id,
                {
                    "request_id": request_id,
                    "model": body.model,
                    "provider": provider,
                    "stream": True,
                    "prompt_tokens": prompt_tokens,
                    "completion_tokens": completion_tokens,
                    "cost_usd": actual_cost,
                    "latency_ms": round(elapsed * 1000, 2),
                    "attempts": attempts,
                },
            )

    out_headers = {
        **headers,
        "X-RateBudget-Provider": provider,
        "X-RateBudget-Upstream-Model": upstream_model,
        "X-RateBudget-Failover-Count": str(max(0, len(attempts) - 1)),
        "Cache-Control": "no-cache",
        "X-Accel-Buffering": "no",
    }
    return StreamingResponse(generate(), media_type="text/event-stream", headers=out_headers)


def _record_success(
    team: str,
    model: str,
    provider: str,
    stream: bool,
    elapsed: float,
    prompt_tokens: int,
    completion_tokens: int,
    cost: float,
) -> None:
    REQUESTS.labels(team=team, model=model, provider=provider, status="200").inc()
    LATENCY.labels(team=team, model=model, provider=provider, stream=str(stream).lower()).observe(elapsed)
    TOKENS.labels(team=team, provider=provider, direction="prompt").inc(prompt_tokens)
    TOKENS.labels(team=team, provider=provider, direction="completion").inc(completion_tokens)
    COST.labels(team=team, provider=provider, model=model).inc(cost)


async def _record_event(request: Request, team_id: str, event: dict[str, Any]) -> None:
    await request.app.state.backend.record_event(team_id, json.dumps(event))
    month_key = f"usage:{team_id}:requests"
    await request.app.state.backend.incr_counter(month_key, 1)


@router.get("/admin/overview")
async def admin_overview(request: Request, x_admin_key: str | None = Header(default=None)):
    require_admin(request, x_admin_key)
    config = request.app.state.config
    teams = []
    for team in config.teams:
        snap = await request.app.state.budgets.snapshot(team)
        events = await request.app.state.backend.recent_events(team.id, 8)
        teams.append(
            {
                "id": team.id,
                "name": team.name,
                "allowed_models": team.allowed_models,
                "rate_limit": team.rate_limit.model_dump(),
                "budget": snap.__dict__,
                "recent": [json.loads(item) for item in events],
            }
        )
    return {
        "service": "ratebudget",
        "mock_providers": request.app.state.settings.mock_providers,
        "providers": await request.app.state.registry.health(),
        "models": list(config.models),
        "teams": teams,
    }


@router.get("/admin/teams/{team_id}/usage")
async def admin_usage(
    team_id: str, request: Request, x_admin_key: str | None = Header(default=None)
):
    require_admin(request, x_admin_key)
    team = request.app.state.config.team_by_id(team_id)
    if team is None:
        raise HTTPException(status_code=404, detail="Unknown team")
    snap = await request.app.state.budgets.snapshot(team)
    events = await request.app.state.backend.recent_events(team_id, 50)
    return {"team": team_id, "budget": snap.__dict__, "events": [json.loads(e) for e in events]}


@router.post("/admin/providers/{name}/fail")
async def inject_failure(
    name: str,
    request: Request,
    x_admin_key: str | None = Header(default=None),
    status_code: int = 503,
):
    require_admin(request, x_admin_key)
    provider = request.app.state.registry.providers.get(name)
    if provider is None or not hasattr(provider, "fail_with"):
        raise HTTPException(status_code=400, detail="Failure injection is only available on mock providers")
    provider.fail_with = status_code
    return {"provider": name, "fail_with": status_code}


@router.post("/admin/providers/{name}/recover")
async def recover_provider(
    name: str, request: Request, x_admin_key: str | None = Header(default=None)
):
    require_admin(request, x_admin_key)
    provider = request.app.state.registry.providers.get(name)
    if provider is None or not hasattr(provider, "fail_with"):
        raise HTTPException(status_code=400, detail="Failure injection is only available on mock providers")
    provider.fail_with = None
    return {"provider": name, "fail_with": None}
