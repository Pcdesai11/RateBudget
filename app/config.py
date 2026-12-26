from __future__ import annotations

from pathlib import Path
from typing import Any

import yaml
from pydantic import BaseModel, Field


class Price(BaseModel):
    prompt: float
    completion: float


class RateLimitConfig(BaseModel):
    requests_per_second: float = 5
    burst: int = 10
    tokens_per_minute: int = 60_000


class BudgetConfig(BaseModel):
    monthly_usd: float
    hard_limit: bool = True
    warn_at_ratio: float = 0.8


class TeamConfig(BaseModel):
    id: str
    name: str
    api_keys: list[str]
    rate_limit: RateLimitConfig = Field(default_factory=RateLimitConfig)
    budget: BudgetConfig
    allowed_models: list[str] = Field(default_factory=list)


class RouteHop(BaseModel):
    provider: str
    model: str


class ModelConfig(BaseModel):
    routes: list[RouteHop]


class ListenConfig(BaseModel):
    request_timeout_seconds: float = 60
    max_failover_attempts: int = 3


class GatewayConfig(BaseModel):
    listen: ListenConfig = Field(default_factory=ListenConfig)
    pricing: dict[str, dict[str, Price]] = Field(default_factory=dict)
    models: dict[str, ModelConfig] = Field(default_factory=dict)
    teams: list[TeamConfig] = Field(default_factory=list)

    def team_by_key(self, api_key: str) -> TeamConfig | None:
        for team in self.teams:
            if api_key in team.api_keys:
                return team
        return None

    def team_by_id(self, team_id: str) -> TeamConfig | None:
        for team in self.teams:
            if team.id == team_id:
                return team
        return None

    def price_for(self, provider: str, model: str) -> Price:
        provider_prices = self.pricing.get(provider, {})
        if model in provider_prices:
            return provider_prices[model]
        # Live providers often return a dated snapshot ID such as gpt-4o-mini-2024-07-18.
        for known, price in sorted(provider_prices.items(), key=lambda item: len(item[0]), reverse=True):
            if model.startswith(known):
                return price
        return Price(prompt=0.0, completion=0.0)


def load_config(path: Path) -> GatewayConfig:
    raw: dict[str, Any] = yaml.safe_load(path.read_text(encoding="utf-8")) or {}
    return GatewayConfig.model_validate(raw)
