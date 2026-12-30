"""Phase 2 test-first coverage for wishlist name resolution, age and URL filters."""

from __future__ import annotations

import json
from datetime import UTC, datetime, tzinfo

import pytest
from fastapi.testclient import TestClient
from tests.fixtures.builders import build_trakt_db, build_wishlist_db
from tests.unit.html_helpers import has_sort_header, table_headers

from storm_monitor_explorer.app import create_app
from storm_monitor_explorer.config import Settings
from storm_monitor_explorer.sources import wishlists
from storm_monitor_explorer.web import params, routes_wishlists


def settings_for(path: str, **values: object) -> Settings:
    return Settings(
        _env_file=None,
        auth_mode="none",
        allow_unauthenticated=True,
        host="127.0.0.1",
        wishlist_db_path=path,
        **values,
    )


def test_wishlist_name_resolution_overrides_config_exact_normalized_and_fallback(tmp_path) -> None:
    assert hasattr(wishlists, "WishlistNameResolver")
    config_path = tmp_path / "synthetic-config.json"
    config_path.write_text(
        '{"wishlists":[{"platform":"example_store","name":"Configured List",'
        '"identifier":"https://example.test/lists/LIST0001","enabled":true,'
        '"recipients":["ignored@example.test"],"options":{"private":"ignored"}}]}',
        encoding="utf-8",
    )
    resolver = wishlists.WishlistNameResolver(
        overrides={"LIST0001": "Override List"},
        config_path=config_path,
        url_templates={"example_store": "https://example.test/lists/{identifier}"},
    )
    assert resolver.resolve("example_store", "LIST0001") == "Override List"
    assert resolver.resolve("example_store", "https://example.test/lists/LIST0001") == (
        "Configured List"
    )
    assert resolver.resolve("example_store", "https://other.test/LIST0001") == "Override List"
    assert resolver.resolve("example_registry", "placeholder-user") == (
        "example_registry:placeholder-user"
    )
    assert resolver.wishlist_url("example_store", "LIST0001") == (
        "https://example.test/lists/LIST0001"
    )


def test_wishlist_name_resolution_uses_exact_override_before_normalized_override() -> None:
    resolver = wishlists.WishlistNameResolver(
        overrides={
            "https://example.test/lists/A1": "Exact",
            "a1": "Normalized",
        }
    )
    assert resolver.resolve("example_store", "https://example.test/lists/A1") == "Exact"
    assert resolver.resolve("example_store", "https://other.test/A1") == "Normalized"


def test_wishlist_owner_filter_groups_lists_by_separator_across_platforms(tmp_path) -> None:
    import sqlite3

    database = build_wishlist_db(tmp_path / "wishlists.db")
    with sqlite3.connect(database) as connection:
        connection.execute(
            "INSERT INTO items (platform,wishlist_id,item_id,name,price_cents,currency,available,"
            "first_seen,last_seen) VALUES "
            "('example_registry','LIST0002','ITEM0003','Item 0003',500,'USD',1,"
            "'2026-12-01T00:00:00Z','2026-12-02T00:00:00Z')"
        )
    settings = settings_for(
        str(database),
        wishlist_name_overrides={
            "LIST0001": "Owner A - Store",
            "https://example.test/person/placeholder": "Owner B - Registry",
            "LIST0002": "Owner A - Registry",
        },
    )
    client = TestClient(create_app(settings))

    response = client.get("/wishlists?owner=Owner+A")

    assert response.status_code == 200
    assert 'value="Owner A" selected' in response.text
    assert "Item 0001" in response.text
    assert "Item 0003" in response.text
    assert "Item 0002" not in response.text

    unmatched_owner = client.get("/wishlists?owner=No+Matching+Group")
    assert "No items match these filters." in unmatched_owner.text
    assert "Item 0001" not in unmatched_owner.text


def test_parse_utc_normalizes_datetime_and_timezone_offsets() -> None:
    from datetime import UTC, datetime, timedelta, timezone

    naive = datetime(2026, 12, 3, 12, 0)
    offset = datetime(2026, 12, 3, 4, 0, tzinfo=timezone(timedelta(hours=-8)))
    assert wishlists.parse_utc(naive) == datetime(2026, 12, 3, 12, 0, tzinfo=UTC)
    assert wishlists.parse_utc(offset) == datetime(2026, 12, 3, 12, 0, tzinfo=UTC)


def test_malformed_list_timestamp_does_not_turn_items_route_into_500(tmp_path) -> None:
    import sqlite3

    wishlist = build_wishlist_db(tmp_path / "wishlist.db")
    with sqlite3.connect(wishlist) as connection:
        connection.execute("UPDATE items SET last_seen='not-a-timestamp'")
    client = TestClient(create_app(settings_for(str(wishlist))))
    response = client.get("/wishlists")
    assert response.status_code == 200
    assert "Item 0001" in response.text


def test_wishlist_url_templates_reject_unknown_placeholders() -> None:
    from storm_monitor_explorer.config import Settings

    with pytest.raises(ValueError, match="unknown placeholder"):
        Settings(
            _env_file=None,
            auth_mode="none",
            allow_unauthenticated=True,
            host="127.0.0.1",
            wishlist_db_path="/tmp/synthetic.db",
            wishlist_url_templates={"example": "https://example.test/{unexpected}"},
        )


def test_sale_basis_requires_discount_min_and_notices_invalid_values(tmp_path) -> None:
    wishlist = build_wishlist_db(tmp_path / "wishlist.db")
    client = TestClient(create_app(settings_for(str(wishlist))))
    html = client.get("/wishlists?sale_basis=bad&sale_basis=last_change")
    api = client.get("/api/v1/wishlists/items?sale_basis=bad&sale_basis=last_change")
    notices = json.loads(api.headers["x-notices"])
    assert "Invalid sale_basis value was ignored." in notices
    assert "sale_basis requires discount_min and was ignored." in notices
    assert all(notice in html.text for notice in notices)


def test_cached_age_map_keeps_read_connection_query_only_and_preserves_results(tmp_path) -> None:
    from datetime import UTC, datetime

    from storm_monitor_explorer.sources.wishlists import WishlistNameResolver, wishlist_items_page

    wishlist = build_wishlist_db(tmp_path / "wishlist.db")
    settings = settings_for(str(wishlist))
    source = create_app(settings).state.sources["wishlists"]
    resolver = WishlistNameResolver()
    traced = []

    def read_page(database):
        database.set_trace_callback(traced.append)
        age_map = wishlists.wishlist_age_map(database)
        result = wishlist_items_page(
            database,
            params.WishlistFilterState(),
            resolver,
            settings,
            datetime(2026, 12, 1, tzinfo=UTC),
            age_map=age_map,
        )
        assert database.execute("PRAGMA query_only").fetchone()[0] == 1
        return result

    result, _ = source.reader.run_read(read_page)
    row = result["items"][0]
    assert row["item_id"] == "ITEM0001"
    assert row["original_first_seen"] == "2024-12-01T00:00:00+00:00"
    assert not any("PRAGMA query_only=OFF" in sql for sql in traced)


def test_age_map_failure_keeps_read_connection_query_only(tmp_path) -> None:
    from datetime import UTC, datetime

    from storm_monitor_explorer.sources import wishlists as wishlist_source

    wishlist = build_wishlist_db(tmp_path / "wishlist.db")
    settings = settings_for(str(wishlist))
    reader = create_app(settings).state.sources["wishlists"].reader
    traced = []

    def fail_after_age_map(database):
        database.set_trace_callback(traced.append)
        age_map = wishlist_source.wishlist_age_map(database)

        class FailingConnection:
            def __getattr__(self, name):
                return getattr(database, name)

            def execute(self, sql, *parameters):
                if sql.startswith("SELECT i.platform"):
                    raise RuntimeError("synthetic failure")
                return database.execute(sql, *parameters)

            def executemany(self, _sql, _parameters):
                raise RuntimeError("synthetic failure")

        try:
            wishlist_source.wishlist_items_page(
                FailingConnection(),
                params.WishlistFilterState(),
                wishlist_source.WishlistNameResolver(),
                settings,
                datetime(2026, 12, 1, tzinfo=UTC),
                age_map=age_map,
            )
        except RuntimeError:
            assert database.execute("PRAGMA query_only").fetchone()[0] == 1
            assert not any("PRAGMA query_only=OFF" in sql for sql in traced)
            raise

    with pytest.raises(RuntimeError, match="synthetic failure"):
        reader.run_read(fail_after_age_map)
    with reader._connect() as database:
        assert database.execute("PRAGMA query_only").fetchone()[0] == 1


def test_wishlist_age_map_handles_event_tables_without_cycle_metadata() -> None:
    import sqlite3

    connection = sqlite3.connect(":memory:")
    connection.execute(
        "CREATE TABLE events (id INTEGER PRIMARY KEY, ts TEXT, platform TEXT, "
        "wishlist_id TEXT, event_type TEXT, item_id TEXT)"
    )
    connection.executemany(
        "INSERT INTO events (ts, platform, wishlist_id, event_type, item_id) "
        "VALUES (?, 'example_store', 'LIST0001', 'added', 'ITEM0001')",
        (("2025-01-01T00:00:00Z",), ("2024-12-01T00:00:00Z",)),
    )
    age_rows = wishlists.wishlist_age_map(connection)
    assert age_rows is not None and len(age_rows) == 1
    assert age_rows[0]["first_cycle"] is None
    assert age_rows[0]["list_first_cycle"] is None
    connection.close()

    empty = sqlite3.connect(":memory:")
    assert wishlists.wishlist_age_map(empty) is None
    empty.close()


