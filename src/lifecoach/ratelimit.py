"""Per-user rate limiting for tool calls.

A sliding-window limiter: at most ``limit`` calls per ``window_seconds`` per key (the user id).
The state is in process memory, which is enough for a single server process; a multi-process
deployment needs a shared store behind the same :class:`RateLimiter` port (a later task). Limits
are keyed on the verified user id only, never on anything a client sends.
"""

from __future__ import annotations

import math
import threading
import time
from collections import deque
from collections.abc import Callable
from typing import Protocol

from lifecoach.errors import RateLimitedError


class RateLimiter(Protocol):
    """Port: count one call for ``key`` or raise :class:`RateLimitedError`."""

    def hit(self, key: str) -> None:
        """Record a call for ``key``; raises when the key is over its limit."""
        ...


class SlidingWindowRateLimiter:
    """At most ``limit`` calls per ``window_seconds`` for each key. Thread-safe."""

    def __init__(
        self,
        limit: int,
        window_seconds: float,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        """Configure the budget; ``clock`` returns monotonic seconds (injectable for tests)."""
        if limit < 1 or window_seconds <= 0:
            raise ValueError("limit must be at least 1 and window_seconds positive.")
        self._limit = limit
        self._window = window_seconds
        self._clock = clock
        self._calls: dict[str, deque[float]] = {}
        self._refusing: set[str] = set()
        self._last_sweep = clock()
        self._lock = threading.Lock()

    def hit(self, key: str) -> None:
        """Count a call. Refused calls are not counted, so a client recovers as the window moves."""
        now = self._clock()
        with self._lock:
            calls = self._calls.setdefault(key, deque())
            while calls and now - calls[0] >= self._window:
                calls.popleft()
            if len(calls) >= self._limit:
                retry_after = max(1, math.ceil(self._window - (now - calls[0])))
                repeat = key in self._refusing
                self._refusing.add(key)
                raise RateLimitedError(
                    f"Rate limit exceeded; retry in {retry_after} seconds.",
                    retry_after_seconds=retry_after,
                    repeat=repeat,
                )
            self._refusing.discard(key)
            calls.append(now)
            self._sweep(now)

    def _sweep(self, now: float) -> None:
        """At most once per window, drop idle keys so memory follows active users."""
        if now - self._last_sweep < self._window:
            return
        self._last_sweep = now
        idle = [k for k, calls in self._calls.items() if now - calls[-1] >= self._window]
        for key in idle:
            del self._calls[key]
            self._refusing.discard(key)
