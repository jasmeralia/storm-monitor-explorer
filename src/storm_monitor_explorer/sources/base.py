"""Common source status model and read-only schema inspection."""

# pylint: disable=too-few-public-methods,too-many-instance-attributes,too-many-locals,too-many-return-statements

from __future__ import annotations

import sqlite3
import time
from collections.abc import Callable, Iterator
from contextlib import contextmanager, suppress
from dataclasses import dataclass, field
from datetime import UTC, datetime
from pathlib import Path
from threading import RLock, local
from typing import TypeVar, cast

from storm_monitor_explorer.config import DEFAULT_SLOW_QUERY_MS
from storm_monitor_explorer.db.cache import SnapshotCache, SnapshotToken, snapshot_token
from storm_monitor_explorer.db.connection import ReadOnlyDatabase, _cached_row_count
from storm_monitor_explorer.db.mounts import (
    has_hot_rollback_journal,
    shared_directory_file_count,
    validate_mount_shape,
    wal_header,
)
from storm_monitor_explorer.db.schema import (
    SchemaResult,
    SchemaSpec,
    classify_schema,
    inspect_schema,
)

T = TypeVar("T")


def _newest_observation_at(database: sqlite3.Connection) -> tuple[object, ...] | None:
    """Read the newest wishlist observation through its timestamp index."""
    return cast(
        tuple[object, ...] | None,
        database.execute(
            "SELECT observed_at FROM item_observations "
            "WHERE observed_at<>'' ORDER BY observed_at DESC LIMIT 1"
        ).fetchone(),
    )


@dataclass(frozen=True)
class SourceStatus:
    """Readiness data safe for the authenticated status page."""

    key: str
    enabled: bool
    path_basename: str
    status: str
    reason: str = ""
    journal_mode: str = "unknown"
    fingerprint: str = ""
    schema_label: str | None = None
    capabilities: frozenset[str] = frozenset()
    missing_features: dict[str, list[str]] = field(default_factory=dict)
    warning: str = ""
    version: int = 0
    last_checked: str = ""
    snapshot_token_age_seconds: int | None = None
    latest_data_timestamp: str | None = None
    freshness: str = "unknown"
    stale_collections: dict[str, int] = field(default_factory=dict)
    last_query_at: str | None = None
    query_duration_ewma_ms: float | None = None

    def as_dict(self) -> dict[str, object]:
        """Serialize status without exposing the configured absolute path."""
        return {
            "enabled": self.enabled,
            "path_basename": self.path_basename,
            "status": self.status,
            "reason": self.reason,
            "warning": self.warning,
            "journal_mode": self.journal_mode,
            "schema": {
                "fingerprint": self.fingerprint or None,
                "label": self.schema_label,
                "capabilities": sorted(self.capabilities),
                "missing_features": self.missing_features,
            },
            "latest_data_timestamp": self.latest_data_timestamp,
            "freshness": self.freshness,
            "stale_collections": self.stale_collections,
            "last_query_at": self.last_query_at,
            "query_duration_ewma_ms": self.query_duration_ewma_ms,
            "snapshot_token_age_seconds": self.snapshot_token_age_seconds,
        }


@dataclass(frozen=True)
class SourceDefinition:
    """Configuration and schema contract for one source."""

    key: str
    path: Path
    spec: SchemaSpec
    expected_wal: bool = False
    busy_timeout_ms: int = 1000
    query_timeout_ms: int = 2000
    cache_ttl_seconds: int = 60
    cache_max_entries: int = 256
    stale_after_hours: int = 48
    slow_query_ms: int = DEFAULT_SLOW_QUERY_MS