def test_wishlist_page_fallback_uses_earliest_event_without_snapshot_maps(tmp_path) -> None:
    import sqlite3
    from datetime import UTC, datetime

    database = build_wishlist_db(tmp_path / "wishlists.db")
    connection = sqlite3.connect(database)
    connection.row_factory = sqlite3.Row
    state = params.parse_wishlist_state({"age_min": ["730"]})
    results = wishlists.wishlist_items_page(
        connection,
        state,
        wishlists.WishlistNameResolver(),
        settings_for(str(database)),
        datetime(2026, 12, 3, tzinfo=UTC),
    )
    connection.close()
    assert [row["item_id"] for row in results["items"]] == ["ITEM0001"]


def test_filter_state_round_trip_invalid_values_are_dropped_with_notice() -> None:
    state = params.parse_wishlist_state(
        {
            "q": ["Item %_"],
            "platform": ["example_store", "example_registry"],
            "owner": ["Owner A"],
            "age_min": ["365"],
            "page": ["3"],
            "per_page": ["100"],
        }
    )
    encoded = params.encode_state(state)
    reparsed = params.parse_wishlist_state(encoded)
    assert reparsed.q == state.q
    assert reparsed.platform == state.platform
    assert reparsed.owner == "Owner A"
    assert reparsed.age_min == 365
    assert reparsed.page == 3 and reparsed.per_page == 100

    invalid = params.parse_wishlist_state(
        {"age_min": ["999"], "per_page": ["17"], "available": ["maybe"]}
    )
    assert invalid.age_min is None and invalid.per_page == 50 and invalid.available == "any"
    assert len(invalid.notices) == 3


def test_wishlist_items_route_supports_cli_search_sort_paging_and_stale_rows(tmp_path) -> None:
    database = build_wishlist_db(tmp_path / "wishlists.db")
    client = TestClient(create_app(settings_for(str(database))))
    response = client.get("/wishlists?q=Item+0001&per_page=25")
    assert response.status_code == 200
    assert "Item 0001" in response.text
    assert "Wishlist" in response.text
    assert "https://example.test/item/0001" in response.text
    assert "On list for" in response.text
    assert "stale" in client.get("/wishlists").text.lower()
    assert any(
        attrs.get("scope") == "col" and attrs.get("aria-sort") == "descending"
        for attrs, _, _ in table_headers(client.get("/wishlists").text)
    )
    assert 'name="page"' in response.text or "Page 1" in response.text


def test_wishlist_toolbar_separates_visible_and_more_filters(tmp_path) -> None:
    database = build_wishlist_db(tmp_path / "wishlists.db")
    response = TestClient(create_app(settings_for(str(database)))).get(
        "/wishlists?platform=example_store&format=Paperback"
    )
    html = response.text
    assert 'class="toolbar-visible"' in html
    assert 'class="toolbar-more"' in html
    assert "More (" in html
    assert "More (1 active)" in html
    for name in ("platform", "list", "format"):
        assert f'type="checkbox" name="{name}"' in html
    for name in ("q", "q_in", "owner", "available", "discount_min", "price_below"):
        assert f'name="{name}"' in html
    more_position = html.index('class="toolbar-more"')
    for name in (
        "q",
        "q_in",
        "platform",
        "list",
        "owner",
        "available",
        "discount_min",
        "price_below",
    ):
        assert html.index(f'name="{name}"') < more_position
    for name in (
        "price_min",
        "price_known",
        "format",
        "age_min",
        "freshness",
        "added_after",
        "seen_after",
        "changed_within",
        "per_page",
    ):
        assert html.index(f'name="{name}"') > more_position
    assert 'name="platform" multiple' not in html
    assert 'name="list" multiple' not in html
    assert 'name="format" multiple' not in html
    assert 'aria-label="Text size"' in html
    assert 'type="submit">Search</button>' in html
    assert 'data-copy-link aria-label="Copy link"' in html


def test_wishlist_query_string_round_trip_keeps_filter_results_and_checks(tmp_path) -> None:
    database = build_wishlist_db(tmp_path / "wishlists.db")
    client = TestClient(create_app(settings_for(str(database))))
    query = (
        "q=Item+0001&q_in=url&platform=example_store&list=LIST0001&available=yes&"
        "discount_min=0&price_below=20&price_min=10&price_known=known&format=Paperback&"
        "age_min=30&freshness=all&per_page=25"
    )
    response = client.get(f"/wishlists?{query}")
    payload = client.get(f"/api/v1/wishlists/items?{query}").json()
    assert response.status_code == 200
    assert payload["total"] == 1
    assert [item["item_id"] for item in payload["items"]] == ["ITEM0001"]
    assert 'type="checkbox" name="platform" value="example_store" checked' in response.text
    assert 'type="checkbox" name="list" value="LIST0001" checked' in response.text
    assert 'type="checkbox" name="format" value="Paperback" checked' in response.text
    for name in ("price_below", "price_min", "price_known", "age_min", "per_page"):
        assert f'name="{name}"' in response.text
    assert 'href="/wishlists/items.csv?' in response.text
    assert 'href="/wishlists/items.json?' in response.text
    assert "q=Item+0001" in response.text


def test_wishlist_hue_filter_is_deterministic_and_bounded_for_every_input(tmp_path) -> None:
    database = build_wishlist_db(tmp_path / "wishlists.db")
    app = create_app(settings_for(str(database)))
    hue_filter = app.state.templates.env.filters["wishlist_hue"]
    for value in ("", "Sample List", "another list", "日本語", "a" * 256):
        result = hue_filter(value)
        assert result == hue_filter(value)
        assert result.startswith("hue-")
        assert result[4:].isdigit()
        assert 0 <= int(result[4:]) < 24


def test_wishlist_stale_row_keeps_stale_badge_class(tmp_path) -> None:
    database = build_wishlist_db(tmp_path / "wishlists.db")
    response = TestClient(create_app(settings_for(str(database)))).get("/wishlists")
    assert response.status_code == 200
    assert '<span class="badge badge-stale">Stale</span>' in response.text


def test_wishlist_route_rejects_unconfigured_source_and_keeps_other_tabs(tmp_path) -> None:
    database = build_wishlist_db(tmp_path / "wishlists.db")
    client = TestClient(create_app(settings_for(str(database))))
    assert client.get("/trakt").status_code == 404
    assert client.get("/wishlists").status_code == 200

    trakt = build_trakt_db(tmp_path / "trakt.db")
    trakt_only = TestClient(create_app(settings_for("", trakt_db_path=str(trakt))))
    missing_tab = trakt_only.get("/wishlists")
    assert missing_tab.status_code == 503
    assert "unavailable" in missing_tab.text.lower()


def test_wishlist_filters_apply_strict_price_platform_format_age_and_freshness(
    tmp_path,
) -> None:
    database = build_wishlist_db(tmp_path / "wishlists.db")
    import sqlite3
    from datetime import UTC, datetime

    with sqlite3.connect(database) as db:
        db.execute(
            "UPDATE items SET last_seen=? WHERE item_id='ITEM0001'",
            (datetime.now(UTC).isoformat(),),
        )
    client = TestClient(create_app(settings_for(str(database), wishlist_stale_after_hours=72)))
    at_threshold = client.get("/wishlists?price_below=12&available=yes")
    assert "Item 0001" not in at_threshold.text
    below_price = client.get("/wishlists?price_below=12.01&available=yes&format=Paperback")
    assert "Item 0001" in below_price.text
    age = client.get("/wishlists?age_min=365&platform=example_store")
    assert "Item 0001" in age.text and "Item 0002" not in age.text
    earliest_added = client.get("/wishlists?age_min=730&platform=example_store")
    assert "Item 0001" in earliest_added.text
    stale = client.get("/wishlists?freshness=stale")
    assert "&amp;id=ITEM0002" in stale.text
    assert "&amp;id=ITEM0001" not in stale.text


def test_wishlist_price_below_rejects_fractional_cents_and_accepts_two_decimals(tmp_path) -> None:
    import sqlite3

    database = build_wishlist_db(tmp_path / "wishlists.db")
    with sqlite3.connect(database) as connection:
        connection.executemany(
            "INSERT INTO items (platform,wishlist_id,item_id,name,price_cents,currency,available,"
            "first_seen,last_seen) VALUES ('example_store','LIST0001',?,?,?,'USD',1,"
            "'2026-01-01','2026-12-02')",
            [("NINE99", "At 999 cents", 999), ("TEN00", "At 1000 cents", 1000)],
        )
    client = TestClient(create_app(settings_for(str(database))))
    invalid = client.get("/api/v1/wishlists/items?price_below=9.999")
    assert "Invalid price_below value was ignored." in invalid.headers["x-notices"]
    assert invalid.json()["total"] == 4
    at_threshold = client.get("/api/v1/wishlists/items?price_below=9.99")
    assert "NINE99" not in {row["item_id"] for row in at_threshold.json()["items"]}
    above_threshold = client.get("/api/v1/wishlists/items?price_below=10")
    ids = {row["item_id"] for row in above_threshold.json()["items"]}
    assert "NINE99" in ids and "TEN00" not in ids


