"""In-process sliding-window rate limiter and bounded async concurrency guard (Week 15)."""

from __future__ import annotations

import asyncio
import math
import threading
import time
import weakref
from collections import deque
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from typing import Literal

from pydantic import BaseModel, ConfigDict

RateLimitBucket = Literal["chat", "upload", "general"]


class ServerOverloadedError(RuntimeError):
    """Raised when heavy CPU endpoints exceed bounded concurrency capacity."""

    def __init__(self, retry_after_seconds: int = 1) -> None:
        super().__init__("Server heavy workload concurrency limit exceeded.")
        self.code = "SERVER_OVERLOADED"
        self.retry_after_seconds = max(1, int(retry_after_seconds))


class RateLimitDecision(BaseModel):
    """Structured decision from SlidingWindowRateLimiter."""

    model_config = ConfigDict(extra="forbid", frozen=True)

    allowed: bool
    bucket: RateLimitBucket
    limit: int
    remaining: int
    retry_after_seconds: int = 0


def classify_rate_limit_bucket(method: str, path: str) -> RateLimitBucket:
    """Classify an API v1 HTTP request into heavy chat, heavy upload, or general bucket."""
    normalized_path = path.rstrip("/")
    normalized_method = method.upper()
    if normalized_path in {"/api/v1/chat", "/api/v1/query", "/api/v1/rag/query"}:
        return "chat"
    if (
        normalized_method == "POST"
        and normalized_path.startswith("/api/v1/cases/")
        and normalized_path.endswith("/documents")
    ):
        return "upload"
    return "general"


class SlidingWindowRateLimiter:
    """Thread-safe 60-second sliding-window per-subject rate limiter with bounded key growth."""

    def __init__(
        self,
        *,
        chat_limit: int = 20,
        upload_limit: int = 10,
        general_limit: int = 120,
        window_seconds: float = 60.0,
        max_keys: int = 4096,
        clock: Callable[[], float] | None = None,
    ) -> None:
        self.limits: dict[RateLimitBucket, int] = {
            "chat": max(1, int(chat_limit)),
            "upload": max(1, int(upload_limit)),
            "general": max(1, int(general_limit)),
        }
        self.window_seconds = max(1.0, float(window_seconds))
        self.max_keys = max(64, int(max_keys))
        self._clock = clock or time.monotonic
        self._lock = threading.Lock()
        self._entries: dict[tuple[RateLimitBucket, str], deque[float]] = {}

    def check(self, *, bucket: RateLimitBucket, key: str) -> RateLimitDecision:
        """Consume one request token for `(bucket, key)` or return `allowed=False` cleanly."""
        now = self._clock()
        cutoff = now - self.window_seconds
        limit = self.limits[bucket]
        norm_key = key.strip() or "anonymous"
        composite = (bucket, norm_key)

        with self._lock:
            if composite not in self._entries and len(self._entries) >= self.max_keys:
                self._prune_expired_locked(cutoff)
            timestamps = self._entries.setdefault(composite, deque())
            while timestamps and timestamps[0] <= cutoff:
                timestamps.popleft()
            if len(timestamps) >= limit:
                retry_after = max(1, int(math.ceil(self.window_seconds - (now - timestamps[0]))))
                return RateLimitDecision(
                    allowed=False,
                    bucket=bucket,
                    limit=limit,
                    remaining=0,
                    retry_after_seconds=retry_after,
                )
            timestamps.append(now)
            remaining = max(0, limit - len(timestamps))
            return RateLimitDecision(
                allowed=True,
                bucket=bucket,
                limit=limit,
                remaining=remaining,
                retry_after_seconds=0,
            )

    def _prune_expired_locked(self, cutoff: float) -> None:
        stale_keys = [k for k, dq in self._entries.items() if not dq or dq[-1] <= cutoff]
        for k in stale_keys:
            del self._entries[k]
        if len(self._entries) >= self.max_keys:
            oldest_key = min(self._entries, key=lambda k: self._entries[k][0])
            del self._entries[oldest_key]


class AsyncConcurrencyGuard:
    """Loop-safe bounded concurrency gate preventing CPU saturation or OOM under bursts."""

    def __init__(self, *, max_concurrent: int = 4, acquire_timeout_seconds: float = 0.25) -> None:
        self.max_concurrent = max(1, int(max_concurrent))
        self.acquire_timeout_seconds = max(0.005, float(acquire_timeout_seconds))
        self._loop_semaphores: weakref.WeakKeyDictionary[
            asyncio.AbstractEventLoop, asyncio.Semaphore
        ] = weakref.WeakKeyDictionary()
        self._lock = threading.Lock()

    def _semaphore_for_loop(self) -> asyncio.Semaphore:
        loop = asyncio.get_running_loop()
        with self._lock:
            semaphore = self._loop_semaphores.get(loop)
            if semaphore is None:
                semaphore = asyncio.Semaphore(self.max_concurrent)
                self._loop_semaphores[loop] = semaphore
            return semaphore

    @asynccontextmanager
    async def acquire(self) -> AsyncIterator[None]:
        semaphore = self._semaphore_for_loop()
        try:
            await asyncio.wait_for(semaphore.acquire(), timeout=self.acquire_timeout_seconds)
        except TimeoutError as exc:
            raise ServerOverloadedError(retry_after_seconds=1) from exc
        try:
            yield
        finally:
            semaphore.release()
