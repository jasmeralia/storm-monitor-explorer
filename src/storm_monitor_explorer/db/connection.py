"""Short-lived read-only SQLite access with transaction deadlines and guarded WAL fallback."""

# pylint: disable=too-few-public-methods,too-many-instance-attributes

from __future__ import annotations

import os
import sqlite3
import time
from collections import OrderedDict
from collections.abc import Callable, Mapping, Sequence
from datetime import UTC, datetime
from pathlib import Path
from threading import RLock, local
from typing import TypeVar
from urllib.parse import quote

from storm_monitor_explorer.config import DEFAULT_SLOW_QUERY_MS
from storm_monitor_explorer.db.mounts import (
    classify_mount,
    is_writable_directory_mount,
    mount_entry_for,
    mount_options_for,
    validate_mount_shape,
    wal_header,
)
from storm_monitor_explorer.db.slow_queries import SlowQueryConnection

T = TypeVar("T")


class ReadOnlyDatabase:
    """Execute reads using mode=ro, query_only, busy timeout and progress deadline."""

    def __init__(  # pylint: disable=too-many-arguments,too-many-positional-arguments
        self,
        path: str | Path,
        busy_timeout_ms: int = 1000,
        query_timeout_ms: int = 2000,
        mountinfo: str | None = None,
        cache_ttl_seconds: int = 60,
        cache_max_entries: int = 256,
        cache_max_rows: int = 25_000,
        *,
        source_key: str = "unknown",
        slow_query_ms: int = DEFAULT_SLOW_QUERY_MS,
    ) -> None:
        if slow_query_ms < 0:
            raise ValueError("slow_query_ms must be non-negative")
        self.path = Path(path)
        self.busy_timeout_ms = busy_timeout_ms
        self.query_timeout_ms = query_timeout_ms
        self.mountinfo = mountinfo
        self.cache_ttl_seconds = cache_ttl_seconds
        self.cache_max_entries = cache_max_entries
        self.cache_max_rows = cache_max_rows
        self.source_key = source_key
        self.slow_query_ms = slow_query_ms
        self._degraded_state = local()
        self._last_success: OrderedDict[str, tuple[float, object]] = OrderedDict()
        self._cache_lock = RLock()
        self._timing_lock = RLock()
        self._last_query_at: str | None = None
        self._query_duration_ewma_ms: float | None = None

    @property
    def last_degraded_reason(self) -> str | None:
        """Return the degraded reason for the current worker thread."""
        return getattr(self._degraded_state, "reason", None)

    @last_degraded_reason.setter
    def last_degraded_reason(self, value: str | None) -> None:
        self._degraded_state.reason = value

    @property
    def last_query_at(self) -> str | None:
        with self._timing_lock:
            return self._last_query_at

    @property
    def query_duration_ewma_ms(self) -> float | None:
        with self._timing_lock:
            return self._query_duration_ewma_ms

    def _connect(self, immutable: bool = False) -> sqlite3.Connection:
        """Open one read-only connection and apply defensive SQLite pragmas."""
        if wal_header(self.path) is True and self.mountinfo is not None:
            mount = validate_mount_shape(self.path, True, self.mountinfo)
            if mount.status != "ok":
                raise sqlite3.OperationalError(mount.reason)
        if (
            wal_header(self.path) is True
            and not immutable
            and self.mountinfo is not None
            and is_writable_directory_mount(self.path, self.mountinfo)
        ):
            raise sqlite3.OperationalError("WAL database requires a read-only directory mount")
        query = "mode=ro" + ("&immutable=1" if immutable else "")
        uri = f"file:{quote(str(self.path.resolve()), safe='/')}?{query}"
        database = sqlite3.connect(
            uri,
            uri=True,
            check_same_thread=False,
            isolation_level=None,
            timeout=self.busy_timeout_ms / 1000,
            factory=SlowQueryConnection if self.slow_query_ms else sqlite3.Connection,
        )
        if isinstance(database, SlowQueryConnection):
            database.source_key = self.source_key
            database.slow_query_ms = self.slow_query_ms
        database.row_factory = sqlite3.Row
        database.execute("PRAGMA query_only = ON")
        database.execute(f"PRAGMA busy_timeout = {self.busy_timeout_ms}")
        database.execute("PRAGMA trusted_schema = OFF")
        return database

    def run_read(
        self, operation: Callable[[sqlite3.Connection], T], cache_key: str | None = None
    ) -> tuple[T, bool]:
        """Run a callback in one bounded snapshot; return value and degraded flag."""
        self.last_degraded_reason = None
        started = time.monotonic()
        try:
            result = self._run_with_connection(operation, immutable=False)
            self._cache_result(cache_key, result)
            return result, False
        except sqlite3.OperationalError as exc:
            stale_result = self._stale_result(cache_key)
            is_locked = "locked" in str(exc).lower() or "busy" in str(exc).lower()
            if stale_result is not None and is_locked:
                self.last_degraded_reason = "source busy, serving possibly stale cached result"
                return stale_result, True
            if not self.can_use_immutable_fallback(exc):
                raise
            result = self._run_with_connection(operation, immutable=True)
            self.last_degraded_reason = "writer offline (immutable read)"
            self._cache_result(cache_key, result)
            return result, True
        finally:
            duration = (time.monotonic() - started) * 1000
            with self._timing_lock:
                self._last_query_at = datetime.now(UTC).isoformat()
                previous = self._query_duration_ewma_ms
                self._query_duration_ewma_ms = (
                    duration if previous is None else 0.2 * duration + 0.8 * previous
                )

    def _cache_result(self, key: str | None, result: T) -> None:
        if key is None:
            return
        result_rows = _cached_row_count(result)
        if result_rows > self.cache_max_rows:
            return
        with self._cache_lock:
            self._last_success.pop(key, None)
            self._last_success[key] = (time.monotonic() + self.cache_ttl_seconds, result)
            self._last_success.move_to_end(key)
            while (
                len(self._last_success) > self.cache_max_entries
                or sum(
                    _cached_row_count(cached_result)
                    for _, cached_result in self._last_success.values()
                )
                > self.cache_max_rows
            ):
                self._last_success.popitem(last=False)

    def _stale_result(self, key: str | None) -> T | None:
        if key is None:
            return None
        with self._cache_lock:
            if key not in self._last_success:
                return None
            expires_at, result = self._last_success[key]
            if time.monotonic() >= expires_at:
                self._last_success.pop(key, None)
                return None
            self._last_success.move_to_end(key)
            return result  # type: ignore[return-value]

    def stale_result(self, key: str | None) -> object | None:
        """Expose a cached read result for a larger snapshot operation's busy fallback."""
        return self._stale_result(key)

    def _run_with_connection(
        self, operation: Callable[[sqlite3.Connection], T], immutable: bool
    ) -> T:
        database = self._connect(immutable=immutable)
        deadline = time.monotonic() + self.query_timeout_ms / 1000
        database.set_progress_handler(lambda: int(time.monotonic() >= deadline), 1000)
        try:
            database.execute("BEGIN")
            result = operation(database)
            database.execute("COMMIT")
            return result
        except sqlite3.DatabaseError:
            if database.in_transaction:
                database.execute("ROLLBACK")
            raise
        finally:
            database.set_progress_handler(None, 0)
            database.close()

    def _can_use_immutable_fallback(self, _error: sqlite3.OperationalError) -> bool:
        is_wal = wal_header(self.path) is True
        wal_exists = Path(f"{self.path}-wal").exists()
        try:
            with self.path.open("rb"):
                main_readable = True
        except OSError:
            main_readable = False
        if self.mountinfo is None:
            safe_mount = not os.access(self.path.parent, os.W_OK)
        else:
            entry = mount_entry_for(self.path, self.mountinfo)
            safe_mount = (
                classify_mount(self.path, self.mountinfo) == "directory"
                and entry is not None
                and entry[2] != "/"
                and "ro" in (mount_options_for(self.path, self.mountinfo) or frozenset())
            )
        return is_wal and main_readable and not wal_exists and safe_mount

    def can_use_immutable_fallback(self, error: sqlite3.OperationalError) -> bool:
        """Expose the guarded WAL fallback decision to source readiness checks."""
        return self._can_use_immutable_fallback(error)


def _cached_row_count(result: object) -> int:
    """Estimate retained rows in a cached page or collection result."""
    if isinstance(result, Mapping):
        for key in ("rows", "items"):
            rows = result.get(key)
            if isinstance(rows, Sequence) and not isinstance(rows, str | bytes):
                return len(rows)
        return len(result)
    if isinstance(result, Sequence) and not isinstance(result, str | bytes):
        return len(result)
    return 1