def test_wishlist_url_search_and_htmx_partial_preserve_shareable_state(tmp_path) -> None:
    database = build_wishlist_db(tmp_path / "wishlists.db")
    client = TestClient(create_app(settings_for(str(database))))
    response = client.get("/wishlists?q=ITEM0002&q_in=url&platform=example_registry&per_page=25")
    assert "Item 0002" in response.text
    assert "Item 0001" not in response.text
    partial = client.get(
        "/wishlists?q=Item+0001&age_min=365",
        headers={"HX-Request": "true"},
    )
    assert partial.status_code == 200
    assert "<!doctype html>" not in partial.text
    assert 'name="age_min"' in partial.text
    assert "Item 0001" in partial.text


def test_discount_filter_validation_and_list_price_boundary(tmp_path) -> None:
    invalid = params.parse_wishlist_state({"discount_min": ["17"]})
    assert invalid.discount_min is None
    assert invalid.notices
    database = build_wishlist_db(tmp_path / "wishlists.db")
    client = TestClient(create_app(settings_for(str(database))))
    response = client.get("/wishlists?discount_min=50")
    assert "Item 0001" in response.text
    assert "50%" in response.text
    assert "vs list price" in response.text
    assert '<option value="yes" selected>' in response.text


def test_changes_lists_and_item_detail_routes_use_fixture_history(tmp_path) -> None:
    database = build_wishlist_db(tmp_path / "wishlists.db")
    client = TestClient(create_app(settings_for(str(database))))
    changes = client.get("/wishlists/changes?type=price_change&direction=down")
    assert changes.status_code == 200
    assert "Item 0001" in changes.text
    assert "price_change" in changes.text
    lists = client.get("/wishlists/lists")
    assert lists.status_code == 200
    assert "example_store:LIST0001" in lists.text
    assert "orphaned" not in lists.text.lower()
    detail = client.get("/wishlists/item?platform=example_store&list=LIST0001&id=ITEM0001")
    assert detail.status_code == 200
    assert "USD 12.00 on 2026-12-02 00:00" in detail.text
    assert "<svg" not in detail.text
    assert "$24.00" in detail.text
    assert "$12.00" in detail.text
    assert "2026-10-01" in detail.text


def test_wishlist_history_routes_report_missing_and_unavailable_records(tmp_path) -> None:
    database = build_wishlist_db(tmp_path / "wishlists.db")
    client = TestClient(create_app(settings_for(str(database))))
    assert client.get("/wishlists/item").status_code == 400
    missing = client.get("/wishlists/item?platform=example_store&list=LIST0001&id=UNKNOWN")
    assert missing.status_code == 404
    assert "Item 0001" not in missing.text


def test_removed_wishlist_item_uses_latest_observation_name_and_currency(tmp_path) -> None:
    import sqlite3

    database = build_wishlist_db(tmp_path / "wishlists.db")
    with sqlite3.connect(database) as connection:
        connection.execute(
            "DELETE FROM items WHERE platform=? AND wishlist_id=? AND item_id=?",
            ("example_store", "LIST0001", "ITEM0001"),
        )
        connection.execute(
            "DELETE FROM item_observations WHERE platform=? AND wishlist_id=? AND item_id=?",
            ("example_store", "LIST0001", "ITEM0001"),
        )
        connection.executemany(
            "INSERT INTO item_observations "
            "(observed_at,platform,wishlist_id,item_id,name,price_cents,currency,present) "
            "VALUES (?,?,?,?,?,?,?,1)",
            [
                (
                    "2026-01-01T00:00:00Z",
                    "example_store",
                    "LIST0001",
                    "ITEM0001",
                    "Sample Item",
                    800,
                    "USD",
                ),
                (
                    "2026-01-02T00:00:00Z",
                    "example_store",
                    "LIST0001",
                    "ITEM0001",
                    "Sample Item Latest",
                    900,
                    "EUR",
                ),
            ],
        )

    response = TestClient(create_app(settings_for(str(database)))).get(
        "/wishlists/item?platform=example_store&list=LIST0001&id=ITEM0001"
    )

    assert response.status_code == 200
    assert "<h1>Sample Item Latest</h1>" in response.text
    assert "EUR 9.00" in response.text
    assert "multiple currencies" in response.text


def test_wishlist_chart_reports_unavailable_history_capability(tmp_path) -> None:
    import sqlite3

    database = build_wishlist_db(tmp_path / "wishlists.db")
    with sqlite3.connect(database) as connection:
        connection.execute("DROP TABLE item_observations")
    response = TestClient(create_app(settings_for(str(database)))).get(
        "/wishlists/item?platform=example_store&list=LIST0001&id=ITEM0001"
    )
    assert response.status_code == 200
    assert "Price history isn't available." in response.text


def test_wishlist_item_row_drawer_loads_full_price_chart(tmp_path) -> None:
    import sqlite3

    database = build_wishlist_db(tmp_path / "wishlists.db")
    with sqlite3.connect(database) as connection:
        connection.execute(
            "INSERT INTO item_observations "
            "(observed_at,platform,wishlist_id,item_id,name,price_cents,currency,available,"
            "present) "
            "VALUES (?,?,?,?,?,?,?,1,1)",
            (
                "2026-12-03T00:00:00Z",
                "example_store",
                "LIST0001",
                "ITEM0001",
                "Item 0001",
                1100,
                "USD",
            ),
        )
    client = TestClient(create_app(settings_for(str(database))))

    listing = client.get("/wishlists")
    drawer = client.get(
        "/wishlists/item?platform=example_store&list=LIST0001&id=ITEM0001",
        headers={"HX-Request": "true"},
    )

    assert 'aria-label="Open details for Item 0001"' in listing.text
    assert (
        'hx-get="/wishlists/item?platform=example_store&amp;list=LIST0001&amp;id=ITEM0001"'
        in listing.text
    )
    assert 'hx-target="#wishlist-detail-' in listing.text
    assert 'hx-swap="innerHTML"' in listing.text
    assert drawer.status_code == 200
    assert '<main id="main-content">' not in drawer.text
    assert 'viewBox="0 0 640 280"' in drawer.text
    assert "Retained item observations" in drawer.text
    assert "data-close-detail" in drawer.text
    assert "Item ID" in drawer.text and "Price and availability history" in drawer.text


def test_wishlist_item_detail_pages_newest_observations_with_visible_notice(tmp_path) -> None:
    import sqlite3
    from datetime import UTC, datetime, timedelta

    database = build_wishlist_db(tmp_path / "wishlists.db")
    with sqlite3.connect(database) as connection:
        connection.execute(
            "DELETE FROM item_observations WHERE platform=? AND wishlist_id=? AND item_id=?",
            ("example_store", "LIST0001", "ITEM0001"),
        )
        connection.executemany(
            "INSERT INTO item_observations "
            "(observed_at,platform,wishlist_id,item_id,name,price_cents,present) "
            "VALUES (?,?,?,?,?,?,1)",
            [
                (
                    (datetime(2026, 1, 1, tzinfo=UTC) + timedelta(minutes=index)).isoformat(),
                    "example_store",
                    "LIST0001",
                    "ITEM0001",
                    "Item 0001",
                    index + 1,
                )
                for index in range(121)
            ],
        )
    client = TestClient(create_app(settings_for(str(database))))

    url = "/wishlists/item?platform=example_store&list=LIST0001&id=ITEM0001"
    response = client.get(url)

    assert response.status_code == 200
    assert "Showing 100 of 121 observations." in response.text
    assert "Current USD 1.21" in response.text
    assert "2026-01-01 00:00 to 2026-01-01 02:00" in response.text
    assert 'viewBox="0 0 640 280"' in response.text
    assert "price-chart-point-hidden" in response.text
    assert 'style="' not in response.text
    assert "2026-01-01 02:00" in response.text
    assert "2026-01-01 00:21" in response.text
    observation_table = response.text.split("<caption>Retained item observations", 1)[1].split(
        "</table>", 1
    )[0]
    assert "2026-01-01 00:21" in observation_table
    assert "2026-01-01 00:00" not in observation_table
    assert "2026-01-01 00:20" not in observation_table
    assert 'name="page"' not in response.text
    assert "Next" in response.text
    second = client.get(url + "&page=2")
    assert "2026-01-01 00:00" in second.text
    second_table = second.text.split("<caption>Retained item observations", 1)[1].split(
        "</table>", 1
    )[0]
    assert "2026-01-01 00:20" in second_table
    assert "2026-01-01 00:21" not in second_table
    assert "Previous" in second.text
    invalid = client.get(url + "&page=-3")
    assert "Invalid page value was ignored." in invalid.text
    assert "2026-01-01 02:00" in invalid.text


def test_lists_empty_last_seen_rows_are_partitioned_once(tmp_path) -> None:
    import sqlite3

    database = build_wishlist_db(tmp_path / "wishlists.db")
    with sqlite3.connect(database) as connection:
        connection.execute("UPDATE items SET last_seen=''")
    response = TestClient(create_app(settings_for(str(database)))).get(
        "/wishlists/lists?sort=last_seen&dir=desc&per_page=250"
    )
    assert response.status_code == 200
    assert "2 lists" in response.text


