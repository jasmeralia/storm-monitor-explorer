"""H1 Trakt behavior pinned to DESIGN.md §5.2.3."""

import json
import sqlite3

from fastapi.testclient import TestClient
from tests.fixtures.builders import build_trakt_db
from tests.unit.html_helpers import has_sort_header, table_headers
from tests.unit.test_trakt_views import make_settings

from storm_monitor_explorer.app import create_app


def _assert_sort_header(html: str, label: str, aria_sort: str) -> None:
    assert has_sort_header(html, label, aria_sort)


def test_watchlist_filter_controls_preserve_url_values_and_notice_invalid_values(tmp_path) -> None:
    database = build_trakt_db(tmp_path / "trakt.db")
    client = TestClient(create_app(make_settings("", str(database))))
    response = client.get(
        "/trakt?q=Title+0001&type=movie&quality=UHD&price_min=2&monitor_sale=yes&"
        "buyable=yes&age_min=30&year_min=2020&alerted_within=90&discount_min=20"
    )
    assert response.status_code == 200
    for control in (
        'name="type"',
        'name="quality"',
        'name="price_min"',
        'name="monitor_sale"',
        'name="buyable"',
        'name="age_min"',
        'name="year_min"',
        'name="alerted_within"',
    ):
        assert control in response.text
    assert 'name="year_min"' in response.text and 'value="2020"' in response.text
    assert 'name="q" value="Title 0001"' in response.text
    assert '<option value="movie" selected>' in response.text
    assert 'type="checkbox" name="quality" value="UHD" checked' in response.text
    assert '<option value="20" selected>' in response.text
    assert '<option value="yes" selected>' in response.text
    assert '<option value="30" selected>' in response.text
    assert 'name="alerted_within" min="0" max="3650" value="90"' in response.text
    invalid = client.get("/trakt?year_min=20&age_min=31&type=invalid")
    assert invalid.text.count("Invalid year_min value was ignored") == 1
    assert invalid.text.count("Invalid age_min value was ignored") == 1
    assert invalid.text.count("Invalid type value was ignored") == 1


def test_watchlist_numeric_search_ids_are_exact_and_price_sort_keeps_null_last(tmp_path) -> None:
    database = build_trakt_db(tmp_path / "trakt.db")
    with sqlite3.connect(database) as connection:
        connection.execute("UPDATE watchlist_items SET in_watchlist=1 WHERE trakt_id=1002")
        connection.execute("DELETE FROM price_history WHERE trakt_id=1001")
        connection.execute(
            "INSERT INTO price_history (trakt_id,media_type,quality,price,currency,observed_at) "
            "VALUES (1002,'show','HD',3,'USD','2026-12-01T00:00:00Z')"
        )
    client = TestClient(create_app(make_settings("", str(database))))
    response = client.get("/trakt?q=100")
    assert "Title 0001" not in response.text
    assert "Title 0002" not in response.text
    for direction in ("asc", "desc"):
        response = client.get(f"/trakt?status=all&sort=price&dir={direction}")
        assert response.text.index("Title 0002") < response.text.index("Title 0001")


def test_quality_sort_uses_uhd_hd_sd_ordinal_in_both_directions(tmp_path) -> None:
    database = build_trakt_db(tmp_path / "trakt.db")
    with sqlite3.connect(database) as connection:
        connection.executemany(
            "INSERT INTO watchlist_items "
            "(trakt_id,media_type,title,in_watchlist,in_collection,first_seen_at,last_seen_at) "
            "VALUES (?,'movie',?,1,0,'2026-01-01T00:00:00Z','2026-12-01T00:00:00Z')",
            [(2001, "Synthetic HD"), (2002, "Synthetic SD")],
        )
        connection.executemany(
            "INSERT INTO price_history (trakt_id,media_type,quality,price,currency,observed_at) "
            "VALUES (?,'movie',?,5,'USD','2026-12-01T00:00:00Z')",
            [(2001, "HD"), (2002, "SD")],
        )
    client = TestClient(create_app(make_settings("", str(database))))
    ascending = client.get("/api/v1/trakt/items?sort=quality&dir=asc&status=all").json()["items"]
    descending = client.get("/api/v1/trakt/items?sort=quality&dir=desc&status=all").json()["items"]
    ascending_titles = [row["title"] for row in ascending if row["title"].startswith("Synthetic")]
    descending_titles = [row["title"] for row in descending if row["title"].startswith("Synthetic")]
    assert ascending_titles == ["Synthetic SD", "Synthetic HD"]
    assert descending_titles == ["Synthetic HD", "Synthetic SD"]


