"""Per-IP sliding-window rate limiter and daily AI call budget circuit breaker."""

from __future__ import annotations

import threading
import time
from collections import deque
from dataclasses import dataclass
from datetime import date


@dataclass
class RateLimitResult:
    """Outcome of a rate-limit or daily-budget check."""

    allowed: bool
    retry_after_seconds: int = 0
    reason: str = ""


class SlidingWindowRateLimiter:
    """Thread-safe in-memory per-IP sliding-window limiter + global daily AI budget cap."""

    def __init__(self) -> None:
        self._lock = threading.Lock()
        self._buckets: dict[tuple[str, str], deque[float]] = {}
        self._daily_date: date = date.today()
        self._daily_ai_calls: int = 0

    def reset(self) -> None:
        """Clear all rate-limit counters (used in tests)."""
        with self._lock:
            self._buckets.clear()
            self._daily_date = date.today()
            self._daily_ai_calls = 0

    def check_ip(
        self,
        ip: str,
        bucket: str,
        limit: int,
        window_seconds: int = 60,
    ) -> RateLimitResult:
        """Allow up to `limit` requests per `ip` + `bucket` within `window_seconds`."""
        now = time.monotonic()
        cutoff = now - float(window_seconds)
        key = (bucket, ip or "unknown")
        with self._lock:
            q = self._buckets.setdefault(key, deque())
            while q and q[0] <= cutoff:
                q.popleft()
            if len(q) >= limit:
                retry_after = max(1, int(window_seconds - (now - q[0])) + 1)
                return RateLimitResult(
                    allowed=False,
                    retry_after_seconds=retry_after,
                    reason=f"Rate limit exceeded for {bucket} ({limit} requests/{window_seconds}s).",
                )
            q.append(now)
            return RateLimitResult(allowed=True)

    def check_and_increment_daily_ai(self, max_daily_calls: int) -> RateLimitResult:
        """Enforce a global daily cap on Vertex AI / GCS calls to protect GCP credits."""
        today = date.today()
        with self._lock:
            if today != self._daily_date:
                self._daily_date = today
                self._daily_ai_calls = 0
            if self._daily_ai_calls >= max_daily_calls:
                return RateLimitResult(
                    allowed=False,
                    retry_after_seconds=3600,
                    reason=(
                        f"Daily AI budget cap ({max_daily_calls} calls/day) reached to protect GCP credits."
                    ),
                )
            self._daily_ai_calls += 1
            return RateLimitResult(allowed=True)

    @property
    def daily_ai_calls(self) -> int:
        with self._lock:
            return self._daily_ai_calls


_limiter = SlidingWindowRateLimiter()


def get_rate_limiter() -> SlidingWindowRateLimiter:
    """Return process-wide rate limiter singleton."""
    return _limiter