def test_wishlist_items_degraded_notice_lists_missing_capabilities(tmp_path, monkeypatch) -> None:
    from dataclasses import replace

    database = build_wishlist_db(tmp_path / "wishlists.db")
    app = create_app(settings_for(str(database)))
    source = app.state.sources["wishlists"]
    original_status = source.status
    monkeypatch.setattr(
        source,
        "status",
        lambda: replace(
            original_status(), status="degraded", reason="", missing_features={"history": ["price"]}
        ),
    )
    response = TestClient(app).get("/wishlists")
    assert response.status_code == 200
    assert "Some optional wishlist features are unavailable" in response.text
    assert "history" in response.text


def test_changes_sort_defaults_forms_and_busy_stale_notice(tmp_path) -> None:
    database = build_wishlist_db(tmp_path / "wishlists.db")
    client = TestClient(create_app(settings_for(str(database))))
    response = client.get("/wishlists/changes?sort=name&dir=asc")
    assert 'href="/wishlists/changes?sort=date&amp;dir=desc"' in response.text
    assert 'href="/wishlists/changes?sort=to&amp;dir=desc"' in response.text
    assert 'name="sort" value="name"' in response.text
    assert 'name="dir" value="asc"' in response.text
    selected = client.get(
        "/wishlists/changes?type=price_change&direction=down&sort=to&dir=desc"
    ).text
    assert 'type="checkbox" name="type" value="price_change" checked' in selected
    assert '<option value="down" selected>' in selected
    lists = client.get("/wishlists/lists?sort=platform&dir=desc")
    assert 'name="sort" value="platform"' in lists.text
    assert 'name="dir" value="desc"' in lists.text


def test_changes_platform_sort_uses_platform_value_and_displays_list_name(tmp_path) -> None:
    import sqlite3

    database = build_wishlist_db(tmp_path / "wishlists.db")
    config = tmp_path / "synthetic-config.json"
    config.write_text(
        '{"wishlists":[{"platform":"alpha_store","name":"Zulu List",'
        '"identifier":"ALPHA0001"},{"platform":"zeta_store",'
        '"name":"Alpha List","identifier":"ZETA0001"}]}',
        encoding="utf-8",
    )
    with sqlite3.connect(database) as connection:
        connection.executemany(
            "INSERT INTO events (ts,platform,wishlist_id,event_type,item_id,name) "
            "VALUES (?,?,?,?,?,?)",
            [
                ("2026-12-01T00:00:00+00:00", "alpha_store", "ALPHA0001", "added", "A1", "A"),
                ("2026-12-02T00:00:00+00:00", "zeta_store", "ZETA0001", "added", "Z1", "Z"),
            ],
        )
    client = TestClient(create_app(settings_for(str(database), wishlist_config_path=str(config))))
    payload = client.get("/api/v1/wishlists/changes?sort=platform&dir=asc").json()
    platforms = [row["platform"] for row in payload["items"]]
    assert platforms[:2] == ["alpha_store", "example_store"]
    html = client.get("/wishlists/changes?sort=platform&dir=asc").text
    assert "Zulu List" in html
    assert "Alpha List" in html


def test_changes_and_lists_serve_warmed_results_as_stale_while_busy(tmp_path) -> None:
    import sqlite3

    database = build_wishlist_db(tmp_path / "wishlists.db")
    client = TestClient(create_app(settings_for(str(database), db_busy_timeout_ms=20)))
    changes_url = "/wishlists/changes?per_page=25"
    lists_url = "/wishlists/lists?per_page=25"
    assert client.get(changes_url).status_code == 200
    assert client.get(lists_url).status_code == 200
    writer = sqlite3.connect(database, timeout=0.02)
    try:
        writer.execute("BEGIN EXCLUSIVE")
        writer.execute("UPDATE items SET name='pending write' WHERE item_id='ITEM0001'")
        for url in (changes_url, lists_url):
            response = client.get(url)
            assert response.status_code == 200
            assert "possibly stale" in response.text.lower()
    finally:
        writer.rollback()
        writer.close()


def test_lists_without_config_do_not_mark_stored_lists_orphaned(tmp_path) -> None:
    database = build_wishlist_db(tmp_path / "wishlists.db")
    response = TestClient(create_app(settings_for(str(database)))).get("/wishlists/lists")
    assert "orphaned" not in response.text.lower()


def test_lists_mark_unconfigured_stored_list_orphaned_when_config_is_loaded(tmp_path) -> None:
    database = build_wishlist_db(tmp_path / "wishlists.db")
    config = tmp_path / "synthetic-config.json"
    config.write_text(
        '{"wishlists":[{"platform":"another_store","name":"Configured","identifier":"OTHER0001"}]}',
        encoding="utf-8",
    )
    response = TestClient(
        create_app(settings_for(str(database), wishlist_config_path=str(config)))
    ).get("/wishlists/lists")
    assert "orphaned" in response.text.lower()


def test_wishlist_discount_distinguishes_missing_history_from_no_reference(tmp_path) -> None:
    import sqlite3

    database = build_wishlist_db(tmp_path / "wishlists.db")
    with sqlite3.connect(database) as connection:
        connection.execute(
            "DELETE FROM item_observations WHERE platform=? AND wishlist_id=? AND item_id=?",
            ("example_registry", "https://example.test/person/placeholder", "ITEM0002"),
        )
        connection.execute(
            "INSERT INTO item_observations "
            "(observed_at,platform,wishlist_id,item_id,name,price_cents,present) "
            "VALUES (?,?,?,?,?,?,1)",
            (
                "2026-11-15T00:00:00+00:00",
                "example_registry",
                "https://example.test/person/placeholder",
                "ITEM0002",
                "Item 0002",
                2500,
            ),
        )
    response = TestClient(create_app(settings_for(str(database)))).get("/wishlists")
    assert "No reference price above current" in response.text
    assert "Insufficient history" not in response.text


def test_wishlist_items_filter_form_preserves_sort_and_direction(tmp_path) -> None:
    wishlist = build_wishlist_db(tmp_path / "wishlist.db")
    response = TestClient(create_app(settings_for(str(wishlist)))).get(
        "/wishlists?sort=price&dir=desc"
    )
    assert '<input type="hidden" name="sort" value="price">' in response.text
    assert '<input type="hidden" name="dir" value="desc">' in response.text


def test_wishlist_detail_has_safe_product_and_list_links_and_ignores_sentinel(tmp_path) -> None:
    import sqlite3

    database = build_wishlist_db(tmp_path / "wishlists.db")
    with sqlite3.connect(database) as connection:
        connection.execute(
            "UPDATE items SET product_url=?, compare_at_price_cents=-1 "
            "WHERE platform=? AND wishlist_id=? AND item_id=?",
            ("javascript:alert(1)", "example_store", "LIST0001", "ITEM0001"),
        )
    client = TestClient(
        create_app(
            settings_for(
                str(database),
                wishlist_url_templates={"example_store": "https://example.test/lists/{identifier}"},
            )
        )
    )
    unsafe = client.get("/wishlists/item?platform=example_store&list=LIST0001&id=ITEM0001")
    assert "javascript:alert" not in unsafe.text
    with sqlite3.connect(database) as connection:
        connection.execute(
            "UPDATE items SET product_url=?, compare_at_price_cents=-1 "
            "WHERE platform=? AND wishlist_id=? AND item_id=?",
            ("https://example.test/product/ITEM0001", "example_store", "LIST0001", "ITEM0001"),
        )
    response = client.get("/wishlists/item?platform=example_store&list=LIST0001&id=ITEM0001")
    assert 'href="https://example.test/product/ITEM0001"' in response.text
    assert 'href="https://example.test/lists/LIST0001"' in response.text
    assert "Compare-at price" not in response.text


def test_wishlist_detail_chart_excludes_negative_one_price_sentinel(tmp_path) -> None:
    import sqlite3

    database = build_wishlist_db(tmp_path / "wishlists.db")
    with sqlite3.connect(database) as connection:
        connection.execute(
            "DELETE FROM item_observations WHERE platform=? AND wishlist_id=? AND item_id=?",
            ("example_store", "LIST0001", "ITEM0001"),
        )
        connection.execute(
            "INSERT INTO item_observations "
            "(observed_at,platform,wishlist_id,item_id,name,price_cents,present) "
            "VALUES (?,?,?,?,?,-1,1)",
            ("2026-12-01T00:00:00+00:00", "example_store", "LIST0001", "ITEM0001", "Item"),
        )
    response = TestClient(create_app(settings_for(str(database)))).get(
        "/wishlists/item?platform=example_store&list=LIST0001&id=ITEM0001"
    )
    assert "No price recorded yet." in response.text