def test_watchlist_columns_include_poster_last_alert_and_sort_links(tmp_path) -> None:
    database = build_trakt_db(tmp_path / "trakt.db")
    client = TestClient(create_app(make_settings("", str(database))))
    response = client.get("/trakt")
    assert "Last alert" in response.text
    assert "Last observed" in response.text
    assert "Poster" in response.text
    assert "sort=last_alert" in response.text
    assert "sort=monitor_sale" in response.text


def test_alerts_predrop_sort_and_pagination_are_canonical(tmp_path) -> None:
    database = build_trakt_db(tmp_path / "trakt.db")
    with sqlite3.connect(database) as connection:
        connection.executemany(
            "INSERT INTO notification_log "
            "(trakt_id,media_type,quality,notified_at,price,original_price) "
            "VALUES (1001,'movie','UHD',?,5,10)",
            [(f"2026-11-{day:02d}T00:00:00Z",) for day in range(1, 28)],
        )
    client = TestClient(create_app(make_settings("", str(database))))
    first = client.get("/trakt/alerts?per_page=25")
    second = client.get("/trakt/alerts?per_page=25&page=2")
    assert "sort=original_price" in first.text
    assert 'href="/trakt/alerts?per_page=25&amp;page=2' in first.text
    assert 'href="/trakt/alerts?per_page=25&amp;page=1' in second.text
    assert "Page 1 of 2" in first.text
    assert "Page 2 of 2" in second.text
    assert "2026-11-27" in first.text and "2026-11-27" not in second.text
    assert "2026-11-02" not in first.text and "2026-11-02" in second.text


def test_alert_filter_validation_and_own_drop_match_json_and_csv(tmp_path) -> None:
    database = build_trakt_db(tmp_path / "trakt.db")
    with sqlite3.connect(database) as connection:
        connection.execute("UPDATE notification_log SET original_price=10")
    client = TestClient(create_app(make_settings("", str(database))))
    query = "?type=movie&quality=UHD&discount_min=50&price_below=6&q=Title"
    html = client.get("/trakt/alerts" + query)
    json_response = client.get("/api/v1/trakt/alerts" + query)
    csv_response = client.get("/trakt/alerts.csv" + query)
    json_export = client.get("/trakt/alerts.json" + query)
    assert "Title 0001" in html.text
    assert "Title 0002" not in html.text
    assert '<option value="movie" selected>' in html.text
    assert 'type="checkbox" name="quality" value="UHD" checked' in html.text
    assert '<option value="50" selected>' in html.text
    assert json_response.json()["total"] == 1
    assert "Title 0001" in csv_response.text
    assert json_export.json()["total"] == 1
    assert "Title 0001" in json_export.text
    invalid = client.get("/api/v1/trakt/alerts?discount_min=7")
    assert (
        json.loads(invalid.headers["x-notices"]).count("Invalid discount_min value was ignored.")
        == 1
    )


