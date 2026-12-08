"""Trakt view tests use only synthetic, vendored-schema fixture data."""

import sqlite3

from fastapi.testclient import TestClient
from tests.fixtures.builders import build_trakt_db, build_wishlist_db
from tests.unit.html_helpers import has_sort_header, table_headers

from storm_monitor_explorer.app import create_app
from storm_monitor_explorer.config import Settings


def make_settings(wishlist_path: str, trakt_path: str) -> Settings:
    return Settings(
        _env_file=None,
        auth_mode="none",
        allow_unauthenticated=True,
        host="127.0.0.1",
        wishlist_db_path=wishlist_path,
        trakt_db_path=trakt_path,
    )


def test_trakt_requires_titles_table_and_renders_prerequisite_error(tmp_path) -> None:
    wishlist = build_wishlist_db(tmp_path / "wishlists.db")
    trakt = build_trakt_db(tmp_path / "trakt.db", variant="no_watchlist")
    client = TestClient(create_app(make_settings(str(wishlist), str(trakt))))
    response = client.get("/trakt")
    assert response.status_code == 503
    assert "watchlist_items" in response.text


def test_trakt_without_notification_log_still_renders_watchlist(tmp_path) -> None:
    wishlist = build_wishlist_db(tmp_path / "wishlists.db")
    trakt = build_trakt_db(tmp_path / "trakt.db", variant="legacy")
    client = TestClient(create_app(make_settings(str(wishlist), str(trakt))))
    response = client.get("/trakt")
    assert response.status_code == 200
    assert "Title 0001" in response.text
    alerts = client.get("/trakt/alerts")
    assert alerts.status_code == 404


def test_busy_trakt_items_uses_stale_result_or_two_second_retry(tmp_path, monkeypatch) -> None:
    from dataclasses import replace

    wishlist = build_wishlist_db(tmp_path / "wishlists.db")
    trakt = build_trakt_db(tmp_path / "trakt.db")
    client = TestClient(create_app(make_settings(str(wishlist), str(trakt))))
    source = client.app.state.sources["trakt"]
    assert "Title 0001" in client.get("/trakt").text
    normal_status = source.status()
    monkeypatch.setattr(source, "status", lambda: replace(normal_status, status="busy"))

    def locked(*_args, **_kwargs):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(source.reader, "_run_with_connection", locked)
    stale = client.get("/trakt")
    assert stale.status_code == 200
    assert "Title 0001" in stale.text
    assert "possibly stale" in stale.text.lower()
    assert 'hx-trigger="every 2s"' in stale.text

    fresh_trakt = build_trakt_db(tmp_path / "uncached-trakt.db")
    fresh_client = TestClient(create_app(make_settings(str(wishlist), str(fresh_trakt))))
    fresh_source = fresh_client.app.state.sources["trakt"]
    fresh_status = fresh_source.status()
    monkeypatch.setattr(fresh_source, "status", lambda: replace(fresh_status, status="busy"))
    monkeypatch.setattr(fresh_source.reader, "_run_with_connection", locked)
    busy = fresh_client.get("/trakt")
    assert busy.status_code == 503
    assert "Source busy, retrying shortly." in busy.text
    assert 'hx-trigger="every 2s"' in busy.text
    assert busy.headers["retry-after"] == "2"


def test_trakt_rows_join_current_offer_and_show_watchlist_status(tmp_path) -> None:
    wishlist = build_wishlist_db(tmp_path / "wishlists.db")
    trakt = build_trakt_db(tmp_path / "trakt.db")
    with sqlite3.connect(trakt) as connection:
        connection.execute(
            "UPDATE watchlist_items SET first_seen_at='2026-11-20T00:00:00Z' WHERE trakt_id=1002"
        )
    client = TestClient(create_app(make_settings(str(wishlist), str(trakt))))
    current = client.get("/trakt")
    assert current.status_code == 200
    assert "Title 0001" in current.text
    assert "UHD" in current.text and "USD 4.00" in current.text
    assert "superseded" in current.text.lower()
    assert "Title 0002" not in current.text
    all_rows = client.get("/trakt?status=all")
    assert "Title 0002" in all_rows.text
    assert "collected" in all_rows.text
    recent = client.get("/trakt?status=all&age_max=365")
    assert "Title 0002" in recent.text
    assert "Title 0001" not in recent.text
    collected = client.get("/trakt?status=collected")
    assert "Title 0002" in collected.text


