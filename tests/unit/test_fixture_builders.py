"""Fixtures must be built before data-access code is introduced."""

from __future__ import annotations

import sqlite3

from tests.fixtures import builders


def test_fixture_builders_exist_and_use_synthetic_values(tmp_path) -> None:
    wishlist = builders.build_wishlist_db(tmp_path / "wishlists.sqlite3")
    trakt = builders.build_trakt_db(tmp_path / "trakt.sqlite3")
    adult = builders.build_adult_db(tmp_path / "adult.sqlite3")
    with sqlite3.connect(wishlist) as connection:
        row = connection.execute("SELECT name, product_url FROM items LIMIT 1").fetchone()
        assert row is not None and row[0].startswith("Item ") and "example.test" in row[1]
    with sqlite3.connect(trakt) as connection:
        assert connection.execute("SELECT title FROM watchlist_items LIMIT 1").fetchone()
    with sqlite3.connect(adult) as connection:
        assert connection.execute("SELECT title FROM seen_items LIMIT 1").fetchone()


def test_all_fixture_variants_and_adult_price_cap_shapes(tmp_path) -> None:
    for source in ("wishlist", "trakt", "adult"):
        for variant in ("current", "migrated", "legacy", "broken"):
            path = getattr(builders, f"build_{source}_db")(
                tmp_path / f"{source}-{variant}.db", variant=variant
            )
            assert path.exists()
    for variant in ("today", "pricing", "pricing_history", "pricing_partial"):
        path = builders.build_adult_db(tmp_path / f"adult-{variant}.db", variant=variant)
        assert path.exists()

    incompatible = builders.build_trakt_db(
        tmp_path / "trakt-no-watchlist.db", variant="no_watchlist"
    )
    with sqlite3.connect(incompatible) as connection:
        assert (
            connection.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='watchlist_items'"
            ).fetchone()
            is None
        )


def test_current_fixtures_match_final_schema_versions_and_auxiliary_objects(tmp_path) -> None:
    fixtures = {
        "wishlists": builders.build_wishlist_db(tmp_path / "wishlists.db"),
        "trakt": builders.build_trakt_db(tmp_path / "trakt.db"),
        "adult": builders.build_adult_db(tmp_path / "adult.db"),
    }
    expected_versions = {"wishlists": 0, "trakt": 1, "adult": 5}
    expected_tables = {
        "wishlists": {"items", "events", "item_observations"},
        "trakt": {"watchlist_items", "price_history", "notification_log"},
        "adult": {
            "schema_version",
            "seen_items",
            "failed_notifications",
            "price_observations",
            "price_refresh_state",
            "seen_items_merged_duplicates",
            "site_scan_state",
        },
    }
    for source, path in fixtures.items():
        with sqlite3.connect(path) as connection:
            version = connection.execute("PRAGMA user_version").fetchone()[0]
            assert version == expected_versions[source]
            tables = {
                row[0]
                for row in connection.execute("SELECT name FROM sqlite_master WHERE type='table'")
                if not row[0].startswith("sqlite_")
            }
            assert expected_tables[source] <= tables
    with sqlite3.connect(fixtures["adult"]) as connection:
        indexes = {row[1]: row[2] for row in connection.execute("PRAGMA index_list('seen_items')")}
        assert indexes["idx_seen_items_site_video"] == 1
        index_columns = [
            row[2] for row in connection.execute("PRAGMA index_info('idx_seen_items_site_video')")
        ]
        assert index_columns == ["site_name", "video_id"]
        sql = connection.execute(
            "SELECT sql FROM sqlite_master WHERE name='idx_seen_items_site_video'"
        ).fetchone()[0]
        assert "WHERE video_id IS NOT NULL" in sql


def test_adult_upstream_migration_states_add_heartbeat_then_scan_timestamps(tmp_path) -> None:
    def user_version(connection: sqlite3.Connection) -> int:
        return connection.execute("PRAGMA user_version").fetchone()[0]

    def columns(connection: sqlite3.Connection, table: str) -> set[str]:
        return {row[1] for row in connection.execute(f"PRAGMA table_info({table})")}

    def has_table(connection: sqlite3.Connection, table: str) -> bool:
        return (
            connection.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name=?", (table,)
            ).fetchone()
            is not None
        )

    v3 = builders.build_adult_db(tmp_path / "v3.db", variant="v3")
    v4 = builders.build_adult_db(tmp_path / "v4.db", variant="v4")
    current = builders.build_adult_db(tmp_path / "current.db")
    with sqlite3.connect(v3) as connection:
        assert user_version(connection) == 3
        assert not has_table(connection, "site_scan_state")
        assert "last_scanned_at" not in columns(connection, "seen_items")
    with sqlite3.connect(v4) as connection:
        assert user_version(connection) == 4
        assert has_table(connection, "site_scan_state")
        assert "last_scanned_at" not in columns(connection, "seen_items")
        assert connection.execute("SELECT COUNT(*) FROM site_scan_state").fetchone()[0] == 1
    with sqlite3.connect(current) as connection:
        assert user_version(connection) == 5
        assert has_table(connection, "site_scan_state")
        assert "last_scanned_at" in columns(connection, "seen_items")
        scanned = connection.execute(
            "SELECT last_scanned_at FROM seen_items WHERE item_id LIKE '%subscription-0001'"
        ).fetchone()
        assert scanned == ("2026-12-07 00:00:00",)
        heartbeat = connection.execute(
            "SELECT site_name, last_success_at FROM site_scan_state"
        ).fetchall()
        assert heartbeat == [("Example Subscription", "2026-12-07 00:00:00")]


