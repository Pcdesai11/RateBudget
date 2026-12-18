import pytest

from app.stores import MemoryBackend


@pytest.mark.asyncio
async def test_token_bucket_allows_burst_then_blocks():
    backend = MemoryBackend()
    first = await backend.allow("k", capacity=2, refill_per_sec=0.0, requested=1)
    second = await backend.allow("k", capacity=2, refill_per_sec=0.0, requested=1)
    third = await backend.allow("k", capacity=2, refill_per_sec=0.0, requested=1)
    assert first.allowed and second.allowed
    assert not third.allowed
    assert third.retry_after > 0


@pytest.mark.asyncio
async def test_token_bucket_refills():
    backend = MemoryBackend()
    await backend.allow("k", capacity=1, refill_per_sec=1000, requested=1)
    blocked = await backend.allow("k", capacity=1, refill_per_sec=1000, requested=1)
    assert not blocked.allowed
    import asyncio

    await asyncio.sleep(0.01)
    allowed = await backend.allow("k", capacity=1, refill_per_sec=1000, requested=1)
    assert allowed.allowed