class SQLiteSource:
    """Read-only schema inspector for one configured source database."""

    def __init__(
        self, definition: SourceDefinition, mountinfo: str, *, mountinfo_unavailable: bool = False
    ) -> None:
        self.definition = definition
        self.mountinfo = mountinfo
        self.mountinfo_unavailable = mountinfo_unavailable
        self.reader = ReadOnlyDatabase(
            definition.path,
            busy_timeout_ms=definition.busy_timeout_ms,
            query_timeout_ms=definition.query_timeout_ms,
            mountinfo=mountinfo,
            cache_ttl_seconds=definition.cache_ttl_seconds,
            cache_max_entries=definition.cache_max_entries,
            source_key=definition.key,
            slow_query_ms=definition.slow_query_ms,
        )
        self.schema_cache: SnapshotCache[SchemaResult] = SnapshotCache(
            definition.cache_ttl_seconds, definition.cache_max_entries
        )
        self.status_cache: SnapshotCache[SourceStatus] = SnapshotCache(
            definition.cache_ttl_seconds, definition.cache_max_entries
        )
        self.freshness_cache: SnapshotCache[tuple[str | None, str, dict[str, int]]] = SnapshotCache(
            definition.cache_ttl_seconds, definition.cache_max_entries
        )
        self.query_cache: SnapshotCache[object] = SnapshotCache(
            definition.cache_ttl_seconds, definition.cache_max_entries
        )
        self._export_state = local()
        self._version_lock = RLock()
        self._version_database: sqlite3.Connection | None = None

    @contextmanager
    def export_snapshot(self) -> Iterator[None]:
        """Keep all export page reads inside one read-only SQLite snapshot."""
        if getattr(self._export_state, "database", None) is not None:
            yield
            return
        database = self.reader._connect()  # pylint: disable=protected-access
        deadline = time.monotonic() + self.definition.query_timeout_ms / 1000
        database.set_progress_handler(lambda: int(time.monotonic() >= deadline), 1000)
        try:
            database.execute("BEGIN")
            self._export_state.database = database
            yield
            database.execute("COMMIT")
        except BaseException:
            if database.in_transaction:
                database.execute("ROLLBACK")
            raise
        finally:
            self._export_state.database = None
            database.set_progress_handler(None, 0)
            database.close()

    def read_cached(
        self,
        key: str,
        operation: Callable[[sqlite3.Connection], T],
        *,
        force_read: bool = False,
    ) -> tuple[T, bool]:
        """Reuse a bounded query result only while the database snapshot token matches."""
        snapshot = getattr(self._export_state, "database", None)
        if snapshot is not None:
            try:
                return operation(snapshot), False
            except sqlite3.OperationalError as exc:
                is_locked = "locked" in str(exc).lower() or "busy" in str(exc).lower()
                stale = self.reader.stale_result(key) if is_locked else None
                if stale is None:
                    raise
                self.reader.last_degraded_reason = (
                    "source busy, serving possibly stale cached result"
                )
                return cast(T, stale), True
        try:
            token = self._snapshot_token()
        except (OSError, sqlite3.OperationalError):
            token = None
        if token is not None and not force_read:
            cached = self.query_cache.get(key, token)
            if cached is not None:
                return cast(T, cached), False
        result, degraded = self.reader.run_read(operation, cache_key=key)
        if (
            token is not None
            and not degraded
            and _cached_row_count(result) <= self.reader.cache_max_rows
        ):
            self.query_cache.set(key, token, result)
        return result, degraded

    def read_uncached(self, operation: Callable[[sqlite3.Connection], T]) -> tuple[T, bool]:
        """Run a read without retaining its result in the per-source query cache."""
        snapshot = getattr(self._export_state, "database", None)
        if snapshot is not None:
            return operation(snapshot), False
        return self.reader.run_read(operation)

    def _snapshot_token(self, *, immutable: bool = False) -> SnapshotToken:
        """Read data_version on a stable connection so commits by other connections are visible."""
        if immutable:
            database = self.reader._connect(immutable=True)  # pylint: disable=protected-access
            try:
                version = int(database.execute("PRAGMA data_version").fetchone()[0])
            finally:
                database.close()
            return snapshot_token(self.definition.path, version)
        with self._version_lock:
            try:
                if self._version_database is None:
                    self._version_database = self.reader._connect()  # pylint: disable=protected-access
                version = int(self._version_database.execute("PRAGMA data_version").fetchone()[0])
                return snapshot_token(self.definition.path, version)
            except (OSError, sqlite3.Error):
                if self._version_database is not None:
                    with suppress(sqlite3.Error):
                        self._version_database.close()
                    self._version_database = None
                raise

    def status(self) -> SourceStatus:  # pylint: disable=too-many-branches,too-many-statements
        """Return a single-source status while hiding its absolute configured path."""
        path = self.definition.path
        if not path.is_file():
            return SourceStatus(
                self.definition.key, True, path.name, "unavailable", "database file is unavailable"
            )
        wal = wal_header(path)
        if wal is None:
            return SourceStatus(
                self.definition.key, True, path.name, "unavailable", "database header is unreadable"
            )
        mount = validate_mount_shape(path, wal, self.mountinfo)
        if mount.status != "ok":
            return SourceStatus(
                self.definition.key,
                True,
                path.name,
                mount.status,
                mount.reason,
                "wal" if wal else "delete",
                warning=mount.warning,
            )
        try:
            token = self._snapshot_token()
        except (OSError, sqlite3.OperationalError) as exc:
            if (
                isinstance(exc, sqlite3.OperationalError)
                and "readonly" in str(exc).lower()
                and has_hot_rollback_journal(path)
            ):
                return SourceStatus(
                    self.definition.key,
                    True,
                    path.name,
                    "degraded",
                    "recovery pending (writer must reopen database)",
                    "wal" if wal else "delete",
                )
            if isinstance(exc, sqlite3.OperationalError) and self.reader.can_use_immutable_fallback(
                exc
            ):
                try:
                    token = self._snapshot_token(immutable=True)
                except (OSError, sqlite3.Error):
                    return SourceStatus(
                        self.definition.key,
                        True,
                        path.name,
                        "unavailable",
                        "database file is unavailable",
                        "wal" if wal else "delete",
                    )
            else:
                if isinstance(exc, sqlite3.OperationalError) and any(
                    word in str(exc).lower() for word in ("busy", "locked")
                ):
                    return SourceStatus(
                        self.definition.key,
                        True,
                        path.name,
                        "busy",
                        "source busy; retrying",
                        "wal" if wal else "delete",
                    )
                return SourceStatus(
                    self.definition.key,
                    True,
                    path.name,
                    "unavailable",
                    "database file is unavailable",
                )
        cached_status = self.status_cache.get("status", token)
        if cached_status is not None:
            return cached_status
        cached_schema = self.schema_cache.get("schema", token)

        def inspect(database: sqlite3.Connection) -> tuple[SchemaResult, str, int]:
            schema_result = cached_schema or classify_schema(database, self.definition.spec)
            if cached_schema is None:
                self.schema_cache.set("schema", token, schema_result)
            journal_mode_row = database.execute("PRAGMA journal_mode").fetchone()
            version_row = database.execute("PRAGMA user_version").fetchone()
            return schema_result, str(journal_mode_row[0]).lower(), int(version_row[0])

        try:
            export_database = getattr(self._export_state, "database", None)
            if export_database is not None:
                result, was_degraded = inspect(export_database), False
            else:
                result, was_degraded = self.reader.run_read(inspect, cache_key="status")
        except (OSError, sqlite3.DatabaseError) as exc:
            if (
                isinstance(exc, sqlite3.OperationalError)
                and "readonly" in str(exc).lower()
                and has_hot_rollback_journal(path)
            ):
                return SourceStatus(
                    self.definition.key,
                    True,
                    path.name,
                    "degraded",
                    "recovery pending (writer must reopen database)",
                    "wal" if wal else "delete",
                )
            reason = (
                "database is busy"
                if "locked" in str(exc).lower() or "busy" in str(exc).lower()
                else "database is unreadable"
            )
            cached_error = "source busy; retrying"
            if reason == "database is busy":
                return SourceStatus(
                    self.definition.key,
                    True,
                    path.name,
                    "busy",
                    cached_error,
                    "wal" if wal else "delete",
                )
            return SourceStatus(
                self.definition.key,
                True,
                path.name,
                "busy" if reason == "database is busy" else "unavailable",
                reason,
                "wal" if wal else "delete",
            )
        schema_result, journal_mode, user_version = result
        status = schema_result.status
        reason = schema_issue(schema_result)
        if was_degraded and status in {"ok", "ok_unrecognized"}:
            reason = self.reader.last_degraded_reason or "database read fallback is active"
            status = "busy" if reason.startswith("source busy") else "degraded"
        if self.definition.expected_wal != wal and status not in {"incompatible", "unavailable"}:
            status = "incompatible"
            reason = "database journal mode does not match the configured source"
        warning = mount.warning
        if self.mountinfo_unavailable:
            warning = "mount information unavailable; mount shape could not be verified"
        if mount.shape == "directory":
            other_files = shared_directory_file_count(path)
            if other_files:
                warning = (
                    f"DB directory is shared with {other_files} other files; "
                    "consider a dedicated directory"
                )
        if user_version:
            reason = (
                f"{reason}; user_version={user_version}"
                if reason
                else f"user_version={user_version}"
            )
        missing = {
            name: sorted(columns) for name, columns in schema_result.missing_optional.items()
        }
        latest_snapshot_mtime = path.stat().st_mtime
        wal_path = Path(f"{path}-wal")
        with suppress(OSError):
            latest_snapshot_mtime = max(latest_snapshot_mtime, wal_path.stat().st_mtime)
        snapshot_age = max(0, int(time.time() - latest_snapshot_mtime))
        latest_timestamp, freshness, stale_collections = self._freshness_details(token)
        current_status = SourceStatus(
            self.definition.key,
            True,
            path.name,
            status,
            reason,
            journal_mode,
            schema_result.fingerprint,
            schema_result.label,
            schema_result.capabilities,
            missing,
            warning,
            user_version,
            datetime.now(UTC).isoformat(),
            snapshot_age,
            latest_timestamp,
            freshness,
            stale_collections,
            self.reader.last_query_at,
            self.reader.query_duration_ewma_ms,
        )
        self.status_cache.set("status", token, current_status)
        return current_status

    def _freshness_details(self, token: SnapshotToken) -> tuple[str | None, str, dict[str, int]]:  # pylint: disable=too-many-branches,too-many-statements
        """Read bounded latest timestamps and stale collection counts without paths."""
        cached = self.freshness_cache.get("freshness", token)
        if cached is not None:
            return cached
        cutoff = datetime.now(UTC).timestamp() - self.definition.stale_after_hours * 3600

        def inspect(  # pylint: disable=too-many-branches
            database: sqlite3.Connection,
        ) -> tuple[str | None, list[tuple[str, str | None]]]:
            tables = inspect_schema(database)
            group_cols: tuple[str, ...]
            if self.definition.key == "wishlists":
                table, time_col, group_cols = "items", "last_seen", ("platform", "wishlist_id")
            elif self.definition.key == "trakt":
                table, time_col, group_cols = "watchlist_items", "last_seen_at", ()
            else:
                table, time_col, group_cols = "seen_items", "first_seen_at", ("site_name",)
            columns = tables.get(table, {})
            if self.definition.key == "adult" and "price_checked_at" in columns:
                time_col = "price_checked_at"
            if time_col not in columns:
                return None, []
            time_expression = f"MAX(NULLIF(\"{time_col}\",''))"
            has_history = "item_observations" in tables and self.definition.key == "wishlists"
            if has_history:
                history_cols = tables["item_observations"]
                if {"observed_at", "platform", "wishlist_id"}.issubset(history_cols):
                    fallback = (
                        "(SELECT o.observed_at FROM item_observations o "
                        "WHERE o.platform=items.platform AND o.wishlist_id=items.wishlist_id "
                        "AND o.observed_at<>'' ORDER BY o.observed_at DESC LIMIT 1)"
                    )
                    time_expression = f"COALESCE({time_expression}, {fallback})"
            latest = database.execute(f'SELECT {time_expression} FROM "{table}"').fetchone()[0]
            timestamp_candidates = {
                "wishlists": (
                    ("items", "last_seen"),
                    ("events", "ts"),
                    ("item_observations", "observed_at"),
                ),
                "trakt": (
                    ("watchlist_items", "last_seen_at"),
                    ("price_history", "observed_at"),
                    ("notification_log", "notified_at"),
                ),
                "adult": (
                    ("site_scan_state", "last_success_at"),
                    ("seen_items", "last_scanned_at"),
                    ("seen_items", "price_checked_at"),
                    ("seen_items", "notified_at"),
                    ("seen_items", "first_seen_at"),
                    ("price_observations", "observed_at"),
                ),
            }[self.definition.key]
            stamps: list[str] = []
            for candidate_table, candidate_column in timestamp_candidates:
                if candidate_column in tables.get(candidate_table, {}):
                    row = cast(
                        tuple[object, ...] | None,
                        (
                            _newest_observation_at(database)
                            if candidate_table == "item_observations"
                            and candidate_column == "observed_at"
                            else database.execute(
                                f"SELECT MAX(NULLIF(\"{candidate_column}\",'')) "
                                f'FROM "{candidate_table}"'
                            ).fetchone()
                        ),
                    )
                    if row is not None and row[0]:
                        stamps.append(str(row[0]))
            if stamps:
                valid_stamps: list[tuple[datetime, str]] = []
                for stamp in stamps:
                    try:
                        valid_stamps.append((parse_timestamp(stamp), stamp))
                    except (ValueError, OverflowError):
                        continue
                latest = max(valid_stamps, key=lambda pair: pair[0])[1] if valid_stamps else None
            if not group_cols:
                return (str(latest) if latest else None), []
            available_groups = [column for column in group_cols if column in columns]
            if not available_groups:
                return (str(latest) if latest else None), []
            group_sql = ", ".join(f'"{column}"' for column in available_groups)
            group_time_expr = f"MAX(NULLIF(\"{time_col}\",''))"
            if self.definition.key == "adult" and "pricing_model" in columns:
                # Subscription freshness is the site's successful-scan heartbeat when the
                # database records one. A site without a heartbeat row is stale, not fresh.
                heartbeat_columns = tables.get("site_scan_state", {})
                if {"site_name", "last_success_at"}.issubset(heartbeat_columns):
                    subscription_time = (
                        "(SELECT NULLIF(s.\"last_success_at\",'') FROM site_scan_state s "
                        'WHERE s.site_name = "seen_items"."site_name")'
                    )
                else:
                    subscription_time = (
                        "COALESCE(NULLIF(\"notified_at\",''),NULLIF(\"first_seen_at\",''))"
                        if {"notified_at", "first_seen_at"}.issubset(columns)
                        else "NULLIF(\"first_seen_at\",'')"
                        if "first_seen_at" in columns
                        else "NULL"
                    )
                price_time = (
                    "NULLIF(\"price_checked_at\",'')" if "price_checked_at" in columns else "NULL"
                )
                group_time_expr = (
                    f"MAX(CASE WHEN COALESCE(pricing_model,'subscription')='subscription' "
                    f"THEN {subscription_time} ELSE {price_time} END)"
                )
            rows = database.execute(
                f"SELECT {group_sql}, COALESCE({group_time_expr},"
                + (
                    "(SELECT o.observed_at FROM item_observations o "
                    "WHERE o.platform=items.platform AND o.wishlist_id=items.wishlist_id "
                    "AND o.observed_at<>'' ORDER BY o.observed_at DESC LIMIT 1)"
                    if has_history
                    and {"observed_at", "platform", "wishlist_id"}.issubset(
                        tables["item_observations"]
                    )
                    else "NULL"
                )
                + ") "
                f'FROM "{table}" GROUP BY {group_sql} LIMIT 10000'
            ).fetchall()
            return (str(latest) if latest else None), [
                ("/".join(str(value) for value in row[:-1]), str(row[-1]) if row[-1] else None)
                for row in rows
            ]

        try:
            latest, groups = self.reader.run_read(inspect, cache_key="status-freshness")[0]
        except (OSError, sqlite3.DatabaseError):
            return None, "unknown", {}
        stale: dict[str, int] = {}
        for name, timestamp in groups:
            try:
                is_stale = not timestamp or parse_timestamp(timestamp).timestamp() < cutoff
            except (ValueError, OverflowError):
                is_stale = True
            if is_stale:
                stale[name] = stale.get(name, 0) + 1
        try:
            verdict = (
                "unknown"
                if not latest
                else ("stale" if parse_timestamp(latest).timestamp() < cutoff else "fresh")
            )
        except (ValueError, OverflowError):
            verdict = "unknown"
        result = (latest, verdict, stale)
        self.freshness_cache.set("freshness", token, result)
        return result


def parse_timestamp(value: str) -> datetime:
    """Parse source timestamps as UTC when the monitor stored SQLite naive time."""
    parsed = datetime.fromisoformat(value.replace("Z", "+00:00"))
    return parsed.replace(tzinfo=UTC) if parsed.tzinfo is None else parsed.astimezone(UTC)


def schema_issue(result: SchemaResult) -> str:
    """Format missing required names without including paths or database values."""
    if result.status != "incompatible":
        return ""
    missing = ", ".join(
        f"{table} ({', '.join(sorted(columns))})"
        for table, columns in sorted(result.missing_required.items())
    )
    return f"required schema missing: {missing}"
