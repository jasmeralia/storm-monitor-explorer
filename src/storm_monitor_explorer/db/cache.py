"""Bounded LRU caches invalidated by database snapshot tokens."""

from __future__ import annotations

import time
from collections import OrderedDict
from dataclasses import dataclass
from pathlib import Path
from threading import RLock
from typing import Generic, TypeVar

T = TypeVar("T")


@dataclass(frozen=True)
class SnapshotToken:
    """Filesystem identity plus SQLite's per-connection data version."""

    database_mtime_ns: int
    database_size: int
    wal_mtime_ns: int
    wal_size: int
    data_version: int


def snapshot_token(path: str | Path, data_version: int = 0) -> SnapshotToken:
    """Build a token from the database and its visible WAL sidecar."""
    database_path = Path(path)
    database_stat = database_path.stat()
    wal_path = Path(f"{database_path}-wal")
    try:
        wal_stat = wal_path.stat()
        wal_mtime_ns, wal_size = wal_stat.st_mtime_ns, wal_stat.st_size
    except OSError:
        wal_mtime_ns, wal_size = 0, 0
    return SnapshotToken(
        database_stat.st_mtime_ns, database_stat.st_size, wal_mtime_ns, wal_size, data_version
    )


class SnapshotCache(Generic[T]):
    """Small bounded cache that drops values when their database token changes."""

    def __init__(self, ttl_seconds: int = 60, max_entries: int = 256) -> None:
        self.ttl_seconds = ttl_seconds
        self.max_entries = max_entries
        self._values: OrderedDict[str, tuple[SnapshotToken, float, T]] = OrderedDict()
        self._lock = RLock()

    def get(self, key: str, token: SnapshotToken) -> T | None:
        """Return a value only when its snapshot and TTL still match."""
        with self._lock:
            entry = self._values.get(key)
            if entry is None:
                return None
            saved_token, expires_at, value = entry
            if saved_token != token or time.monotonic() >= expires_at:
                self._values.pop(key, None)
                return None
            self._values.move_to_end(key)
            return value

    def set(self, key: str, token: SnapshotToken, value: T) -> None:
        """Store a snapshot result and evict least-recently-used entries over the cap."""
        with self._lock:
            now = time.monotonic()
            for expired_key in [
                cached_key
                for cached_key, (_, expires_at, _) in self._values.items()
                if now >= expires_at
            ]:
                self._values.pop(expired_key, None)
            self._values[key] = (token, time.monotonic() + self.ttl_seconds, value)
            self._values.move_to_end(key)
            while len(self._values) > self.max_entries:
                self._values.popitem(last=False)

    def __len__(self) -> int:
        with self._lock:
            return len(self._values)