def test_watchlist_sort_headers_have_design_directions_and_aria_state(tmp_path) -> None:
    database = build_trakt_db(tmp_path / "trakt.db")
    client = TestClient(create_app(make_settings("", str(database))))
    default = client.get("/trakt")
    _assert_sort_header(default.text, "On watchlist for", "descending")
    for key, label in (
        ("title", "Title"),
        ("year", "Year"),
        ("type", "Type"),
        ("quality", "Quality"),
        ("price", "Price"),
        ("reference", "Pre-drop price"),
        ("discount", "Discount %"),
        ("monitor_sale", "Monitor sale"),
        ("age", "On watchlist for"),
        ("last_seen", "Last observed"),
        ("last_alert", "Last alert"),
    ):
        for selected_direction in ("asc", "desc"):
            response = client.get(f"/trakt?sort={key}&dir={selected_direction}")
            if key != "age":
                assert f"sort={key}" in response.text
            aria_sort = "ascending" if selected_direction == "asc" else "descending"
            _assert_sort_header(response.text, label, aria_sort)
    assert any(
        attrs.get("scope") == "col"
        and attrs.get("aria-sort") is None
        and text == "Poster"
        and href is None
        for attrs, text, href in table_headers(default.text)
    )
    sorted_desc = client.get("/trakt?sort=title&dir=desc")
    assert any(
        attrs.get("scope") == "col" and attrs.get("aria-sort") == "descending" and href is not None
        for attrs, _, href in table_headers(sorted_desc.text)
    )
    discounted = client.get("/trakt?discount_min=20")
    _assert_sort_header(discounted.text, "Discount %", "descending")
    assert "sort=monitor_sale" in default.text and "dir=desc" in default.text
    assert "sort=last_alert" in default.text and "dir=desc" in default.text


def test_watchlist_filter_url_and_form_state_for_each_filter(tmp_path) -> None:
    database = build_trakt_db(tmp_path / "trakt.db")
    with sqlite3.connect(database) as connection:
        connection.execute("UPDATE notification_log SET original_price=10")
    client = TestClient(create_app(make_settings("", str(database))))
    cases = (
        ("q=1001", 'name="q" value="1001"', 'name="q" value="1001"', "Title 0001"),
        ("type=movie", 'name="type"', 'option value="movie" selected', "Title 0001"),
        (
            "quality=UHD",
            'name="quality"',
            'type="checkbox" name="quality" value="UHD" checked',
            "Title 0001",
        ),
        ("discount_min=50", 'name="discount_min"', 'option value="50" selected', "Title 0001"),
        (
            "price_below=5",
            'name="price_below"',
            'name="price_below" inputmode="decimal" value="5"',
            "Title 0001",
        ),
        (
            "price_min=4",
            'name="price_min"',
            'name="price_min" inputmode="decimal" value="4"',
            "Title 0001",
        ),
        ("monitor_sale=yes", 'name="monitor_sale"', 'option value="yes" selected', "Title 0001"),
        ("buyable=yes", 'name="buyable"', 'option value="yes" selected', "Title 0001"),
        ("age_min=365", 'name="age_min"', 'option value="365" selected', "Title 0001"),
        ("age_max=730", 'name="age_max"', 'option value="730" selected', "Title 0001"),
        ("year_min=2024", 'name="year_min"', 'name="year_min"', "Title 0001"),
        ("year_max=2024", 'name="year_max"', 'name="year_max"', "Title 0001"),
        (
            "alerted_within=365",
            'name="alerted_within"',
            'name="alerted_within" min="0" max="3650" value="365"',
            "Title 0001",
        ),
        ("status=removed", 'name="status"', 'option value="removed" selected', "Title 0002"),
        (
            "show_superseded=1",
            'name="show_superseded"',
            'name="show_superseded" value="1" checked',
            "Title 0001",
        ),
    )
    for query, control, selected_state, expected in cases:
        response = client.get("/trakt?" + query)
        assert response.status_code == 200, query
        assert control in response.text, query
        assert selected_state in response.text, query
        assert expected in response.text, query


