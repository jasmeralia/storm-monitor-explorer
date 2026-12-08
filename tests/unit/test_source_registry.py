"""Source schema and readiness classification tests."""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime, timedelta
from pathlib import Path

from fastapi.testclient import TestClient
from tests.fixtures.builders import build_adult_db, build_trakt_db, build_wishlist_db

from storm_monitor_explorer.app import create_app
from storm_monitor_explorer.config import Settings
from storm_monitor_explorer.sources import registry


def configured_settings(**values: str) -> Settings:
    return Settings(
        _env_file=None,
        auth_mode="none",
        allow_unauthenticated=True,
        host="127.0.0.1",
        **{key.lower(): value for key, value in values.items()},
    )


def test_source_registry_exposes_only_configured_databases(tmp_path) -> None:
    wishlist = build_wishlist_db(tmp_path / "wishlists.sqlite3")
    settings = configured_settings(WISHLIST_DB_PATH=str(wishlist))
    sources = registry.build_registry(settings)
    assert list(sources) == ["wishlists"]
    assert sources["wishlists"].status().status == "ok"


def test_mountinfo_read_failure_is_visible_in_readiness_without_paths(
    tmp_path, monkeypatch
) -> None:
    from pathlib import Path

    wishlist = build_wishlist_db(tmp_path / "wishlist.db")
    original_read_text = Path.read_text

    def fail_mountinfo(path: Path, *args, **kwargs):
        if path == Path("/proc/self/mountinfo"):
            raise OSError("synthetic read failure")
        return original_read_text(path, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", fail_mountinfo)
    source = registry.build_registry(configured_settings(WISHLIST_DB_PATH=str(wishlist)))[
        "wishlists"
    ]
    status = source.status()
    assert "mount information unavailable" in status.warning
    assert str(wishlist.parent) not in status.warning


def test_readiness_serializes_mount_warning_in_json_and_html(tmp_path, monkeypatch) -> None:
    from dataclasses import replace

    wishlist = build_wishlist_db(tmp_path / "wishlist.db")
    app = create_app(configured_settings(WISHLIST_DB_PATH=str(wishlist)))
    source = app.state.sources["wishlists"]
    current = source.status()
    warning = "single-file mount: hot-journal detection unavailable"
    monkeypatch.setattr(source, "status", lambda: replace(current, warning=warning))
    client = TestClient(app)

    json_response = client.get("/api/v1/status")
    assert json_response.json()["sources"]["wishlists"]["warning"] == warning
    html_response = client.get("/status", headers={"accept": "text/html"})
    assert warning in html_response.text


def test_status_html_formats_collection_and_feature_details_without_changing_json(
    tmp_path, monkeypatch
) -> None:
    from dataclasses import replace

    wishlist = build_wishlist_db(tmp_path / "wishlist.db")
    trakt = build_trakt_db(tmp_path / "trakt.db")
    config_path = tmp_path / "wishlist-config.json"
    config_path.write_text(
        '{"wishlists":[{"platform":"example_store","name":"Sample List","identifier":"LIST0001"}]}',
        encoding="utf-8",
    )
    app = create_app(
        configured_settings(
            WISHLIST_DB_PATH=str(wishlist),
            WISHLIST_CONFIG_PATH=str(config_path),
            TRAKT_DB_PATH=str(trakt),
        )
    )
    source = app.state.sources["wishlists"]
    current = source.status()
    monkeypatch.setattr(
        source,
        "status",
        lambda: replace(
            current,
            stale_collections={"example_store/LIST0001": 2},
            missing_features={"events": ["sale_state", "availability"]},
        ),
    )
    trakt_source = app.state.sources["trakt"]
    trakt_status = trakt_source.status()
    monkeypatch.setattr(
        trakt_source,
        "status",
        lambda: replace(trakt_status, stale_collections={"Sample Collection": 3}),
    )
    client = TestClient(app)

    json_payload = client.get("/api/v1/status").json()
    assert json_payload["sources"]["wishlists"]["stale_collections"] == {
        "example_store/LIST0001": 2
    }
    assert json_payload["sources"]["wishlists"]["schema"]["missing_features"] == {
        "events": ["sale_state", "availability"]
    }
    assert json_payload["sources"]["trakt"]["stale_collections"] == {"Sample Collection": 3}

    html = client.get("/status", headers={"accept": "text/html"}).text
    assert "wishlists · Sample List: 2" in html
    assert "trakt · Sample Collection: 3" in html
    assert "events: sale_state, availability" in html
    assert "{'" not in html
    assert "dict" not in html


def test_writable_wal_directory_is_unavailable_before_schema_inspection(tmp_path) -> None:
    adult = build_adult_db(tmp_path / "adult" / "state.db")
    mountinfo = f"24 21 8:1 /adult {adult.parent} rw,relatime - ext4 /dev/sda1 rw"
    source = registry.build_registry(
        configured_settings(ADULT_DB_PATH=str(adult)), mountinfo=mountinfo
    )["adult"]
    result = source.status()
    assert result.status == "incompatible"
    assert "must be read-only" in result.reason


def test_mountinfo_path_setting_controls_adult_directory_mount_check(tmp_path) -> None:
    adult = build_adult_db(tmp_path / "adult" / "state.db")
    mountinfo_path = tmp_path / "mountinfo"
    mountinfo_path.write_text(
        f"24 21 8:1 /adult {adult.parent.resolve()} ro,relatime - ext4 /dev/sda1 ro\n",
        encoding="utf-8",
    )
    settings = configured_settings(ADULT_DB_PATH=str(adult), MOUNTINFO_PATH=str(mountinfo_path))

    source = registry.build_registry(settings)["adult"]
    assert source.status().status == "ok"

    mountinfo_path.write_text(
        f"24 21 8:1 /adult {adult.parent.resolve()} rw,relatime - ext4 /dev/sda1 rw\n",
        encoding="utf-8",
    )
    source = registry.build_registry(settings)["adult"]
    assert source.status().status == "incompatible"
    assert "WAL database directory mount must be read-only" in source.status().reason


def test_schema_variants_report_status_and_required_names(tmp_path) -> None:
    expected = {
        "current": "ok",
        "migrated": "ok",
        "legacy": "degraded",
        "broken": "incompatible",
    }
    for variant, status in expected.items():
        path = build_wishlist_db(tmp_path / f"wishlist-{variant}.db", variant=variant)
        source = registry.build_registry(configured_settings(WISHLIST_DB_PATH=str(path)))[
            "wishlists"
        ]
        assert source.status().status == status
    broken = build_wishlist_db(tmp_path / "broken-trakt.db", variant="broken")
    trakt = registry.build_registry(configured_settings(TRAKT_DB_PATH=str(broken)))["trakt"]
    assert trakt.status().status == "incompatible"
    assert "watchlist_items" in trakt.status().reason


def test_adult_pricing_variants_handle_planned_absence_and_partial_columns(tmp_path) -> None:
    cases = {
        "today": ("ok", False, False),
        "pricing": ("ok", True, True),
        "pricing_history": ("ok", True, True),
        "pricing_partial": ("degraded", False, False),
    }
    for variant, expected in cases.items():
        path = build_adult_db(tmp_path / f"adult-{variant}.db", variant=variant)
        source = registry.build_registry(configured_settings(ADULT_DB_PATH=str(path)))["adult"]
        status = source.status()
        assert (
            status.status,
            "pricing" in status.capabilities,
            "price_history" in status.capabilities,
        ) == expected


def test_schema_status_tracks_fixture_variants_and_missing_database(tmp_path) -> None:
    cases = (
        ("wishlists", build_wishlist_db, "current", "ok"),
        ("wishlists", build_wishlist_db, "migrated", "ok"),
        ("wishlists", build_wishlist_db, "legacy", "degraded"),
        ("wishlists", build_wishlist_db, "broken", "incompatible"),
        ("trakt", build_trakt_db, "current", "ok"),
        ("trakt", build_trakt_db, "migrated", "ok"),
        ("trakt", build_trakt_db, "legacy", "degraded"),
        ("trakt", build_trakt_db, "broken", "incompatible"),
        ("adult", build_adult_db, "current", "ok"),
        ("adult", build_adult_db, "migrated", "ok"),
        ("adult", build_adult_db, "today", "ok"),
        ("adult", build_adult_db, "pricing_partial", "degraded"),
        ("adult", build_adult_db, "broken", "incompatible"),
    )
    for source_name, builder, variant, expected_status in cases:
        path = builder(tmp_path / f"{source_name}-{variant}.db", variant=variant)
        setting_name = {
            "wishlists": "WISHLIST_DB_PATH",
            "trakt": "TRAKT_DB_PATH",
            "adult": "ADULT_DB_PATH",
        }[source_name]
        settings = configured_settings(**{setting_name: str(path)})
        source = registry.build_registry(settings)[source_name]
        assert source.status().status == expected_status, (source_name, variant)

    missing = registry.build_registry(
        configured_settings(WISHLIST_DB_PATH=str(tmp_path / "missing.db"))
    )["wishlists"]
    assert missing.status().status == "unavailable"


def test_unreadable_paths_and_single_file_wal_mount_are_reported(tmp_path) -> None:
    missing = tmp_path / "missing.db"
    settings = configured_settings(ADULT_DB_PATH=str(missing))
    source = registry.build_registry(settings)["adult"]
    assert source.status().status == "unavailable"
    assert source.status().path_basename == "missing.db"

    adult_db = build_adult_db(tmp_path / "adult.db")
    mountinfo = f"24 21 8:1 /{adult_db.name} {adult_db} ro,relatime - ext4 /dev/sda1 ro"
    adult = registry.build_registry(
        configured_settings(ADULT_DB_PATH=str(adult_db)), mountinfo=mountinfo
    )["adult"]
    assert adult.status().status == "incompatible"
    assert "WAL database must be mounted as a directory" in adult.status().reason


def test_status_route_reports_each_schema_and_never_exposes_absolute_paths(tmp_path) -> None:
    good = build_wishlist_db(tmp_path / "synthetic-wishlist.db")
    bad = build_trakt_db(tmp_path / "synthetic-trakt.db", variant="broken")
    client = TestClient(
        create_app(configured_settings(WISHLIST_DB_PATH=str(good), TRAKT_DB_PATH=str(bad)))
    )
    response = client.get("/status")
    payload = response.json()
    assert response.status_code == 200
    assert payload["sources"]["wishlists"]["status"] == "ok"
    assert payload["sources"]["trakt"]["status"] == "incompatible"
    assert set(payload["sources"]["wishlists"]) == {
        "enabled",
        "path_basename",
        "status",
        "reason",
        "warning",
        "journal_mode",
        "schema",
        "latest_data_timestamp",
        "freshness",
        "stale_collections",
        "last_query_at",
        "query_duration_ewma_ms",
        "snapshot_token_age_seconds",
    }
    assert payload["sources"]["wishlists"]["schema"]["fingerprint"]
    assert payload["sources"]["wishlists"]["path_basename"] == good.name
    assert payload["sources"]["wishlists"]["journal_mode"] == "delete"
    token_age = payload["sources"]["wishlists"]["snapshot_token_age_seconds"]
    assert isinstance(token_age, int | float)
    assert 0 <= token_age < 600
    assert str(good) not in response.text
    html_response = client.get("/status", headers={"Accept": "text/html"})
    assert html_response.status_code == 200
    assert str(good) not in html_response.text
    assert good.name in html_response.text
    assert str(tmp_path) not in response.text
    api_payload = client.get("/api/v1/status").json()
    assert api_payload.keys() == payload.keys()
    assert api_payload["sources"].keys() == payload["sources"].keys()


def test_status_returns_503_when_every_source_is_incompatible_or_unavailable(tmp_path) -> None:
    broken = build_wishlist_db(tmp_path / "broken.db", variant="broken")
    client = TestClient(create_app(configured_settings(WISHLIST_DB_PATH=str(broken))))
    assert client.get("/status").status_code == 503


def test_status_source_fields_cover_degraded_incompatible_and_unavailable(tmp_path) -> None:
    legacy = build_wishlist_db(tmp_path / "legacy.db", variant="legacy")
    broken = build_trakt_db(tmp_path / "broken.db", variant="broken")
    unavailable = tmp_path / "missing.db"
    settings = configured_settings(
        WISHLIST_DB_PATH=str(legacy), TRAKT_DB_PATH=str(broken), ADULT_DB_PATH=str(unavailable)
    )
    response = TestClient(create_app(settings)).get("/status")
    assert response.status_code == 200
    expected = {
        "enabled",
        "path_basename",
        "status",
        "reason",
        "warning",
        "journal_mode",
        "schema",
        "latest_data_timestamp",
        "freshness",
        "stale_collections",
        "last_query_at",
        "query_duration_ewma_ms",
        "snapshot_token_age_seconds",
    }
    for key, state in (
        ("wishlists", "degraded"),
        ("trakt", "incompatible"),
        ("adult", "unavailable"),
    ):
        source = response.json()["sources"][key]
        assert set(source) == expected
        assert source["status"] == state
        assert str(tmp_path) not in str(source)
        assert "tmp_path" not in str(source)


def test_status_freshness_query_timing_and_stale_counts_match_lists(tmp_path) -> None:
    wishlist = build_wishlist_db(tmp_path / "synthetic-wishlist.db")
    client = TestClient(create_app(configured_settings(WISHLIST_DB_PATH=str(wishlist))))
    payload = client.get("/api/v1/status").json()
    source = payload["sources"]["wishlists"]
    assert source["latest_data_timestamp"]
    assert source["freshness"] in {"fresh", "stale", "unknown"}
    assert source["last_query_at"]
    assert source["query_duration_ewma_ms"] > 0
    stale_badges = client.get("/wishlists/lists").text.count('class="badge badge-stale"')
    assert sum(source["stale_collections"].values()) == stale_badges


def test_status_freshness_query_is_cached_per_snapshot_token(tmp_path, monkeypatch) -> None:
    import sqlite3

    wishlist = build_wishlist_db(tmp_path / "synthetic-wishlist.db")
    app = create_app(configured_settings(WISHLIST_DB_PATH=str(wishlist)))
    source = app.state.sources["wishlists"]
    freshness_reads = 0
    original = source.reader.run_read

    def count_freshness_reads(operation, cache_key=None):
        nonlocal freshness_reads
        if cache_key == "status-freshness":
            freshness_reads += 1
        return original(operation, cache_key=cache_key)

    monkeypatch.setattr(source.reader, "run_read", count_freshness_reads)
    client = TestClient(app)
    client.get("/api/v1/status")
    client.get("/api/v1/status")
    assert freshness_reads == 1
    with sqlite3.connect(wishlist) as database:
        database.execute("UPDATE items SET last_seen='2026-12-03T00:00:00+00:00'")
    client.get("/api/v1/status")
    assert freshness_reads == 2


def test_wal_status_and_page_share_immutable_offline_fallback(tmp_path, monkeypatch) -> None:
    from pathlib import Path

    adult = build_adult_db(tmp_path / "adult" / "monitor.db")
    database = __import__("sqlite3").connect(adult)
    database.execute("PRAGMA journal_mode=WAL")
    database.close()
    assert not Path(f"{adult}-wal").exists()
    app = create_app(configured_settings(ADULT_DB_PATH=str(adult)))
    source = app.state.sources["adult"]
    normal_connect = source.reader._connect

    def fail_normal_connection(immutable=False):
        if not immutable:
            raise __import__("sqlite3").OperationalError("attempt to write a readonly database")
        return normal_connect(immutable=True)

    monkeypatch.setattr(source.reader, "_connect", fail_normal_connection)
    monkeypatch.setattr(source.reader, "can_use_immutable_fallback", lambda error: True)
    client = TestClient(app)
    status = client.get("/api/v1/status")
    page = client.get("/videos")
    assert status.status_code == page.status_code == 200
    assert status.json()["sources"]["adult"]["status"] == "degraded"
    assert "writer offline" in status.json()["sources"]["adult"]["reason"]
    assert "Video 0001" in page.text
    assert Path(f"{adult}-wal").exists() is False


def _stamp(hours_ago: float) -> str:
    return (datetime.now(UTC) - timedelta(hours=hours_ago)).strftime("%Y-%m-%d %H:%M:%S")


def _adult_status(path: Path):
    return create_app(configured_settings(ADULT_DB_PATH=str(path))).state.sources["adult"].status()


def test_adult_subscription_freshness_follows_the_site_scan_heartbeat(tmp_path) -> None:
    adult = build_adult_db(tmp_path / "adult" / "monitor.db")
    with sqlite3.connect(adult) as database:
        database.execute(
            "UPDATE seen_items SET notified_at=? WHERE pricing_model='subscription'", (_stamp(1),)
        )
        database.execute(
            "UPDATE seen_items SET price_checked_at='2000-01-01 00:00:00' "
            "WHERE pricing_model='per_video'"
        )
        database.execute(
            "UPDATE site_scan_state SET last_success_at=? WHERE site_name='Example Subscription'",
            (_stamp(24 * 30),),
        )
    stale = _adult_status(adult)
    # A recent notification does not keep a site fresh once its scans stop succeeding.
    assert stale.stale_collections.get("Example Subscription", 0) == 1
    assert stale.stale_collections.get("Example Purchase", 0) == 1
    with sqlite3.connect(adult) as database:
        database.execute(
            "UPDATE site_scan_state SET last_success_at=? WHERE site_name='Example Subscription'",
            (_stamp(1),),
        )
    fresh = _adult_status(adult)
    assert fresh.stale_collections.get("Example Subscription", 0) == 0
    assert fresh.stale_collections.get("Example Purchase", 0) == 1


def test_adult_subscription_site_without_heartbeat_row_is_stale(tmp_path) -> None:
    adult = build_adult_db(tmp_path / "adult" / "monitor.db")
    with sqlite3.connect(adult) as database:
        database.execute(
            "UPDATE seen_items SET notified_at=? WHERE pricing_model='subscription'", (_stamp(1),)
        )
        database.execute("DELETE FROM site_scan_state")
    assert _adult_status(adult).stale_collections.get("Example Subscription", 0) == 1


def test_adult_without_heartbeat_table_keeps_notification_fallback(tmp_path) -> None:
    adult = build_adult_db(tmp_path / "adult" / "monitor.db", variant="v3")
    with sqlite3.connect(adult) as database:
        database.execute(
            "UPDATE seen_items SET notified_at=? WHERE pricing_model='subscription'", (_stamp(1),)
        )
    assert _adult_status(adult).stale_collections.get("Example Subscription", 0) == 0


def test_adult_schema_states_report_scan_capabilities_and_labels(tmp_path) -> None:
    from storm_monitor_explorer.db.schema import classify_schema
    from storm_monitor_explorer.sources.adult import SCHEMA

    expected = {
        "v3": ("v3 schema", set()),
        "v4": ("v4 schema", {"site_scan"}),
        "current": ("current v5 schema", {"site_scan", "scan_timestamps"}),
    }
    for variant, (label, scan_caps) in expected.items():
        path = build_adult_db(tmp_path / f"{variant}.db", variant=variant)
        result = classify_schema(path, SCHEMA)
        assert result.status == "ok", variant
        assert result.label == label, variant
        assert {"site_scan", "scan_timestamps"} & result.capabilities == scan_caps, variant