def test_trakt_filters_sale_price_age_and_alert_special_case(tmp_path) -> None:
    wishlist = build_wishlist_db(tmp_path / "wishlists.db")
    trakt = build_trakt_db(tmp_path / "trakt.db")
    with sqlite3.connect(trakt) as connection:
        connection.execute("UPDATE notification_log SET original_price=10 WHERE original_price=0")
        connection.execute(
            "INSERT INTO notification_log "
            "(trakt_id,media_type,quality,notified_at,price,original_price) "
            "VALUES (1001,'movie','UHD','2026-10-01T00:00:00Z',5,0)"
        )
    client = TestClient(create_app(make_settings(str(wishlist), str(trakt))))
    sale = client.get("/trakt?discount_min=20")
    assert "Title 0001" in sale.text
    assert "60%" in sale.text
    cheap = client.get("/trakt?price_below=5")
    assert "Title 0001" in cheap.text
    alerts = client.get("/trakt/alerts")
    assert alerts.status_code == 200
    assert "original price unknown" in alerts.text.lower()
    monitor_sale = client.get("/trakt?monitor_sale=yes")
    assert "Title 0001" in monitor_sale.text
    alerts_filtered = client.get("/trakt/alerts?q=Title+0001&discount_min=50&price_below=6")
    assert alerts_filtered.status_code == 200
    assert "Title 0001" in alerts_filtered.text
    assert "Title 0002" not in alerts_filtered.text


def test_trakt_age_max_includes_rows_at_displayed_floor_day_boundary(tmp_path) -> None:
    from datetime import UTC, datetime, timedelta

    wishlist = build_wishlist_db(tmp_path / "wishlists.db")
    trakt = build_trakt_db(tmp_path / "trakt.db")
    listed = (datetime.now(UTC) - timedelta(days=7, hours=23)).isoformat()
    with sqlite3.connect(trakt) as connection:
        connection.execute(
            "INSERT INTO watchlist_items (trakt_id,media_type,title,listed_at,in_watchlist,"
            "in_collection,first_seen_at,last_seen_at) VALUES (3001,'movie','Boundary title',"
            "?,1,0,?,'2026-12-02T00:00:00Z')",
            (listed, listed),
        )
    client = TestClient(create_app(make_settings(str(wishlist), str(trakt))))
    response = client.get("/api/v1/trakt/items?age_max=7")
    assert any(
        row["title"] == "Boundary title" and row["age_days"] == 7
        for row in response.json()["items"]
    )


def test_trakt_monitor_sale_no_includes_null_sale_flags(tmp_path) -> None:
    wishlist = build_wishlist_db(tmp_path / "wishlists.db")
    trakt = build_trakt_db(tmp_path / "trakt.db")
    with sqlite3.connect(trakt) as connection:
        connection.execute(
            "INSERT INTO watchlist_items (trakt_id,media_type,title,listed_at,in_watchlist,"
            "in_collection,first_seen_at,last_seen_at) VALUES "
            "(3002,'movie','Unknown sale flag',NULL,1,0,'2026-12-01T00:00:00Z',"
            "'2026-12-02T00:00:00Z')"
        )
    client = TestClient(create_app(make_settings(str(wishlist), str(trakt))))
    response = client.get("/api/v1/trakt/items?monitor_sale=no")
    assert "Unknown sale flag" in {row["title"] for row in response.json()["items"]}


