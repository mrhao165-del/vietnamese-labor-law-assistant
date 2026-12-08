"""Offline unit tests for sliding-window rate limiter and async concurrency guard."""

from __future__ import annotations

import asyncio

import pytest

from vietnamese_labor_law_assistant.api.rate_limit import (
    AsyncConcurrencyGuard,
    ServerOverloadedError,
    SlidingWindowRateLimiter,
    classify_rate_limit_bucket,
)


def test_rate_limiter_buckets_window_expiry_and_key_pruning() -> None:
    assert classify_rate_limit_bucket("POST", "/api/v1/chat") == "chat"
    assert classify_rate_limit_bucket("POST", "/api/v1/cases/c1/documents") == "upload"
    assert classify_rate_limit_bucket("GET", "/api/v1/cases/c1/documents") == "general"

    now = [100.0]
    limiter = SlidingWindowRateLimiter(
        chat_limit=2,
        upload_limit=1,
        general_limit=3,
        window_seconds=10.0,
        max_keys=64,
        clock=lambda: now[0],
    )

    d1 = limiter.check(bucket="chat", key="user-a")
    d2 = limiter.check(bucket="chat", key="user-a")
    d3 = limiter.check(bucket="chat", key="user-a")
    assert d1.allowed is True and d1.remaining == 1
    assert d2.allowed is True and d2.remaining == 0
    assert d3.allowed is False and d3.retry_after_seconds >= 1

    # Different subject stays isolated
    other = limiter.check(bucket="chat", key="user-b")
    assert other.allowed is True

    # Window advances past 10s -> tokens replenish
    now[0] = 111.0
    after = limiter.check(bucket="chat", key="user-a")
    assert after.allowed is True

    # Overflow max_keys triggers pruning without error
    for idx in range(80):
        assert limiter.check(bucket="general", key=f"k-{idx}").allowed is True


@pytest.mark.asyncio
async def test_async_concurrency_guard_sheds_excess_load_cleanly() -> None:
    guard = AsyncConcurrencyGuard(max_concurrent=1, acquire_timeout_seconds=0.05)
    entered = asyncio.Event()
    release = asyncio.Event()

    async def _holder() -> None:
        async with guard.acquire():
            entered.set()
            await release.wait()

    holder_task = asyncio.create_task(_holder())
    await entered.wait()

    with pytest.raises(ServerOverloadedError) as exc_info:
        async with guard.acquire():
            pass
    assert exc_info.value.code == "SERVER_OVERLOADED"
    assert exc_info.value.retry_after_seconds >= 1

    release.set()
    await holder_task

    # Released capacity allows subsequent requests
    async with guard.acquire():
        assert True
