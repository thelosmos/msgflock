"""Limits on failed sign-in attempts.

They are shared by the SMTP input, the HTTP API and the web interface.
"""

from __future__ import annotations

import threading
import time
from collections import OrderedDict


class Throttle:
    """Count failed attempts per key and lock out keys that fail often.

    A key is a client address or a login name.

    The tables are bounded: when they are full, the keys that were seen
    least recently are forgotten first, so a flood of new keys cannot
    reset the count of a key that is being attacked right now.
    """

    def __init__(
        self,
        max_failures: int = 5,
        window: float = 300.0,
        lockout: float = 300.0,
        max_keys: int = 10000,
    ) -> None:
        """Set the limits.

        Args:
            max_failures: Failures within `window` seconds that lock a
                key out.
            window: How long a failure counts, in seconds.
            lockout: How long a locked-out key must wait, in seconds.
            max_keys: How many keys each table holds at most.
        """
        self.max_failures = max_failures
        self.window = window
        self.lockout = lockout
        self.max_keys = max_keys
        self._failures: OrderedDict[str, list[float]] = OrderedDict()
        self._locked: OrderedDict[str, float] = OrderedDict()
        self._lock = threading.Lock()

    def locked_for(self, key: str) -> float:
        """Seconds until this key may try again (0 if not locked)."""
        with self._lock:
            until = self._locked.get(key, 0.0)
            remaining = until - time.monotonic()
            if remaining <= 0:
                self._locked.pop(key, None)
                return 0.0
            return remaining

    def failure(self, key: str) -> None:
        """Record a failed attempt."""
        now = time.monotonic()
        with self._lock:
            recent = [
                t for t in self._failures.pop(key, []) if now - t < self.window
            ]
            recent.append(now)
            if len(recent) >= self.max_failures:
                self._locked.pop(key, None)
                self._locked[key] = now + self.lockout
                self._trim(self._locked)
            else:
                self._failures[key] = recent
                self._trim(self._failures)

    def success(self, key: str) -> None:
        """Forget failures after a good login."""
        with self._lock:
            self._failures.pop(key, None)

    def _trim(self, table: OrderedDict) -> None:
        while len(table) > self.max_keys:
            table.popitem(last=False)