def test_trakt_stale_flag_compares_timestamp_instants(tmp_path) -> None:
    from datetime import UTC, datetime, timedelta, timezone

    wishlist = build_wishlist_db(tmp_path / "wishlists.db")
    trakt = build_trakt_db(tmp_path / "trakt.db")
    cutoff = datetime.now(UTC) - timedelta(hours=48)
    string_later_but_earlier_instant = (
        (cutoff + timedelta(hours=1)).replace(tzinfo=timezone(timedelta(hours=2))).isoformat()
    )
    with sqlite3.connect(trakt) as connection:
        connection.execute(
            "UPDATE watchlist_items SET last_seen_at=? WHERE trakt_id=1001",
            (string_later_but_earlier_instant,),
        )
    client = TestClient(create_app(make_settings(str(wishlist), str(trakt))))
    row = next(
        row for row in client.get("/api/v1/trakt/items").json()["items"] if row["trakt_id"] == 1001
    )
    assert row["stale"] is True


def test_trakt_alert_filter_results_are_cached_by_normalized_filter_state(tmp_path) -> None:
    wishlist = build_wishlist_db(tmp_path / "wishlists.db")
    trakt = build_trakt_db(tmp_path / "trakt.db")
    with sqlite3.connect(trakt) as connection:
        connection.execute(
            "INSERT INTO notification_log "
            "(trakt_id,media_type,quality,notified_at,price,original_price) "
            "VALUES (1002,'show','HD','2026-10-02T00:00:00Z',3,6)"
        )
    client = TestClient(create_app(make_settings(str(wishlist), str(trakt))))
    movie = client.get("/trakt/alerts?type=movie")
    show = client.get("/trakt/alerts?type=show")
    assert "Title 0001" in movie.text and "Title 0002" not in movie.text
    assert "Title 0002" in show.text and "Title 0001" not in show.text


def test_trakt_ignores_out_of_range_numeric_search_and_invalid_alert_price(tmp_path) -> None:
    wishlist = build_wishlist_db(tmp_path / "wishlists.db")
    trakt = build_trakt_db(tmp_path / "trakt.db")
    client = TestClient(create_app(make_settings(str(wishlist), str(trakt))))
    search = client.get("/trakt?q=99999999999999999999999")
    price = client.get("/trakt/alerts?price_below=abc")
    assert search.status_code == 200
    assert "Title 0001" not in search.text
    assert price.status_code == 200
    assert "Invalid price_below value was ignored" in price.text


def test_trakt_alert_invalid_discount_and_empty_filter_results_show_empty_state(tmp_path) -> None:
    wishlist = build_wishlist_db(tmp_path / "wishlists.db")
    trakt = build_trakt_db(tmp_path / "trakt.db")
    client = TestClient(create_app(make_settings(str(wishlist), str(trakt))))
    response = client.get("/trakt/alerts?discount_min=7&type=show&price_below=0")
    assert response.status_code == 200
    assert "No alerts are stored." in response.text
    assert "Title 0001" not in response.text


def test_trakt_default_discount_sort_requires_valid_filter(tmp_path) -> None:
    wishlist = build_wishlist_db(tmp_path / "wishlists.db")
    trakt = build_trakt_db(tmp_path / "trakt.db")
    client = TestClient(create_app(make_settings(str(wishlist), str(trakt))))
    default = client.get("/trakt")
    valid = client.get("/trakt?discount_min=20")
    invalid = client.get("/trakt?discount_min=abc")
    assert 'aria-sort="descending"' in default.text
    assert 'aria-sort="descending"' in valid.text
    assert 'aria-sort="descending"' in invalid.text


def test_trakt_reports_capability_specific_sale_notices(tmp_path) -> None:
    wishlist = build_wishlist_db(tmp_path / "wishlists.db")
    trakt = build_trakt_db(tmp_path / "trakt.db", variant="legacy")
    client = TestClient(create_app(make_settings(str(wishlist), str(trakt))))
    response = client.get("/trakt")
    assert response.status_code == 200
    assert "approximated" in response.text
    assert "Sale-state columns are unavailable" in response.text


