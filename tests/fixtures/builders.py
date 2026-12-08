"""Source: see docs/FIXTURES.md. Deterministic synthetic SQLite database builders."""

from __future__ import annotations

import sqlite3
from pathlib import Path
from typing import Any

SCHEMA_DIR = Path(__file__).parent / "schemas"


def _create(path: Path, schema: str) -> sqlite3.Connection:
    path.parent.mkdir(parents=True, exist_ok=True)
    connection = sqlite3.connect(path)
    connection.executescript((SCHEMA_DIR / schema).read_text(encoding="utf-8"))
    return connection


def _insert(connection: sqlite3.Connection, table: str, values: dict[str, Any]) -> None:
    columns = {row[1] for row in connection.execute(f"PRAGMA table_info({table})")}
    selected = {key: value for key, value in values.items() if key in columns}
    if not selected:
        return
    names = ", ".join(selected)
    placeholders = ", ".join("?" for _ in selected)
    connection.execute(
        f"INSERT OR IGNORE INTO {table} ({names}) VALUES ({placeholders})", tuple(selected.values())
    )


def build_wishlist_db(
    path: str | Path, variant: str = "current", items: list[dict[str, Any]] | None = None
) -> Path:
    """Build a wishlist DB containing synthetic values and edge cases."""
    target = Path(path)
    connection = _create(target, f"wishlists_{variant}.sql")
    default_items: list[dict[str, Any]] = [
        {
            "platform": "example_store",
            "wishlist_id": "LIST0001",
            "item_id": "ITEM0001",
            "name": "Item 0001",
            "price_cents": 1200,
            "currency": "USD",
            "product_url": "https://example.test/item/0001",
            "image_url": "https://example.test/image/0001.png",
            "available": 1,
            "first_seen": "2025-01-01T00:00:00+00:00",
            "last_seen": "2026-12-02T00:00:00+00:00",
            "binding": "Paperback",
            "compare_at_price_cents": 2400,
        },
        {
            "platform": "example_registry",
            "wishlist_id": "https://example.test/person/placeholder",
            "item_id": "ITEM0002",
            "name": "Item 0002",
            "price_cents": -1,
            "currency": "USD",
            "product_url": "javascript:alert(1)",
            "available": 0,
            "first_seen": "2026-09-01T00:00:00+00:00",
            "last_seen": "2026-09-01T00:00:00+00:00",
            "binding": "",
            "compare_at_price_cents": -1,
        },
    ]
    for row in items if items is not None else default_items:
        _insert(connection, "items", row)
    _insert(
        connection,
        "events",
        {
            "ts": "2024-12-01T00:00:00+00:00",
            "platform": "example_store",
            "wishlist_id": "LIST0001",
            "event_type": "added",
            "item_id": "ITEM0001",
            "name": "Item 0001",
            "from_price_cents": None,
            "to_price_cents": 2400,
            "run_id": "synthetic-run",
            "cycle_id": "synthetic-cycle-1",
        },
    )
    _insert(
        connection,
        "events",
        {
            "ts": "2025-01-01T00:00:00+00:00",
            "platform": "example_store",
            "wishlist_id": "LIST0001",
            "event_type": "added",
            "item_id": "ITEM0001",
            "name": "Item 0001",
            "to_price_cents": 2400,
            "cycle_id": "synthetic-cycle-1",
        },
    )
    _insert(
        connection,
        "events",
        {
            "ts": "2026-10-01T00:00:00+00:00",
            "platform": "example_store",
            "wishlist_id": "LIST0001",
            "event_type": "price_change",
            "item_id": "ITEM0001",
            "name": "Item 0001",
            "from_price_cents": 2400,
            "to_price_cents": 1200,
        },
    )
    _insert(
        connection,
        "item_observations",
        {
            "observed_at": "2026-12-02T00:00:00+00:00",
            "platform": "example_store",
            "wishlist_id": "LIST0001",
            "item_id": "ITEM0001",
            "name": "Item 0001",
            "price_cents": 1200,
            "currency": "USD",
            "available": 1,
            "present": 1,
            "binding": "Paperback",
            "compare_at_price_cents": 2400,
            "cycle_id": "synthetic-cycle-2",
        },
    )
    _insert(
        connection,
        "item_observations",
        {
            "observed_at": "2026-12-02T00:00:00+00:00",
            "platform": "example_registry",
            "wishlist_id": "https://example.test/person/placeholder",
            "item_id": "REMOVED0001",
            "name": "Item absent",
            "price_cents": None,
            "present": 0,
        },
    )
    connection.commit()
    connection.close()
    return target


