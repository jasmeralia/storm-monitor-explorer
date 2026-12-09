"""Time SQLite statements without expanding their bound parameters."""

from __future__ import annotations

import logging
import sqlite3
import time
from collections.abc import Callable, Iterable
from typing import Any, ParamSpec, Self, TypeVar, cast, overload

from storm_monitor_explorer.config import DEFAULT_SLOW_QUERY_MS

LOGGER = logging.getLogger(__name__)
MAX_LOGGED_SQL_BYTES = 2048
P = ParamSpec("P")
T = TypeVar("T")
CursorT = TypeVar("CursorT", bound=sqlite3.Cursor)


class SlowQueryConnection(sqlite3.Connection):
    """Use a timing cursor for SQLite's connection and cursor execute APIs."""

    source_key: str = "unknown"
    slow_query_ms: int = DEFAULT_SLOW_QUERY_MS

    @overload
    def cursor(self, factory: None = None) -> sqlite3.Cursor: ...

    @overload
    def cursor(self, factory: Callable[[sqlite3.Connection], CursorT]) -> CursorT: ...

    def cursor(
        self, factory: Callable[[sqlite3.Connection], sqlite3.Cursor] | None = None
    ) -> sqlite3.Cursor:
        return super().cursor(SlowQueryCursor if factory is None else factory)

    def execute(self, sql: str, parameters: Any = (), /) -> sqlite3.Cursor:
        return self.cursor().execute(sql, parameters)


class SlowQueryCursor(sqlite3.Cursor):
    """Accumulate SQLite call time and warn once per statement at the threshold."""

    _sql: str | None = None
    _elapsed_ns: int = 0

    def execute(self, sql: str, parameters: Any = (), /) -> Self:
        self._sql = sql
        self._elapsed_ns = 0
        return self._timed(super().execute, sql, parameters)

    def executemany(self, sql: str, seq_of_parameters: Iterable[Any], /) -> Self:
        self._sql = None
        return super().executemany(sql, seq_of_parameters)

    def executescript(self, sql_script: str, /) -> sqlite3.Cursor:
        self._sql = None
        return super().executescript(sql_script)

    def fetchone(self) -> Any:
        return self._timed(super().fetchone)

    def fetchmany(self, size: int | None = None) -> list[Any]:
        return self._timed(super().fetchmany, self.arraysize if size is None else size)

    def fetchall(self) -> list[Any]:
        return self._timed(super().fetchall)

    def __next__(self) -> Any:
        return self._timed(super().__next__)

    def _timed(self, operation: Callable[P, T], /, *args: P.args, **kwargs: P.kwargs) -> T:
        sql = self._sql
        if sql is None:
            return operation(*args, **kwargs)
        started = time.perf_counter_ns()
        try:
            return operation(*args, **kwargs)
        finally:
            self._elapsed_ns += time.perf_counter_ns() - started
            database = cast(SlowQueryConnection, self.connection)
            if self._elapsed_ns >= database.slow_query_ms * 1_000_000:
                self._sql = None
                template = " ".join(sql.split())
                encoded = template.encode("utf-8", errors="backslashreplace")
                if len(encoded) > MAX_LOGGED_SQL_BYTES:
                    template = encoded[: MAX_LOGGED_SQL_BYTES - 3].decode("utf-8", "ignore") + "..."
                LOGGER.warning(
                    "slow SQLite query: %s",
                    template,
                    extra={
                        "source": database.source_key,
                        "duration_ms": round(self._elapsed_ns / 1_000_000, 2),
                    },
                )
