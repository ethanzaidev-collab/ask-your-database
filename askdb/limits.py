"""A limit on how many questions one user may ask in a short time.

Every question costs a model call and a database query, and a script that asks in a loop can
probe for timing differences or simply run up a bill. The limit is kept in memory, per process:
it holds for one app or one MCP server, not across several of them.
"""

from __future__ import annotations

import os
import threading
import time
from collections import deque
from collections.abc import Callable


class RateLimiter:
    def __init__(self, calls: int, seconds: float, clock: Callable[[], float] = time.monotonic) -> None:
        if calls < 1 or seconds <= 0:
            raise ValueError("a rate limit needs at least one call and a positive number of seconds")
        self.calls, self.seconds, self._clock = calls, seconds, clock
        self._seen: dict[str, deque[float]] = {}
        self._lock = threading.Lock()

    def allow(self, key: str | None) -> bool:
        """Count one call for ``key`` and say whether it is within the limit. A refused call is not counted."""
        now = self._clock()
        with self._lock:
            if len(self._seen) > 10_000:  # forget users who have been quiet, so the table cannot grow without end
                self._seen = {k: v for k, v in self._seen.items() if v and now - v[-1] < self.seconds}
            times = self._seen.setdefault(key or "", deque())
            while times and now - times[0] >= self.seconds:
                times.popleft()
            if len(times) >= self.calls:
                return False
            times.append(now)
            return True


def limiter_from_env() -> RateLimiter | None:
    """ASKDB_RATE_LIMIT=20/60 means 20 questions per user per 60 seconds. Default 30/60; "off" disables it."""
    setting = (os.environ.get("ASKDB_RATE_LIMIT") or "30/60").strip().lower()
    if setting in ("off", "0", "none", "false"):
        return None
    calls, _, seconds = setting.partition("/")
    try:
        return RateLimiter(int(calls), float(seconds or 60))
    except ValueError as err:
        raise ValueError(f"ASKDB_RATE_LIMIT must look like 30/60 or off, not {setting!r}") from err