def test_trakt_paginates_beyond_500_with_full_total(tmp_path) -> None:
    wishlist = build_wishlist_db(tmp_path / "wishlists.db")
    trakt = build_trakt_db(tmp_path / "trakt.db")
    with sqlite3.connect(trakt) as connection:
        connection.executemany(
            "INSERT INTO watchlist_items "
            "(trakt_id,media_type,title,in_watchlist,in_collection,first_seen_at,last_seen_at) "
            "VALUES (?, 'movie', ?, 1, 0, '2026-01-01T00:00:00Z', '2026-12-01T00:00:00Z')",
            [(2000 + index, f"Extra {index:04d}") for index in range(510)],
        )
    client = TestClient(create_app(make_settings(str(wishlist), str(trakt))))
    first = client.get("/trakt?status=all&sort=title&dir=asc&page=1")
    second = client.get("/trakt?status=all&sort=title&dir=asc&page=10")
    assert "512 titles" in first.text
    assert "Extra 0000" in first.text
    assert "Extra 0499" not in first.text
    assert "Extra 0499" in second.text


def test_trakt_discount_zero_requires_a_positive_discount_and_links_to_justwatch(tmp_path) -> None:
    wishlist = build_wishlist_db(tmp_path / "wishlists.db")
    trakt = build_trakt_db(tmp_path / "trakt.db")
    with sqlite3.connect(trakt) as connection:
        connection.execute("UPDATE notification_log SET original_price=10 WHERE trakt_id=1001")
        connection.execute(
            "INSERT INTO price_history "
            "(trakt_id,media_type,quality,price,currency,observed_at) "
            "VALUES (1002,'show','HD',10,'USD','2026-12-02T00:00:00Z')"
        )
        connection.execute(
            "INSERT INTO notification_log "
            "(trakt_id,media_type,quality,notified_at,price,original_price) "
            "VALUES (1002,'show','HD','2026-12-02T00:00:00Z',10,10)"
        )
    client = TestClient(create_app(make_settings(str(wishlist), str(trakt))))
    response = client.get("/trakt?status=all&discount_min=0")
    assert "Title 0001" in response.text
    assert "Title 0002" not in response.text
    assert 'href="https://example.test/title/0001"' in client.get("/trakt").text


def test_trakt_missing_slug_does_not_create_none_url(tmp_path) -> None:
    wishlist = build_wishlist_db(tmp_path / "wishlists.db")
    trakt = build_trakt_db(tmp_path / "trakt.db")
    with sqlite3.connect(trakt) as connection:
        connection.execute("UPDATE watchlist_items SET trakt_slug=NULL WHERE trakt_id=1001")
    client = TestClient(create_app(make_settings(str(wishlist), str(trakt))))
    response = client.get("/trakt")
    assert response.status_code == 200
    assert "trakt.tv/movies/None" not in response.text


def test_trakt_external_links_allowlist_media_type_and_encode_slashes(tmp_path) -> None:
    wishlist = build_wishlist_db(tmp_path / "wishlists.db")
    trakt = build_trakt_db(tmp_path / "trakt.db")
    with sqlite3.connect(trakt) as connection:
        connection.execute(
            "UPDATE watchlist_items SET trakt_slug=? WHERE trakt_id=1001",
            ("safe/../../outside",),
        )
        connection.execute(
            "UPDATE watchlist_items SET trakt_slug=? WHERE trakt_id=1002", ("safe/slug",)
        )
    client = TestClient(create_app(make_settings(str(wishlist), str(trakt))))
    page = client.get("/trakt?status=all").text
    assert "trakt.tv/../movie/" not in page
    assert "https://trakt.tv/shows/safe%2Fslug" in page
    with sqlite3.connect(trakt) as connection:
        connection.execute(
            "UPDATE watchlist_items SET media_type='../../outside' WHERE trakt_id=1001"
        )
    unsafe_type_page = (
        TestClient(create_app(make_settings(str(wishlist), str(trakt))))
        .get("/trakt?status=all")
        .text
    )
    assert "Title 0001" in unsafe_type_page
    assert "trakt.tv/../../outside/" not in unsafe_type_page