def test_sale_basis_precedence_and_changes_filters(tmp_path) -> None:
    database = build_wishlist_db(tmp_path / "wishlists.db")
    import sqlite3

    with sqlite3.connect(database) as connection:
        connection.execute(
            "INSERT INTO item_observations "
            "(observed_at, platform, wishlist_id, item_id, name, price_cents, present) "
            "VALUES (?, ?, ?, ?, ?, ?, 1)",
            (
                "2026-11-15T00:00:00+00:00",
                "example_registry",
                "https://example.test/person/placeholder",
                "ITEM0002",
                "Item 0002",
                5000,
            ),
        )
        connection.execute("UPDATE items SET price_cents=2500 WHERE item_id='ITEM0002'")
    client = TestClient(create_app(settings_for(str(database))))
    history_sale = client.get("/wishlists?discount_min=50&sale_basis=price_drop&available=no")
    assert "Item 0002" in history_sale.text
    assert "50% · price drop" in history_sale.text
    list_sale = client.get("/wishlists?discount_min=50&sale_basis=list_price")
    assert "Item 0001" in list_sale.text
    assert "Item 0002" not in list_sale.text
    filtered = client.get("/wishlists/changes?type=price_change&direction=down&q=Item+0001")
    assert "Item 0001" in filtered.text
    assert "Item 0002" not in filtered.text
    direction = client.get(
        "/wishlists/changes?type=price_change&direction=up&change_min=bad&change_max=bad"
    )
    assert "No changes match these filters." in direction.text
    assert 'name="change_min" value="bad"' in direction.text


def test_lists_include_never_stored_configured_entries(tmp_path) -> None:
    database = build_wishlist_db(tmp_path / "wishlists.db")
    config_path = tmp_path / "wishlist-config.json"
    config_path.write_text(
        '{"wishlists":[{"platform":"example_store","name":"Empty list",'
        '"identifier":"EMPTY0001","enabled":true}]}',
        encoding="utf-8",
    )
    client = TestClient(create_app(settings_for(str(database), wishlist_config_path=config_path)))
    response = client.get("/wishlists/lists")
    assert response.status_code == 200
    assert "Empty list" in response.text
    assert "never stored" in response.text


def test_more_wishlist_price_date_and_change_filters(tmp_path, monkeypatch) -> None:
    database = build_wishlist_db(tmp_path / "wishlists.db")
    client = TestClient(create_app(settings_for(str(database))))

    class FixedDateTime:
        @staticmethod
        def now(tz: tzinfo | None = None) -> datetime:
            return datetime(2026, 12, 2, tzinfo=tz or UTC)

    monkeypatch.setattr(routes_wishlists, "datetime", FixedDateTime)

    known = client.get("/wishlists?price_known=known")
    assert "Item 0001" in known.text and "Item 0002" not in known.text
    unknown = client.get("/wishlists?price_known=unknown")
    assert "Item 0002" in unknown.text and "Item 0001" not in unknown.text
    original = client.get("/wishlists?added_after=2024-12-15")
    assert "Item 0001" not in original.text
    recent = client.get("/wishlists?changed_within=90")
    assert "Item 0001" in recent.text


def test_legacy_wishlist_items_route_does_not_reference_missing_event_columns(tmp_path) -> None:
    database = build_wishlist_db(tmp_path / "legacy.db", variant="legacy")
    import sqlite3

    with sqlite3.connect(database) as connection:
        connection.execute(
            "INSERT INTO items VALUES (?, ?, ?, ?, ?, ?, ?, ?, ?, ?, ?)",
            (
                "example_store",
                "LIST0001",
                "LEGACY0001",
                "Legacy item",
                500,
                "USD",
                "",
                "",
                1,
                "2025-01-01T00:00:00+00:00",
                "2026-12-02T00:00:00+00:00",
            ),
        )
    client = TestClient(create_app(settings_for(str(database))))
    response = client.get("/wishlists")
    assert response.status_code == 200
    assert "Legacy item" in response.text


def test_changed_within_without_events_is_noticed_in_html_and_json(tmp_path) -> None:
    database = build_wishlist_db(tmp_path / "legacy.db", variant="legacy")
    client = TestClient(create_app(settings_for(str(database))))

    html_response = client.get("/wishlists?changed_within=30")
    api_response = client.get("/api/v1/wishlists/items?changed_within=30")

    notice = "changed_within requires event history and was ignored."
    assert html_response.status_code == 200
    assert html_response.text.count(notice) == 1
    assert api_response.status_code == 200
    import json

    assert json.loads(api_response.headers["x-notices"]).count(notice) == 1


def test_wishlist_age_tooltip_uses_original_first_added_event(tmp_path) -> None:
    database = build_wishlist_db(tmp_path / "wishlists.db")
    client = TestClient(create_app(settings_for(str(database))))

    response = client.get("/wishlists?q=Item+0001")

    assert response.status_code == 200
    assert (
        '<time datetime="2024-12-01T00:00:00+00:00" title="2024-12-01 00:00 UTC">' in response.text
    )


def test_wishlist_url_template_defaults_have_one_shared_source() -> None:
    from storm_monitor_explorer.config import DEFAULT_WISHLIST_URL_TEMPLATES, Settings

    settings = Settings(
        _env_file=None,
        auth_mode="none",
        allow_unauthenticated=True,
        host="127.0.0.1",
        wishlist_db_path="/tmp/synthetic.db",
    )

    assert settings.wishlist_url_templates == DEFAULT_WISHLIST_URL_TEMPLATES


def test_platform_and_unknown_price_filters_do_not_leak_null_price_other_platform(
    tmp_path,
) -> None:
    database = build_wishlist_db(tmp_path / "wishlists.db")
    import sqlite3

    with sqlite3.connect(database) as connection:
        connection.execute(
            "INSERT INTO items "
            "(platform,wishlist_id,item_id,name,price_cents,currency,available,"
            "first_seen,last_seen) "
            "VALUES ('example_store','LIST0001','ITEM0003','Item 0003',NULL,'USD',1,?,?)",
            ("2026-01-01T00:00:00+00:00", "2026-12-02T00:00:00+00:00"),
        )
        connection.execute(
            "INSERT INTO items "
            "(platform,wishlist_id,item_id,name,price_cents,currency,available,"
            "first_seen,last_seen) "
            "VALUES ('example_registry','LIST0002','NULL0001','Null registry item',"
            "NULL,'USD',1,?,?)",
            ("2026-01-01T00:00:00+00:00", "2026-12-02T00:00:00+00:00"),
        )
    client = TestClient(create_app(settings_for(str(database))))
    response = client.get("/wishlists?platform=example_store&price_known=unknown")
    assert response.status_code == 200
    assert "Item 0003" in response.text
    assert "Item 0002" not in response.text
    assert "Null registry item" not in response.text


def test_reference_query_cache_reuses_and_invalidates_database_snapshots(tmp_path) -> None:
    import sqlite3

    database = build_wishlist_db(tmp_path / "wishlists.db")
    app = create_app(settings_for(str(database)))
    source = app.state.sources["wishlists"]
    first, _ = source.read_cached(
        "count-items",
        lambda connection: connection.execute("SELECT COUNT(*) FROM items").fetchone()[0],
    )
    second, _ = source.read_cached(
        "count-items",
        lambda connection: connection.execute("SELECT COUNT(*) FROM items").fetchone()[0],
    )
    assert first == second == 2
    with sqlite3.connect(database) as connection:
        connection.execute(
            "INSERT INTO items (platform, wishlist_id, item_id, name) "
            "VALUES ('example_store','LIST0001','ITEM0003','Item 0003')"
        )
    updated, _ = source.read_cached(
        "count-items",
        lambda connection: connection.execute("SELECT COUNT(*) FROM items").fetchone()[0],
    )
    assert updated == 3


def test_wishlist_reference_map_is_cached_across_requests_and_invalidated_on_change(
    tmp_path, monkeypatch
) -> None:
    import sqlite3

    from storm_monitor_explorer.web import routes_wishlists

    database = build_wishlist_db(tmp_path / "wishlists.db")
    client = TestClient(create_app(settings_for(str(database))))
    calls = 0
    age_calls = 0
    original = routes_wishlists.wishlist_reference_map
    original_age = routes_wishlists.wishlist_age_map

    def count_reference_map(*args, **kwargs):
        nonlocal calls
        calls += 1
        return original(*args, **kwargs)

    def count_age_map(*args, **kwargs):
        nonlocal age_calls
        age_calls += 1
        return original_age(*args, **kwargs)

    monkeypatch.setattr(routes_wishlists, "wishlist_reference_map", count_reference_map)
    monkeypatch.setattr(routes_wishlists, "wishlist_age_map", count_age_map)
    assert "Item 0001" in client.get("/wishlists").text
    assert "Item 0002" in client.get("/wishlists?sort=price").text
    assert calls == 1
    assert age_calls == 1
    with sqlite3.connect(database) as connection:
        connection.execute(
            "INSERT INTO items (platform, wishlist_id, item_id, name) "
            "VALUES ('example_store','LIST0001','ITEM0003','Item 0003')"
        )
    assert "Item 0003" in client.get("/wishlists?sort=name").text
    assert calls == 2
    assert age_calls == 2


