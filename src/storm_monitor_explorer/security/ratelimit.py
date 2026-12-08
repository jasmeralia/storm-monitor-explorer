"""In-memory sliding-window limits for the single-operator login form."""

from __future__ import annotations

import time
from collections import deque
from threading import RLock


class LoginRateLimiter:  # pylint: disable=too-many-instance-attributes
    """Track failed login attempts per client and across the whole application."""

    def __init__(self, limit: int = 5, window_seconds: int = 60, global_limit: int = 30) -> None:
        self.limit = limit
        self.window_seconds = window_seconds
        self.global_limit = global_limit
        self._clients: dict[str, deque[float]] = {}
        self.max_clients = 4096
        self._all: deque[float] = deque()
        self._operations = 0
        self._lock = RLock()

    @staticmethod
    def _expire(entries: deque[float], cutoff: float) -> None:
        while entries and entries[0] <= cutoff:
            entries.popleft()

    def allowed(self, client: str, now: float | None = None) -> bool:
        """Return whether another attempt is allowed now."""
        with self._lock:
            current = time.monotonic() if now is None else now
            cutoff = current - self.window_seconds
            self._prune(cutoff)
            client_entries = self._clients.get(client, deque())
            self._expire(client_entries, cutoff)
            self._expire(self._all, cutoff)
            return len(client_entries) < self.limit and len(self._all) < self.global_limit

    def record_failure(self, client: str, now: float | None = None) -> None:
        """Record a rejected credential attempt."""
        with self._lock:
            current = time.monotonic() if now is None else now
            self._prune(current - self.window_seconds)
            if client not in self._clients and len(self._clients) >= self.max_clients:
                self._clients.pop(next(iter(self._clients)))
            self._clients.setdefault(client, deque()).append(current)
            self._all.append(current)

    def _prune(self, cutoff: float) -> None:
        """Remove expired entries and empty client buckets to keep memory bounded."""
        self._expire(self._all, cutoff)
        self._operations += 1
        if self._operations % 64:
            return
        for client, entries in tuple(self._clients.items()):
            if entries and entries[-1] <= cutoff:
                del self._clients[client]

    def retry_after(self, client: str, now: float | None = None) -> int:
        """Seconds until the oldest client or global attempt expires."""
        with self._lock:
            current = time.monotonic() if now is None else now
            entries = self._clients.get(client, deque())
            oldest = min(([entries[0]] if entries else []) + ([self._all[0]] if self._all else []))
            return max(1, int(oldest + self.window_seconds - current + 0.999))

    def reset(self, client: str) -> None:
        """Clear failures after a successful authentication."""
        with self._lock:
            self._clients.pop(client, None)