def test_trakt_combined_filters_and_numeric_search_keep_matching_offer(tmp_path) -> None:
    import sqlite3

    wishlist = build_wishlist_db(tmp_path / "wishlists.db")
    trakt = build_trakt_db(tmp_path / "trakt.db")
    with sqlite3.connect(trakt) as connection:
        connection.execute("UPDATE notification_log SET original_price=12")
    client = TestClient(create_app(make_settings(str(wishlist), str(trakt))))
    response = client.get(
        "/trakt?q=1001&type=movie&quality=UHD&year_min=2020&year_max=2030&"
        "age_min=365&age_max=730&buyable=yes&status=current&monitor_sale=yes&"
        "discount_min=0&price_below=20&price_min=1&alerted_within=365&"
        "show_superseded=1&sort=price&dir=asc&page=1"
    )
    assert response.status_code == 200
    assert "Title 0001" in response.text
    assert "USD 4.00" in response.text


def test_trakt_removed_unbuyable_null_sale_and_invalid_price_bounds(tmp_path) -> None:
    wishlist = build_wishlist_db(tmp_path / "wishlists.db")
    trakt = build_trakt_db(tmp_path / "trakt.db")
    client = TestClient(create_app(make_settings(str(wishlist), str(trakt))))
    response = client.get(
        "/trakt?status=removed&buyable=no&monitor_sale=no&q=Title&sort=unknown&"
        "dir=asc&page=bad&price_below=abc&price_min=bad"
    )
    assert response.status_code == 200
    assert "Title 0002" in response.text
    assert "Title 0001" not in response.text


def test_trakt_keeps_missing_prices_last_in_both_directions(tmp_path) -> None:
    wishlist = build_wishlist_db(tmp_path / "wishlists.db")
    trakt = build_trakt_db(tmp_path / "trakt.db")
    with sqlite3.connect(trakt) as connection:
        connection.execute("UPDATE watchlist_items SET year=NULL WHERE trakt_id=1002")
    client = TestClient(create_app(make_settings(str(wishlist), str(trakt))))
    for direction in ("asc", "desc"):
        response = client.get(f"/trakt?status=all&sort=year&dir={direction}")
        assert response.status_code == 200
        assert response.text.index("Title 0002") > response.text.index("Title 0001")


def test_trakt_invalid_filters_have_request_scoped_single_notices(tmp_path) -> None:
    database = build_trakt_db(tmp_path / "trakt.db")
    client = TestClient(create_app(make_settings("", str(database))))
    bad = client.get("/trakt/alerts?price_below=nan&date_after=2026-02-30")
    assert bad.status_code == 200
    assert bad.text.count("Invalid price_below") == 1
    assert bad.text.count("Invalid date_after") == 1
    assert "Invalid price_below" not in client.get("/trakt/alerts").text


def test_trakt_age_and_nondefault_pagination_match_applied_state(tmp_path) -> None:
    wishlist = build_wishlist_db(tmp_path / "wishlists.db")
    trakt = build_trakt_db(tmp_path / "trakt.db")
    with sqlite3.connect(trakt) as db:
        db.executemany(
            "INSERT INTO watchlist_items (trakt_id,media_type,title,listed_at,in_watchlist,"
            "in_collection,first_seen_at,last_seen_at) VALUES (?,'movie',?,?,1,0,?,?)",
            [
                (
                    3000 + index,
                    f"Synthetic {index:02d}",
                    f"2024-01-{index % 28 + 1:02d}T00:00:00Z",
                    f"2024-01-{index % 28 + 1:02d}T00:00:00Z",
                    "2026-12-01T00:00:00Z",
                )
                for index in range(27)
            ],
        )
    client = TestClient(create_app(make_settings(str(wishlist), str(trakt))))
    default_rows = client.get("/api/v1/trakt/items?sort=age").json()["items"]
    assert default_rows[0]["title"] == "Synthetic 00"
    first = client.get("/api/v1/trakt/items?sort=title&dir=asc&per_page=25&page=1").json()
    second = client.get("/api/v1/trakt/items?sort=title&dir=asc&per_page=25&page=2").json()
    assert first["per_page"] == second["per_page"] == 25
    ids_first = {row["trakt_id"] for row in first["items"]}
    ids_second = {row["trakt_id"] for row in second["items"]}
    assert len(ids_first) == 25 and len(ids_second) == 3
    assert ids_first.isdisjoint(ids_second)