def test_watchlist_invalid_typed_filters_have_html_and_json_notices(tmp_path) -> None:
    database = build_trakt_db(tmp_path / "trakt.db")
    client = TestClient(create_app(make_settings("", str(database))))
    query = (
        "?year_min=20&year_max=99999&age_min=31&alerted_within=-1&price_min=bad&"
        "price_below=0&discount_min=7&type=invalid&quality=BAD&buyable=bad&"
        "monitor_sale=bad&status=bad&show_superseded=bad"
    )
    html = client.get("/trakt" + query)
    api = client.get("/api/v1/trakt/items" + query)
    for name in (
        "year_min",
        "year_max",
        "age_min",
        "alerted_within",
        "price_min",
        "price_below",
        "discount_min",
        "type",
        "quality",
        "buyable",
        "monitor_sale",
        "status",
        "show_superseded",
    ):
        notice = f"Invalid {name} value was ignored."
        assert html.text.count(notice) == 1
        assert "\n".join(json.loads(api.headers["x-notices"])).count(notice) == 1


def test_trakt_html_json_csv_filters_and_rows_are_equivalent(tmp_path) -> None:
    database = build_trakt_db(tmp_path / "trakt.db")
    with sqlite3.connect(database) as connection:
        connection.execute("UPDATE notification_log SET original_price=10")
    client = TestClient(create_app(make_settings("", str(database))))
    query = "?q=Title&type=movie&quality=UHD&discount_min=50&price_below=6"
    html = client.get("/trakt" + query)
    api = client.get("/api/v1/trakt/items" + query)
    csv_response = client.get("/trakt/items.csv" + query)
    json_export = client.get("/trakt/items.json" + query)
    assert (
        html.status_code
        == api.status_code
        == csv_response.status_code
        == json_export.status_code
        == 200
    )
    assert api.json()["total"] == 1
    assert len(api.json()["items"]) == 1
    assert json_export.json()["total"] == 1
    assert len(json_export.json()["items"]) == 1
    assert "Title 0001" in html.text and "Title 0001" in csv_response.text
    assert "Title 0002" not in html.text and "Title 0002" not in csv_response.text


def test_alert_sort_columns_have_correct_aria_and_defaults(tmp_path) -> None:
    database = build_trakt_db(tmp_path / "trakt.db")
    client = TestClient(create_app(make_settings("", str(database))))
    default = client.get("/trakt/alerts")
    _assert_sort_header(default.text, "Time", "descending")
    assert "sort=title&amp;dir=asc" in default.text
    assert "sort=original_price&amp;dir=desc" in default.text
    for key, label in (
        ("notified_at", "Time"),
        ("title", "Title"),
        ("type", "Type"),
        ("quality", "Quality"),
        ("price", "Price"),
        ("original_price", "Pre-drop"),
        ("discount", "Drop %"),
    ):
        for selected_direction in ("asc", "desc"):
            response = client.get(f"/trakt/alerts?sort={key}&dir={selected_direction}")
            aria_sort = "ascending" if selected_direction == "asc" else "descending"
            _assert_sort_header(response.text, label, aria_sort)


def test_alert_invalid_filter_values_are_noticed_in_html_and_api(tmp_path) -> None:
    database = build_trakt_db(tmp_path / "trakt.db")
    client = TestClient(create_app(make_settings("", str(database))))
    query = (
        "/trakt/alerts?type=other&quality=bad&discount_min=7&"
        "date_after=2026-02-30&price_below=1000000001"
    )
    html = client.get(query)
    api = client.get("/api/v1/trakt/alerts" + query.removeprefix("/trakt/alerts"))
    for notice in (
        "Invalid type value was ignored.",
        "Invalid quality value was ignored.",
        "Invalid discount_min value was ignored.",
        "Invalid date_after date was ignored.",
        "Invalid price_below value was ignored.",
    ):
        assert html.text.count(notice) == 1
        assert json.loads(api.headers["x-notices"]).count(notice) == 1
