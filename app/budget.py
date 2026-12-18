from __future__ import annotations

from dataclasses import dataclass
from datetime import datetime, timezone

from app.config import TeamConfig
from app.stores import BudgetStore


def month_stamp(now: datetime | None = None) -> str:
    current = now or datetime.now(timezone.utc)
    return current.strftime("%Y-%m")


def spend_key(team_id: str, stamp: str | None = None) -> str:
    return f"budget:{team_id}:{stamp or month_stamp()}:spent"


@dataclass
class BudgetSnapshot:
    team_id: str
    month: str
    spent_usd: float
    cap_usd: float
    remaining_usd: float
    ratio: float
    warn: bool
    hard_limit: bool


class BudgetService:
    def __init__(self, store: BudgetStore) -> None:
        self.store = store

    async def snapshot(self, team: TeamConfig) -> BudgetSnapshot:
        month = month_stamp()
        spent = await self.store.get_spent(spend_key(team.id, month))
        cap = team.budget.monthly_usd
        remaining = max(0.0, cap - spent)
        ratio = (spent / cap) if cap else 1.0
        return BudgetSnapshot(
            team_id=team.id,
            month=month,
            spent_usd=spent,
            cap_usd=cap,
            remaining_usd=remaining,
            ratio=ratio,
            warn=ratio >= team.budget.warn_at_ratio,
            hard_limit=team.budget.hard_limit,
        )

    async def reserve(self, team: TeamConfig, amount: float) -> tuple[bool, BudgetSnapshot]:
        key = spend_key(team.id)
        allowed, spent = await self.store.reserve(
            key, amount, team.budget.monthly_usd, team.budget.hard_limit
        )
        snap = await self.snapshot(team)
        snap.spent_usd = spent if allowed else snap.spent_usd
        if not allowed:
            return False, snap
        return True, snap

    async def settle(self, team: TeamConfig, reserved: float, actual: float) -> BudgetSnapshot:
        delta = actual - reserved
        if abs(delta) > 1e-12:
            await self.store.add_spent(spend_key(team.id), delta)
        return await self.snapshot(team)

    async def refund(self, team: TeamConfig, reserved: float) -> None:
        if reserved:
            await self.store.add_spent(spend_key(team.id), -reserved)