def test_trakt_views_have_switch_visible_filters_hidden_columns_and_sort_links(tmp_path) -> None:
    wishlist = build_wishlist_db(tmp_path / "wishlists.db")
    trakt = build_trakt_db(tmp_path / "trakt.db")
    client = TestClient(create_app(make_settings(str(wishlist), str(trakt))))

    watchlist = client.get("/trakt?sort=title&dir=asc")
    assert watchlist.status_code == 200
    for url in ('href="/trakt"', 'href="/trakt/alerts"'):
        assert url in watchlist.text
    for column in (
        "col-reference",
        "col-monitor-sale",
        "col-last-alert",
        "col-observed",
        "col-status",
    ):
        assert f'class="{column}"' in watchlist.text
    for name in ("q", "type", "quality", "discount_min", "price_below", "status", "buyable"):
        assert f'name="{name}"' in watchlist.text
    visible_end = watchlist.text.index('class="toolbar-more"')
    for name in ("q", "type", "quality", "discount_min", "price_below", "status", "buyable"):
        assert watchlist.text.index(f'name="{name}"') < visible_end
    assert watchlist.text.index('name="price_min"') > visible_end
    assert has_sort_header(watchlist.text, "Title", "ascending")
    assert has_sort_header(watchlist.text, "Price", "none")
    assert all(
        attrs.get("aria-sort") in {"ascending", "descending", "none"} and href
        for attrs, _, href in table_headers(watchlist.text)
        if attrs.get("scope") == "col" and "aria-sort" in attrs
    )

    alerts = client.get("/trakt/alerts?sort=title&dir=desc")
    assert alerts.status_code == 200
    assert 'href="/trakt"' in alerts.text and 'href="/trakt/alerts"' in alerts.text
    for column in ("col-original-price",):
        assert f'class="{column}"' in alerts.text
    for name in ("q", "type", "quality", "discount_min", "price_below"):
        assert f'name="{name}"' in alerts.text
    assert has_sort_header(alerts.text, "Title", "descending")
    assert has_sort_header(alerts.text, "Time", "none")
    assert all(
        attrs.get("aria-sort") in {"ascending", "descending", "none"} and href
        for attrs, _, href in table_headers(alerts.text)
        if attrs.get("scope") == "col" and "aria-sort" in attrs
    )


def test_trakt_saved_view_preset_still_applies_to_watchlist(tmp_path) -> None:
    wishlist = build_wishlist_db(tmp_path / "wishlists.db")
    trakt = build_trakt_db(tmp_path / "trakt.db")
    preset_path = tmp_path / "saved-views.yaml"
    preset_path.write_text(
        "- tab: trakt\n  name: By title\n  query: {sort: title, dir: asc}\n",
        encoding="utf-8",
    )
    settings = Settings(
        _env_file=None,
        auth_mode="none",
        allow_unauthenticated=True,
        host="127.0.0.1",
        wishlist_db_path=str(wishlist),
        trakt_db_path=str(trakt),
        saved_views_path=preset_path,
    )
    client = TestClient(create_app(settings))
    response = client.get("/trakt")
    assert 'href="/trakt?sort=title&amp;dir=asc"' in response.text
    preset = client.get("/trakt?sort=title&dir=asc")
    assert "Title 0001" in preset.text and has_sort_header(preset.text, "Title", "ascending")