def test_wishlist_sale_derivations_run_once_across_minutes_on_one_snapshot(
    tmp_path, monkeypatch
) -> None:
    from datetime import UTC, datetime, timedelta

    from storm_monitor_explorer import app as app_module
    from storm_monitor_explorer.web import routes_wishlists

    database = build_wishlist_db(tmp_path / "wishlists.db")
    first_now = datetime.now(UTC).replace(second=30, microsecond=0)
    calls_to_now = 0

    class FixedDateTime(datetime):
        @classmethod
        def now(cls, tz=None):
            nonlocal calls_to_now
            calls_to_now += 1
            return first_now if calls_to_now == 1 else first_now + timedelta(minutes=1)

    monkeypatch.setattr(routes_wishlists, "datetime", FixedDateTime)
    calls = 0
    original = routes_wishlists.wishlist_sale_map

    def count_sale_map(*args, **kwargs):
        nonlocal calls
        calls += 1
        return original(*args, **kwargs)

    monkeypatch.setattr(routes_wishlists, "wishlist_sale_map", count_sale_map)
    monkeypatch.setattr(app_module, "wishlist_sale_map", count_sale_map)
    client = TestClient(create_app(settings_for(str(database))))
    first = client.get("/wishlists?q=Item%200001")
    second = client.get("/wishlists?q=Item%200002")
    assert first.status_code == second.status_code == 200
    assert calls == 1
    row = next(
        row
        for row in client.get("/api/v1/wishlists/items").json()["items"]
        if row["item_id"] == "ITEM0001"
    )
    assert (row["reference_cents"], row["sale_basis"], row["discount_pct"]) == (
        2400,
        "list_price",
        50.0,
    )
    import sqlite3

    with sqlite3.connect(database) as connection:
        connection.execute("UPDATE items SET compare_at_price_cents=3000 WHERE item_id='ITEM0001'")
    updated = client.get("/api/v1/wishlists/items").json()["items"]
    row = next(row for row in updated if row["item_id"] == "ITEM0001")
    assert (row["reference_cents"], row["sale_basis"], row["discount_pct"]) == (
        3000,
        "list_price",
        60.0,
    )
    assert calls == 2


def test_snapshot_data_version_invalidates_when_stat_identity_is_preserved(tmp_path) -> None:
    import os
    import sqlite3

    wishlist = build_wishlist_db(tmp_path / "wishlist.db")
    client = TestClient(create_app(settings_for(str(wishlist))))
    original = client.get("/wishlists")
    assert "Item 0001" in original.text
    original_stat = wishlist.stat()
    with sqlite3.connect(wishlist) as database:
        database.execute("UPDATE items SET name='Neww 0001' WHERE item_id='ITEM0001'")
    assert wishlist.stat().st_size == original_stat.st_size
    os.utime(wishlist, ns=(original_stat.st_atime_ns, original_stat.st_mtime_ns))
    refreshed = client.get("/wishlists")
    assert "Neww 0001" in refreshed.text
    assert "Item 0001" not in refreshed.text


def test_last_change_uses_latest_event_and_only_a_latest_decrease(tmp_path) -> None:
    import sqlite3

    database = build_wishlist_db(tmp_path / "wishlists.db")
    with sqlite3.connect(database) as connection:
        connection.execute("DROP TABLE item_observations")
        connection.execute("UPDATE items SET compare_at_price_cents=-1")
        for item_id, name, price in (
            ("DROP_RISE", "Drop then rise", 1500),
            ("RISE_DROP", "Rise then drop", 1000),
        ):
            connection.execute(
                "INSERT INTO items (platform,wishlist_id,item_id,name,price_cents,currency,"
                "available,first_seen,last_seen,compare_at_price_cents) "
                "VALUES ('example_store','LIST0001',?,?,?,'USD',1,'2026-01-01','2026-12-01',-1)",
                (item_id, name, price),
            )
        events = [
            ("2026-10-01", "DROP_RISE", "Drop then rise", 2000, 1000),
            ("2026-11-01", "DROP_RISE", "Drop then rise", 1000, 1500),
            ("2026-10-01", "RISE_DROP", "Rise then drop", 1000, 2000),
            ("2026-11-01", "RISE_DROP", "Rise then drop", 2000, 1000),
        ]
        connection.executemany(
            "INSERT INTO events (ts,platform,wishlist_id,event_type,item_id,name,"
            "from_price_cents,to_price_cents) VALUES (?, 'example_store','LIST0001',"
            "'price_change',?,?,?,?)",
            events,
        )
    client = TestClient(create_app(settings_for(str(database))))
    response = client.get("/wishlists?discount_min=0&sale_basis=last_change")
    assert response.status_code == 200
    assert "Rise then drop" in response.text
    assert "Drop then rise" not in response.text


def test_history_capability_with_empty_lookback_does_not_use_last_change(tmp_path) -> None:
    import sqlite3
    from datetime import UTC, datetime

    database = build_wishlist_db(tmp_path / "wishlists.db")
    with sqlite3.connect(database) as connection:
        connection.execute("UPDATE item_observations SET observed_at='2020-01-01T00:00:00Z'")
        connection.execute("UPDATE items SET compare_at_price_cents=-1 WHERE item_id='ITEM0001'")
        connection.execute(
            "INSERT INTO events (ts,platform,wishlist_id,event_type,item_id,name,"
            "from_price_cents,to_price_cents) VALUES "
            "('2026-11-01','example_store','LIST0001','price_change','ITEM0001','Item 0001',"
            "2400,1200)"
        )
        result = wishlists.wishlist_sale_map(connection, datetime(2026, 12, 1, tzinfo=UTC), 90)
    assert result[("example_store", "LIST0001", "ITEM0001")] == (None, None, None)


def test_wishlist_observation_query_indexes_cover_startup_and_sale_lookup(tmp_path) -> None:
    import sqlite3
    from datetime import UTC, datetime

    database = build_wishlist_db(tmp_path / "wishlists.db")
    with sqlite3.connect(database) as connection:
        connection.executemany(
            "INSERT INTO item_observations "
            "(observed_at,platform,wishlist_id,item_id,name,present) "
            "VALUES (?, 'example_store','LIST0001','ITEM0001','Synthetic',1)",
            (("2026-12-08T00:00:00+00:00",), ("2026-12-09T00:00:00+00:00",)),
        )
        anchor = wishlists.wishlist_sale_anchor(connection, datetime(2026, 12, 10, tzinfo=UTC))
        anchor_plan = connection.execute(
            "EXPLAIN QUERY PLAN SELECT observed_at FROM item_observations "
            "WHERE observed_at<>'' ORDER BY observed_at DESC LIMIT 1"
        ).fetchall()
        sale_plan = connection.execute(
            "EXPLAIN QUERY PLAN SELECT MAX(o.price_cents) FROM item_observations o "
            "WHERE o.platform=? AND o.wishlist_id=? AND o.item_id=? AND o.present=1 "
            "AND o.price_cents>0 AND julianday(o.observed_at)>=julianday(?)",
            ("example_store", "LIST0001", "ITEM0001", "2026-09-02T00:00:00+00:00"),
        ).fetchall()
        list_plan = connection.execute(
            "EXPLAIN QUERY PLAN SELECT observed_at FROM item_observations "
            "WHERE platform=? AND wishlist_id=? AND observed_at<>'' "
            "ORDER BY observed_at DESC LIMIT 1",
            ("example_store", "LIST0001"),
        ).fetchall()

    assert anchor == datetime(2026, 12, 9, tzinfo=UTC)
    assert any("idx_item_observations_observed_at" in str(row) for row in anchor_plan)
    assert any("idx_item_observations_list_time" in str(row) for row in list_plan)
    assert any("idx_item_observations_sale_lookup" in str(row) for row in sale_plan)


def test_wishlist_original_first_seen_filter_sort_and_display_share_definition(tmp_path) -> None:
    import sqlite3

    database = build_wishlist_db(tmp_path / "wishlists.db")
    with sqlite3.connect(database) as connection:
        connection.execute(
            "INSERT INTO items (platform,wishlist_id,item_id,name,price_cents,currency,available,"
            "first_seen,last_seen,compare_at_price_cents) VALUES "
            "('example_store','LIST0001','EARLY_FIRST','Earlier first seen',1000,'USD',1,"
            "'2020-01-01T00:00:00Z','2026-12-02T00:00:00Z',-1)"
        )
        connection.execute(
            "INSERT INTO events (ts,platform,wishlist_id,event_type,item_id,name,to_price_cents) "
            "VALUES ('2025-01-01T00:00:00Z','example_store','LIST0001','added',"
            "'EARLY_FIRST','Earlier first seen',1000)"
        )
    client = TestClient(create_app(settings_for(str(database))))
    sorted_rows = client.get("/api/v1/wishlists/items?sort=age&dir=desc").json()["items"]
    assert sorted_rows[0]["item_id"] == "EARLY_FIRST"
    filtered = client.get("/api/v1/wishlists/items?added_before=2021-01-01&sort=age&dir=desc")
    assert filtered.status_code == 200
    assert [row["item_id"] for row in filtered.json()["items"]] == ["EARLY_FIRST"]
    assert filtered.json()["items"][0]["original_first_seen"] == "2020-01-01T00:00:00Z"


def test_wishlist_serialized_links_keep_explicit_sort_and_configured_page_size(tmp_path) -> None:
    from urllib.parse import parse_qs, urlsplit

    from storm_monitor_explorer.web.params import WishlistFilterState
    from storm_monitor_explorer.web.routes_wishlists import _query_url

    settings = settings_for(str(tmp_path / "synthetic.db"), default_page_size=25)
    state = WishlistFilterState(discount_min=20, sort="age", direction="desc", per_page=100)
    encoded = parse_qs(urlsplit(_query_url(state, settings)).query)
    assert encoded["sort"] == ["age"]
    assert encoded["dir"] == ["desc"]
    assert encoded["per_page"] == ["100"]
    state.per_page = 25
    default_size = parse_qs(urlsplit(_query_url(state, settings)).query)
    assert "per_page" not in default_size