def test_migrated_fixture_columns_follow_real_alter_append_order(tmp_path) -> None:
    wishlist = builders.build_wishlist_db(tmp_path / "wishlist.db", variant="migrated")
    adult = builders.build_adult_db(tmp_path / "adult.db", variant="migrated")
    expected = {
        "wishlist": (wishlist, "items", ["binding", "compare_at_price_cents"]),
        "adult": (
            adult,
            "seen_items",
            [
                "video_id",
                "pricing_model",
                "first_price_cents",
                "current_price_cents",
                "list_price_cents",
                "price_checked_at",
            ],
        ),
    }
    for path, table, appended_columns in expected.values():
        current_path = (
            builders.build_wishlist_db(tmp_path / "wishlist-current.db")
            if table == "items"
            else builders.build_adult_db(tmp_path / "adult-current.db")
        )
        with sqlite3.connect(path) as migrated_db, sqlite3.connect(current_path) as current_db:
            migrated = [row[1] for row in migrated_db.execute(f"PRAGMA table_info({table})")]
            current = [row[1] for row in current_db.execute(f"PRAGMA table_info({table})")]
            if table == "seen_items":
                assert migrated != current
            else:
                legacy_path = builders.build_wishlist_db(
                    tmp_path / "wishlist-legacy.db", variant="legacy"
                )
                with sqlite3.connect(legacy_path) as legacy_db:
                    legacy = [row[1] for row in legacy_db.execute(f"PRAGMA table_info({table})")]
                assert migrated[: len(legacy)] == legacy
            assert migrated[-len(appended_columns) :] == appended_columns

    from fastapi.testclient import TestClient

    from storm_monitor_explorer.app import create_app
    from storm_monitor_explorer.config import Settings

    client = TestClient(
        create_app(
            Settings(
                _env_file=None,
                auth_mode="none",
                allow_unauthenticated=True,
                host="127.0.0.1",
                wishlist_db_path=wishlist,
                adult_db_path=adult,
            )
        )
    )
    assert client.get("/wishlists").status_code == 200
    assert client.get("/videos").status_code == 200


def test_current_fixture_tables_cover_schema_capabilities(tmp_path) -> None:
    from storm_monitor_explorer.db.schema import classify_schema
    from storm_monitor_explorer.sources.adult import SCHEMA as adult_schema
    from storm_monitor_explorer.sources.trakt import SCHEMA as trakt_schema
    from storm_monitor_explorer.sources.wishlists import SCHEMA as wishlist_schema

    schemas = (
        (
            builders.build_wishlist_db(tmp_path / "wishlists.db"),
            wishlist_schema,
            {"binding", "list_price", "events", "history"},
        ),
        (
            builders.build_trakt_db(tmp_path / "trakt.db"),
            trakt_schema,
            {"notifications"},
        ),
        (
            builders.build_adult_db(tmp_path / "adult.db"),
            adult_schema,
            {
                "thumbnail",
                "performers",
                "tags",
                "duration",
                "price",
                "video_type",
                "creator",
                "description",
                "pricing",
                "price_history",
                "delivery",
            },
        ),
    )
    for path, spec, expected_capabilities in schemas:
        result = classify_schema(path, spec)
        assert result.status == "ok"
        assert expected_capabilities <= result.capabilities


def test_make_fixtures_is_rerunnable_in_an_existing_dev_data_directory(
    tmp_path, monkeypatch
) -> None:
    import runpy
    import sys
    from pathlib import Path

    script = Path(__file__).resolve().parents[2] / "scripts" / "make_fixtures.py"
    monkeypatch.chdir(tmp_path)
    monkeypatch.setattr(sys, "argv", ["make_fixtures.py"])
    runpy.run_path(str(script), run_name="__main__")
    runpy.run_path(str(script), run_name="__main__")
    assert (tmp_path / "dev-data" / "wishlists.sqlite3").exists()
