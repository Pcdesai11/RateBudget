from __future__ import annotations

import asyncio
import time
from dataclasses import dataclass
from typing import Protocol

from redis.asyncio import Redis
from redis.exceptions import WatchError


TOKEN_BUCKET_LUA = """
local key = KEYS[1]
local capacity = tonumber(ARGV[1])
local refill_per_sec = tonumber(ARGV[2])
local now = tonumber(ARGV[3])
local requested = tonumber(ARGV[4])
local ttl = tonumber(ARGV[5])

local data = redis.call('HMGET', key, 'tokens', 'ts')
local tokens = tonumber(data[1])
local ts = tonumber(data[2])

if tokens == nil then
  tokens = capacity
  ts = now
end

local elapsed = math.max(0, now - ts)
tokens = math.min(capacity, tokens + (elapsed * refill_per_sec))

local allowed = 0
local retry_after = 0
if tokens >= requested then
  tokens = tokens - requested
  allowed = 1
else
  if refill_per_sec > 0 then
    retry_after = (requested - tokens) / refill_per_sec
  else
    retry_after = ttl
  end
end

redis.call('HMSET', key, 'tokens', tokens, 'ts', now)
redis.call('EXPIRE', key, ttl)
return {allowed, tostring(tokens), tostring(retry_after)}
"""


@dataclass
class RateLimitResult:
    allowed: bool
    remaining: float
    retry_after: float
    limit: float


class RateLimiter(Protocol):
    async def allow(
        self, key: str, capacity: float, refill_per_sec: float, requested: float = 1.0
    ) -> RateLimitResult: ...

    async def ping(self) -> bool: ...

    async def close(self) -> None: ...


class BudgetStore(Protocol):
    async def get_spent(self, key: str) -> float: ...

    async def add_spent(self, key: str, amount: float) -> float: ...

    async def reserve(self, key: str, amount: float, cap: float, hard_limit: bool) -> tuple[bool, float]: ...

    async def record_event(self, team_id: str, payload: str) -> None: ...

    async def recent_events(self, team_id: str, limit: int = 50) -> list[str]: ...

    async def incr_counter(self, key: str, amount: int = 1) -> int: ...

    async def get_counter(self, key: str) -> int: ...


class RedisBackend:
    def __init__(self, url: str) -> None:
        self.redis = Redis.from_url(url, decode_responses=True)
        self._script = self.redis.register_script(TOKEN_BUCKET_LUA)

    async def ping(self) -> bool:
        return bool(await self.redis.ping())

    async def close(self) -> None:
        await self.redis.aclose()

    async def allow(
        self, key: str, capacity: float, refill_per_sec: float, requested: float = 1.0
    ) -> RateLimitResult:
        now = time.time()
        ttl = max(60, int((capacity / refill_per_sec) * 4) if refill_per_sec else 60)
        allowed, remaining, retry_after = await self._script(
            keys=[key],
            args=[capacity, refill_per_sec, now, requested, ttl],
        )
        return RateLimitResult(
            allowed=bool(int(allowed)),
            remaining=float(remaining),
            retry_after=float(retry_after),
            limit=capacity,
        )

    async def get_spent(self, key: str) -> float:
        value = await self.redis.get(key)
        return float(value) if value is not None else 0.0

    async def add_spent(self, key: str, amount: float) -> float:
        value = await self.redis.incrbyfloat(key, amount)
        await self.redis.expire(key, 60 * 60 * 24 * 40)
        return float(value)

    async def reserve(
        self, key: str, amount: float, cap: float, hard_limit: bool
    ) -> tuple[bool, float]:
        while True:
            try:
                async with self.redis.pipeline() as pipe:
                    await pipe.watch(key)
                    current = float(await pipe.get(key) or 0.0)
                    projected = current + amount
                    if hard_limit and projected > cap:
                        await pipe.unwatch()
                        return False, current
                    pipe.multi()
                    pipe.incrbyfloat(key, amount)
                    pipe.expire(key, 60 * 60 * 24 * 40)
                    results = await pipe.execute()
                    return True, float(results[0])
            except WatchError:
                continue

    async def record_event(self, team_id: str, payload: str) -> None:
        key = f"usage:{team_id}"
        await self.redis.lpush(key, payload)
        await self.redis.ltrim(key, 0, 199)

    async def recent_events(self, team_id: str, limit: int = 50) -> list[str]:
        return await self.redis.lrange(f"usage:{team_id}", 0, limit - 1)

    async def incr_counter(self, key: str, amount: int = 1) -> int:
        value = await self.redis.incrby(key, amount)
        await self.redis.expire(key, 60 * 60 * 24 * 40)
        return int(value)

    async def get_counter(self, key: str) -> int:
        value = await self.redis.get(key)
        return int(value) if value is not None else 0


class MemoryBackend:
    def __init__(self) -> None:
        self._buckets: dict[str, tuple[float, float]] = {}
        self._values: dict[str, float] = {}
        self._lists: dict[str, list[str]] = {}
        self._lock = asyncio.Lock()

    async def ping(self) -> bool:
        return True

    async def close(self) -> None:
        return None

    async def allow(
        self, key: str, capacity: float, refill_per_sec: float, requested: float = 1.0
    ) -> RateLimitResult:
        async with self._lock:
            now = time.time()
            tokens, ts = self._buckets.get(key, (capacity, now))
            elapsed = max(0.0, now - ts)
            tokens = min(capacity, tokens + elapsed * refill_per_sec)
            if tokens >= requested:
                tokens -= requested
                allowed = True
                retry_after = 0.0
            else:
                allowed = False
                retry_after = (
                    (requested - tokens) / refill_per_sec if refill_per_sec else 60.0
                )
            self._buckets[key] = (tokens, now)
            return RateLimitResult(
                allowed=allowed,
                remaining=tokens,
                retry_after=retry_after,
                limit=capacity,
            )

    async def get_spent(self, key: str) -> float:
        async with self._lock:
            return float(self._values.get(key, 0.0))

    async def add_spent(self, key: str, amount: float) -> float:
        async with self._lock:
            self._values[key] = float(self._values.get(key, 0.0)) + amount
            return self._values[key]

    async def reserve(
        self, key: str, amount: float, cap: float, hard_limit: bool
    ) -> tuple[bool, float]:
        async with self._lock:
            current = float(self._values.get(key, 0.0))
            if hard_limit and current + amount > cap:
                return False, current
            self._values[key] = current + amount
            return True, self._values[key]

    async def record_event(self, team_id: str, payload: str) -> None:
        async with self._lock:
            events = self._lists.setdefault(team_id, [])
            events.insert(0, payload)
            del events[200:]

    async def recent_events(self, team_id: str, limit: int = 50) -> list[str]:
        async with self._lock:
            return list(self._lists.get(team_id, [])[:limit])

    async def incr_counter(self, key: str, amount: int = 1) -> int:
        async with self._lock:
            self._values[key] = float(self._values.get(key, 0.0)) + amount
            return int(self._values[key])

    async def get_counter(self, key: str) -> int:
        async with self._lock:
            return int(self._values.get(key, 0.0))


def build_backend(redis_url: str) -> RedisBackend | MemoryBackend:
    if redis_url.startswith("memory://"):
        return MemoryBackend()
    return RedisBackend(redis_url)