def test_wishlist_busy_query_returns_retry_response(tmp_path, monkeypatch) -> None:
    import sqlite3

    database = build_wishlist_db(tmp_path / "wishlists.db")
    app = create_app(settings_for(str(database)))
    source = app.state.sources["wishlists"]

    def busy(*_args, **_kwargs):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(source, "read_cached", busy)
    response = TestClient(app).get("/wishlists?q=Item+0001")
    assert response.status_code == 503
    assert response.headers["retry-after"] == "2"
    assert "Source busy, retrying shortly." in response.text


def test_root_path_is_applied_to_login_redirect_and_shared_navigation(tmp_path) -> None:
    database = build_wishlist_db(tmp_path / "wishlists.db")
    import sqlite3

    with sqlite3.connect(database) as db:
        db.executemany(
            "INSERT INTO items (platform,wishlist_id,item_id,name,price_cents,currency,available,"
            "first_seen,last_seen,product_url) VALUES (?,?,?,?,?,?,?,?,?,?)",
            [
                (
                    "example_store",
                    "LIST0001",
                    f"EXTRA{index:03d}",
                    f"Extra {index:03d}",
                    1000,
                    "USD",
                    1,
                    "2026-12-01T00:00:00Z",
                    "2026-12-05T00:00:00Z",
                    f"https://example.test/item/{index:03d}",
                )
                for index in range(26)
            ],
        )
    from argon2 import PasswordHasher

    config = Settings(
        _env_file=None,
        wishlist_db_path=database,
        root_path="/monitor",
        auth_mode="password",
        auth_username="admin",
        auth_password_hash=PasswordHasher().hash("secret"),
        session_secret="A" * 44,
    )
    client = TestClient(create_app(config), follow_redirects=False)
    response = client.get("/wishlists")
    assert response.status_code == 303
    assert response.headers["location"] == "/monitor/login?next=%2Fmonitor%2Fwishlists"


def test_invalid_dates_emit_one_notice_and_changes_lists_are_paged(tmp_path) -> None:
    database = build_wishlist_db(tmp_path / "wishlists.db")
    client = TestClient(create_app(settings_for(str(database))))
    response = client.get("/wishlists?age_min=999&age_min=bad&price_below=nan")
    assert response.text.count("Invalid age_min value was ignored.") == 1
    assert "Invalid price_below value was ignored." in response.text
    changes = client.get("/wishlists/changes?page=2&per_page=25")
    lists = client.get("/wishlists/lists?page=2&per_page=25")
    assert "Pagination" in changes.text and "Pagination" in lists.text
    invalid_changes = client.get("/wishlists/changes?change_min=nan&date_before=2026-02-30")
    assert invalid_changes.text.count("Invalid change_min value was ignored.") == 1
    assert invalid_changes.text.count("Invalid date_before date was ignored.") == 1


def test_notice_lists_do_not_leak_between_cached_requests_or_duplicate(tmp_path) -> None:
    database = build_wishlist_db(tmp_path / "wishlists.db")
    client = TestClient(create_app(settings_for(str(database))))
    url = "/wishlists?age_min=999&price_below=nan"
    first = client.get(url).text
    second = client.get(url).text
    assert first.count("Invalid age_min value was ignored.") == 1
    assert second.count("Invalid age_min value was ignored.") == 1
    assert first.count("Invalid price_below value was ignored.") == 1
    assert second.count("Invalid price_below value was ignored.") == 1
    assert client.get("/wishlists").text.count("Invalid age_min value was ignored.") == 0


def test_root_path_is_applied_to_login_form_logout_tabs_pagination_and_assets(tmp_path) -> None:
    import sqlite3

    database = build_wishlist_db(tmp_path / "wishlists.db")
    with sqlite3.connect(database) as db:
        db.executemany(
            "INSERT INTO items (platform,wishlist_id,item_id,name,price_cents,currency,available,"
            "first_seen,last_seen,product_url) VALUES (?,?,?,?,?,?,?,?,?,?)",
            [
                (
                    "example_store",
                    "LIST0001",
                    f"EXTRA{index:03d}",
                    f"Extra {index:03d}",
                    1000,
                    "USD",
                    1,
                    "2026-12-01T00:00:00Z",
                    "2026-12-05T00:00:00Z",
                    f"https://example.test/item/{index:03d}",
                )
                for index in range(26)
            ],
        )
    from argon2 import PasswordHasher

    config = Settings(
        _env_file=None,
        wishlist_db_path=database,
        root_path="/monitor",
        auth_mode="password",
        auth_password_hash=PasswordHasher().hash("password"),
        session_secret="A" * 44,
    )
    client = TestClient(create_app(config), follow_redirects=False, base_url="https://testserver")
    redirect = client.get("/wishlists")
    assert redirect.headers["location"] == "/monitor/login?next=%2Fmonitor%2Fwishlists"
    login = client.get("/login?next=%2Fmonitor%2Fwishlists")
    assert 'action="/monitor/login"' in login.text
    assert 'name="next" value="/monitor/wishlists"' in login.text
    token = __import__("re").search(r'name="csrf_token" value="([^"]+)"', login.text)[1]
    assert "path=/monitor" in login.headers["set-cookie"].lower()
    client.cookies.set("session", client.cookies.get("session", path="/monitor"), path="/")
    signed_in = client.post(
        "/login",
        data={
            "username": "admin",
            "password": "password",
            "csrf_token": token,
            "next": "//outside.invalid",
        },
    )
    assert signed_in.headers["location"] == "/monitor/"
    client.cookies.set("session", client.cookies.get("session", path="/monitor"), path="/")
    login = client.get("/login")
    client.cookies.set("session", client.cookies.get("session", path="/monitor"), path="/")
    token = __import__("re").search(r'name="csrf_token" value="([^\"]+)"', login.text)[1]
    signed_in_under_root = client.post(
        "/login",
        data={
            "username": "admin",
            "password": "password",
            "csrf_token": token,
            "next": "/status",
        },
    )
    assert signed_in_under_root.headers["location"] == "/monitor/status"
    client.cookies.set("session", client.cookies.get("session", path="/monitor"), path="/")
    page = client.get("/wishlists?price_below=12.50&per_page=25")
    assert 'href="/monitor/wishlists/changes"' in page.text
    assert 'href="/monitor/static/css/app.css"' in page.text
    assert 'action="/monitor/logout"' in page.text
    assert 'href="/monitor/wishlists?' in page.text
    assert "price_below=12.5" in page.text
    assert 'hx-get="/monitor/wishlists"' in page.text
    assert 'href="/monitor/wishlists?page=2' in page.text
    logout_token = __import__("re").search(r'name="csrf_token" value="([^"]+)"', page.text)[1]
    client.cookies.set("session", client.cookies.get("session", path="/monitor"), path="/")
    logout = client.post("/logout", data={"csrf_token": logout_token})
    assert logout.status_code == 200
    assert 'src="/monitor/static/js/logout.js"' in logout.text
    assert 'data-redirect="/monitor/login"' in logout.text


def test_wishlist_canonical_links_omit_defaults_and_sort_parameter_order() -> None:
    from storm_monitor_explorer.web.params import parse_wishlist_state
    from storm_monitor_explorer.web.routes_wishlists import _query_url

    settings = Settings(
        _env_file=None,
        auth_mode="none",
        allow_unauthenticated=True,
        host="127.0.0.1",
        wishlist_db_path="/synthetic.db",
    )
    one = parse_wishlist_state({"q": ["A B"], "page": ["1"], "per_page": ["50"]})
    two = parse_wishlist_state({"per_page": ["50"], "q": ["A B"], "page": ["1"]})
    assert _query_url(one, settings) == _query_url(two, settings)
    assert _query_url(one, settings) == "/wishlists?q=A+B"


def test_all_pages_share_one_ordered_navigation_for_configured_sources(tmp_path) -> None:
    import re

    from tests.fixtures.builders import build_adult_db

    wishlist = build_wishlist_db(tmp_path / "wishlists.db")
    trakt = build_trakt_db(tmp_path / "trakt.db")
    adult = build_adult_db(tmp_path / "adult" / "state.db")
    app_settings = settings_for(
        str(wishlist),
        trakt_db_path=str(trakt),
        adult_db_path=str(adult),
        adult_tab_label="Media",
        adult_tab_slug="media",
        root_path="/monitor",
    )
    client = TestClient(create_app(app_settings))
    responses = [
        client.get("/"),
        client.get("/wishlists"),
        client.get("/wishlists/changes"),
        client.get("/wishlists/lists"),
        client.get("/trakt"),
        client.get("/media"),
        client.get("/status", headers={"accept": "text/html"}),
    ]
    navs = []
    for response in responses:
        match = re.search(r'<nav aria-label="Sources">(.*?)</nav>', response.text, re.S)
        assert match is not None
        navs.append(re.findall(r'href="([^"]+)"[^>]*>([^<]+)</a>', match[1]))
    assert all(entries == navs[0] for entries in navs)
    assert [label.strip() for _, label in navs[0]] == [
        "Wishlists",
        "Changes",
        "Lists",
        "Trakt",
        "Media",
        "Status",
    ]
    assert 'aria-current="page"' in responses[5].text