def build_trakt_db(path: str | Path, variant: str = "current") -> Path:
    """Build a synthetic Trakt DB, including superseded offers and alerts."""
    target = Path(path)
    if variant == "no_watchlist":
        connection = _create(target, "trakt_legacy.sql")
        connection.execute("DROP TABLE watchlist_items")
    else:
        connection = _create(target, f"trakt_{variant}.sql")
    if variant not in {"broken", "no_watchlist"}:
        for row in (
            {
                "trakt_id": 1001,
                "media_type": "movie",
                "title": "Title 0001",
                "year": 2024,
                "trakt_slug": "title-0001",
                "tmdb_id": 2001,
                "listed_at": "2025-01-01T00:00:00Z",
                "in_watchlist": 1,
                "in_collection": 0,
                "justwatch_url": "https://example.test/title/0001",
                "first_seen_at": "2025-01-01T00:00:00Z",
                "last_seen_at": "2026-12-02T00:00:00Z",
            },
            {
                "trakt_id": 1002,
                "media_type": "show",
                "title": "Title 0002",
                "year": 2020,
                "listed_at": None,
                "in_watchlist": 0,
                "in_collection": 1,
                "first_seen_at": "2025-04-01T00:00:00Z",
                "last_seen_at": "2026-12-02T00:00:00Z",
            },
        ):
            _insert(connection, "watchlist_items", row)
        for quality, price, stamp in (
            ("HD", 12.0, "2026-10-01T00:00:00Z"),
            ("UHD", 4.0, "2026-12-02T00:00:00Z"),
        ):
            _insert(
                connection,
                "price_history",
                {
                    "trakt_id": 1001,
                    "media_type": "movie",
                    "quality": quality,
                    "price": price,
                    "currency": "USD",
                    "observed_at": stamp,
                },
            )
        _insert(
            connection,
            "notification_log",
            {
                "trakt_id": 1001,
                "media_type": "movie",
                "quality": "UHD",
                "notified_at": "2026-11-01T00:00:00Z",
                "price": 5.0,
                "original_price": 0.0,
            },
        )
    connection.commit()
    connection.close()
    return target


def build_adult_db(path: str | Path, variant: str = "current") -> Path:
    """Build synthetic adult-source rows across metadata and pricing schema variants."""
    target = Path(path)
    schema_variant = "current" if variant in {"current", "pricing_history"} else variant
    connection = _create(target, f"adult_{schema_variant}.sql")
    connection.execute("PRAGMA journal_mode=WAL")
    if variant in {"current", "pricing_history"}:
        connection.executemany(
            "INSERT INTO schema_version (version) VALUES (?)", ((1,), (2,), (3,), (4,), (5,))
        )
    elif variant == "v4":
        connection.executemany(
            "INSERT INTO schema_version (version) VALUES (?)", ((1,), (2,), (3,), (4,))
        )
    elif variant == "v3":
        connection.executemany(
            "INSERT INTO schema_version (version) VALUES (?)", ((1,), (2,), (3,))
        )
    elif variant in {"migrated", "pricing"}:
        connection.executemany("INSERT INTO schema_version (version) VALUES (?)", ((1,), (2,)))
    if variant not in {"broken", "legacy"}:
        rows = [
            {
                "site_name": "Example Subscription",
                "item_id": "https://example.test/videos/subscription-0001",
                "title": "Video 0001",
                "url": "https://example.test/videos/subscription-0001",
                "thumbnail_url": "https://example.test/thumb/0001.jpg",
                "performers": '["Performer A"]',
                "tags": '["tag-a", "tag-b"]',
                "duration": "1:05:30",
                "video_type": "Full video",
                "price": None,
                "first_seen_at": "2026-11-25 00:00:00",
                "notified_at": "2026-11-25 00:01:00",
                "description": "Synthetic description\nSecond line",
                "video_id": "3001",
                "pricing_model": "subscription",
                "first_price_cents": None,
                "current_price_cents": None,
                "list_price_cents": None,
                "price_checked_at": None,
            },
            {
                "site_name": "Example Purchase",
                "item_id": "https://example.test/video/3002-first-slug",
                "title": "Video 0002",
                "url": "https://example.test/video/3002-first-slug",
                "performers": "not-json",
                "tags": "not-json",
                "duration": "20:15",
                "video_type": "Clip",
                "creator": "Creator A",
                "price": "12.00",
                "first_seen_at": "2026-11-20 12:00:00",
                "notified_at": None,
                "video_id": "3003",
                "pricing_model": "per_video",
                "first_price_cents": 2000,
                "current_price_cents": 1000,
                "list_price_cents": 1500,
                "price_checked_at": "2026-11-25 00:00:00",
            },
            {
                "site_name": "Example Purchase",
                "item_id": "https://example.test/video/3002-second-slug",
                "title": "Video 0002 duplicate slug",
                "url": "javascript:alert(1)",
                "tags": '["tag-a"]',
                "duration": "bad-duration",
                "creator": "Creator A",
                "price": "10.00",
                "first_seen_at": "2026-11-20 12:00:00",
                "video_id": "3002",
                "pricing_model": "per_video",
                "first_price_cents": 2000,
                "current_price_cents": 1000,
                "list_price_cents": None,
                "price_checked_at": "2026-11-25 00:00:00",
            },
        ]
        if schema_variant == "current":
            rows[0]["last_scanned_at"] = "2026-12-07 00:00:00"
        for row in rows:
            _insert(connection, "seen_items", row)
        if schema_variant in {"current", "v4"}:
            _insert(
                connection,
                "site_scan_state",
                {"site_name": "Example Subscription", "last_success_at": "2026-12-07 00:00:00"},
            )
        _insert(
            connection,
            "failed_notifications",
            {
                "site_name": "Example Purchase",
                "item_id": rows[1]["item_id"],
                "attempt_count": 3,
                "last_error": "synthetic",
            },
        )
        if variant in {"current", "pricing_history", "pricing"}:
            _insert(
                connection,
                "price_observations",
                {
                    "site_name": "Example Purchase",
                    "video_id": "3002",
                    "observed_at": "2026-11-20 12:00:00",
                    "price_cents": 2000,
                    "list_price_cents": None,
                    "currency": "USD",
                },
            )
            _insert(
                connection,
                "price_observations",
                {
                    "site_name": "Example Purchase",
                    "video_id": "3003",
                    "observed_at": "2026-11-20 12:00:00",
                    "price_cents": 2000,
                    "currency": "USD",
                },
            )
    connection.commit()
    connection.close()
    return target
