"""Build a registry containing only configured source databases."""

from __future__ import annotations

from storm_monitor_explorer.config import Settings
from storm_monitor_explorer.sources.adult import SCHEMA as ADULT_SCHEMA
from storm_monitor_explorer.sources.base import SourceDefinition, SQLiteSource
from storm_monitor_explorer.sources.trakt import SCHEMA as TRAKT_SCHEMA
from storm_monitor_explorer.sources.wishlists import SCHEMA as WISHLISTS_SCHEMA


def build_registry(settings: Settings, mountinfo: str | None = None) -> dict[str, SQLiteSource]:
    """Create read-only adapters for configured database paths."""
    mountinfo_unavailable = False
    if mountinfo is None:
        try:
            mountinfo = settings.mountinfo_path.read_text(encoding="utf-8")
        except OSError:
            mountinfo = ""
            mountinfo_unavailable = True
    definitions = (
        (
            "wishlists",
            settings.wishlist_db_path,
            WISHLISTS_SCHEMA,
            False,
            settings.wishlist_stale_after_hours,
        ),
        ("trakt", settings.trakt_db_path, TRAKT_SCHEMA, False, settings.trakt_stale_after_hours),
        (
            "adult",
            settings.adult_db_path,
            ADULT_SCHEMA,
            True,
            settings.adult_price_stale_after_hours,
        ),
    )
    return {
        key: SQLiteSource(
            SourceDefinition(
                key,
                path,
                spec,
                expected_wal,
                settings.db_busy_timeout_ms,
                settings.query_timeout_ms,
                settings.cache_ttl_seconds,
                settings.cache_max_entries,
                stale_after_hours,
                slow_query_ms=settings.slow_query_ms,
            ),
            mountinfo,
            mountinfo_unavailable=mountinfo_unavailable,
        )
        for key, path, spec, expected_wal, stale_after_hours in definitions
        if path is not None
    }