def test_every_wishlist_sort_works_with_legacy_and_empty_current_databases(tmp_path) -> None:
    import sqlite3

    sorts = tuple(params.SORT_DEFAULTS)
    paths = [
        build_wishlist_db(tmp_path / "legacy.db", variant="legacy", items=[]),
        build_wishlist_db(tmp_path / "empty.db", items=[]),
    ]
    for path in paths:
        client = TestClient(create_app(settings_for(str(path))))
        for sort in sorts:
            for url in (
                f"/wishlists?sort={sort}",
                f"/api/v1/wishlists/items?sort={sort}",
                f"/wishlists/items.csv?sort={sort}",
            ):
                response = client.get(url)
                assert response.status_code == 200, (path, url, response.text)
                if url.startswith("/api/"):
                    assert response.json()["items"] == []
    with sqlite3.connect(paths[1]) as db:
        assert db.execute("SELECT COUNT(*) FROM items").fetchone()[0] == 0


def test_home_links_to_all_enabled_sources_and_navigation_gates_changes(tmp_path) -> None:
    from tests.fixtures.builders import build_adult_db

    wishlist = build_wishlist_db(tmp_path / "wishlist.db", variant="legacy")
    trakt = build_trakt_db(tmp_path / "trakt.db")
    adult = build_adult_db(tmp_path / "adult" / "state.db")
    settings = settings_for(str(wishlist), trakt_db_path=trakt, adult_db_path=adult)
    client = TestClient(create_app(settings))
    home = client.get("/").text
    assert "Browse wishlists" in home
    assert "Browse Trakt" in home
    assert "Browse Videos" in home
    assert ">Changes</a>" not in home


def test_detail_cache_key_is_unambiguous_for_colon_containing_components() -> None:
    from storm_monitor_explorer.web.context import unambiguous_cache_key

    assert unambiguous_cache_key("item", "a:b", "c", "d") != unambiguous_cache_key(
        "item", "a", "b:c", "d"
    )


def test_changes_platform_list_facets_money_and_resolved_wishlist_name(tmp_path) -> None:
    database = build_wishlist_db(tmp_path / "wishlists.db")
    config_path = tmp_path / "wishlist-config.json"
    config_path.write_text(
        '{"wishlists":[{"platform":"example_store","name":"Readable list",'
        '"identifier":"LIST0001","enabled":true}]}',
        encoding="utf-8",
    )
    client = TestClient(create_app(settings_for(str(database), wishlist_config_path=config_path)))
    filtered = client.get("/wishlists/changes?platform=example_store&list=LIST0001")
    assert filtered.status_code == 200
    assert 'type="checkbox" name="platform" value="example_store" checked' in filtered.text
    assert 'type="checkbox" name="list" value="LIST0001" checked' in filtered.text
    assert "Readable list" in filtered.text
    assert "example_store · Readable list" in filtered.text
    assert "https://example.test/person/placeholder" not in filtered.text
    assert "$12.00" in filtered.text or "$10.00" in filtered.text
    assert "LIST0002" not in filtered.text


def test_changes_from_to_columns_sort_both_ways_and_removed_history_link(tmp_path) -> None:
    import sqlite3

    database = build_wishlist_db(tmp_path / "wishlists.db")
    with sqlite3.connect(database) as connection:
        connection.execute(
            "INSERT INTO events (ts, platform, wishlist_id, event_type, item_id, name) "
            "VALUES ('2026-12-01T00:00:00+00:00','example_store','LIST0001','removed',"
            "'ITEM0001','Removed item')"
        )
        connection.execute(
            "INSERT INTO item_observations "
            "(observed_at,platform,wishlist_id,item_id,name,present) "
            "VALUES ('2026-12-01T00:00:00+00:00','example_store','LIST0001','ITEM0001',"
            "'Removed item',0)"
        )
    client = TestClient(create_app(settings_for(str(database))))
    for key in ("from", "to"):
        for direction in ("asc", "desc"):
            response = client.get(f"/wishlists/changes?sort={key}&dir={direction}")
            assert response.status_code == 200
            aria = "ascending" if direction == "asc" else "descending"
            assert any(
                attrs.get("scope") == "col" and attrs.get("aria-sort") == aria and href is not None
                for attrs, _, href in table_headers(response.text)
            )
            assert f"sort={key}" in response.text
    removed = client.get("/wishlists/changes?type=removed")
    assert "/wishlists/item?platform=example_store" in removed.text


def test_lists_show_design_metrics_links_and_sortable_columns(tmp_path) -> None:
    database = build_wishlist_db(tmp_path / "wishlists.db")
    client = TestClient(create_app(settings_for(str(database))))
    response = client.get("/wishlists/lists")
    assert response.status_code == 200
    assert "built-in method items" not in response.text
    assert ">1</a>" in response.text
    for label in ("Oldest item", "Links"):
        assert label in response.text
    assert 'href="/wishlists?platform=example_store' in response.text
    assert "sort=oldest" in response.text
    assert 'href="/wishlists?platform=example_store&amp;list=LIST0001' in response.text
    assert "price_known=unknown" in response.text


def test_lists_empty_last_seen_is_null_and_last_updated_falls_back(tmp_path) -> None:
    import sqlite3

    database = build_wishlist_db(tmp_path / "wishlists.db")
    with sqlite3.connect(database) as connection:
        connection.execute("UPDATE items SET last_seen='' WHERE wishlist_id='LIST0001'")
        connection.execute("UPDATE items SET last_seen=NULL WHERE wishlist_id='LIST0002'")
    client = TestClient(create_app(settings_for(str(database))))
    response = client.get("/wishlists/lists?sort=last_seen&dir=desc")
    assert response.status_code == 200
    assert "2026-" in response.text
    assert response.text.index("list=LIST0001") < response.text.index("list=https%3A")


def test_lists_on_sale_count_matches_any_discount_items_view(tmp_path) -> None:
    database = build_wishlist_db(tmp_path / "wishlists.db")
    client = TestClient(create_app(settings_for(str(database))))
    lists_html = client.get("/wishlists/lists?q=LIST0001").text
    sale_items = client.get("/api/v1/wishlists/items?list=LIST0001&discount_min=0").json()
    assert f">{sale_items['total']}<" in lists_html


def test_display_timestamps_use_configured_zone_and_invalid_values_render_dash(tmp_path) -> None:
    database = build_wishlist_db(tmp_path / "wishlists.db")
    client = TestClient(
        create_app(settings_for(str(database), display_timezone="America/Los_Angeles"))
    )
    response = client.get("/wishlists/item?platform=example_store&list=LIST0001&id=ITEM0001")
    assert response.status_code == 200
    assert "2026-09-30 17:00 PDT" in response.text
    assert 'datetime="2026-10-01T00:00:00+00:00"' in response.text
    assert "—" in response.text
    filter_fn = client.app.state.templates.env.filters["local_dt"]
    assert filter_fn("2026-01-15T12:00:00+00:00") == "2026-01-15 04:00 PST"
    assert filter_fn("bad timestamp") == "—"


def test_changes_screen_has_labeled_event_badges_filters_columns_and_sorts(tmp_path) -> None:
    import sqlite3

    database = build_wishlist_db(tmp_path / "wishlists.db")
    with sqlite3.connect(database) as connection:
        connection.executemany(
            "INSERT INTO events (ts,platform,wishlist_id,event_type,item_id,name) "
            "VALUES ('2026-12-03T00:00:00Z','example_store','LIST0001',?,?,?)",
            [
                (kind, f"ITEM-{kind}", f"{kind} sample")
                for kind in ("added", "removed", "availability_change")
            ],
        )
    client = TestClient(create_app(settings_for(str(database))))
    response = client.get("/wishlists/changes?sort=event&dir=asc")
    assert response.status_code == 200
    html = response.text
    for label in ("Added", "Removed", "Price change", "Availability change"):
        assert f">{label}</span>" in html
    assert 'class="col-platform"' in html
    assert 'class="toolbar-visible"' in html
    assert 'class="toolbar-more"' not in html
    for name in (
        "q",
        "type",
        "platform",
        "list",
        "direction",
        "date_after",
        "date_before",
        "change_min",
        "change_max",
    ):
        assert f'name="{name}"' in html
    assert has_sort_header(html, "Event", "ascending")
    assert has_sort_header(html, "Time", "none")
    assert all(
        attrs.get("aria-sort") in {"ascending", "descending", "none"} and href
        for attrs, _, href in table_headers(html)
        if attrs.get("scope") == "col" and "aria-sort" in attrs
    )
    assert "example_store · example_store:LIST0001" in html


def test_lists_screen_hides_secondary_columns_and_keeps_sortable_drilldowns(tmp_path) -> None:
    database = build_wishlist_db(tmp_path / "wishlists.db")
    client = TestClient(create_app(settings_for(str(database))))
    response = client.get("/wishlists/lists?sort=items&dir=desc")
    html = response.text
    assert response.status_code == 200
    assert 'class="col-unknown-price"' in html
    assert 'class="col-oldest"' in html
    assert has_sort_header(html, "Items", "descending")
    assert has_sort_header(html, "Unknown price", "none")
    assert all(
        attrs.get("aria-sort") in {"ascending", "descending", "none"} and href
        for attrs, _, href in table_headers(html)
        if attrs.get("scope") == "col" and "aria-sort" in attrs
    )
    assert 'href="/wishlists?platform=example_store&amp;list=LIST0001&amp;available=yes"' in html
    assert "Open list" in html
