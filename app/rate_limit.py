from __future__ import annotations

from dataclasses import dataclass

from app.config import TeamConfig
from app.stores import RateLimiter


@dataclass
class TeamRateLimitDecision:
    allowed: bool
    retry_after: float
    request_remaining: float
    token_remaining: float
    reason: str | None = None


class TeamRateLimiter:
    def __init__(self, backend: RateLimiter) -> None:
        self.backend = backend

    async def check(self, team: TeamConfig, estimated_tokens: int) -> TeamRateLimitDecision:
        req = await self.backend.allow(
            key=f"rl:{team.id}:req",
            capacity=float(team.rate_limit.burst),
            refill_per_sec=float(team.rate_limit.requests_per_second),
            requested=1.0,
        )
        if not req.allowed:
            return TeamRateLimitDecision(
                allowed=False,
                retry_after=req.retry_after,
                request_remaining=req.remaining,
                token_remaining=0,
                reason="request_rate",
            )

        tokens_per_sec = team.rate_limit.tokens_per_minute / 60.0
        tok = await self.backend.allow(
            key=f"rl:{team.id}:tok",
            capacity=float(team.rate_limit.tokens_per_minute),
            refill_per_sec=tokens_per_sec,
            requested=float(max(1, estimated_tokens)),
        )
        if not tok.allowed:
            return TeamRateLimitDecision(
                allowed=False,
                retry_after=tok.retry_after,
                request_remaining=req.remaining,
                token_remaining=tok.remaining,
                reason="token_rate",
            )

        return TeamRateLimitDecision(
            allowed=True,
            retry_after=0.0,
            request_remaining=req.remaining,
            token_remaining=tok.remaining,
        )


def headers_for(decision: TeamRateLimitDecision, team: TeamConfig) -> dict[str, str]:
    return {
        "X-RateLimit-Limit-Requests": str(team.rate_limit.burst),
        "X-RateLimit-Remaining-Requests": str(max(0, int(decision.request_remaining))),
        "X-RateLimit-Limit-Tokens": str(team.rate_limit.tokens_per_minute),
        "X-RateLimit-Remaining-Tokens": str(max(0, int(decision.token_remaining))),
    }
