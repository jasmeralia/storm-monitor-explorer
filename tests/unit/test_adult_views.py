"""Adult-source UI tests using synthetic WAL fixture databases."""

import json
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from tests.fixtures.builders import build_adult_db, build_wishlist_db
from tests.unit.html_helpers import has_sort_header, table_headers

from storm_monitor_explorer.app import create_app
from storm_monitor_explorer.config import Settings
from storm_monitor_explorer.sources.adult import parse_duration, parse_price


def make_settings(wishlist: str, adult: str, **values: object) -> Settings:
    return Settings(
        _env_file=None,
        auth_mode="none",
        allow_unauthenticated=True,
        host="127.0.0.1",
        wishlist_db_path=wishlist,
        adult_db_path=adult,
        **values,
    )


def test_duration_and_price_parsing_are_safe() -> None:
    assert parse_duration("20:15") == 1215
    assert parse_duration("1:05:30") == 3930
    assert parse_duration("bad") is None
    assert parse_price("12.50") == 1250
    assert parse_price("not-money") is None


def test_adult_core_facets_neutral_label_and_no_thumbnail_default(tmp_path) -> None:
    wishlist = build_wishlist_db(tmp_path / "wishlist.db")
    adult = build_adult_db(tmp_path / "adult" / "state.db")
    client = TestClient(create_app(make_settings(str(wishlist), str(adult))))
    response = client.get("/videos")
    assert response.status_code == 200, response.text
    assert "Videos" in response.text
    assert "Video 0001" in response.text
    assert "Possible duplicate" not in response.text
    assert "(none)" in response.text
    assert 'class="badge badge-stale">Stale</span>' not in response.text
    assert "<img" not in response.text
    assert "javascript:alert(1)" not in response.text
    filtered = client.get("/videos?tag=tag-a")
    assert "tag-a" in filtered.text
    assert "not-json" not in filtered.text
    subscription = client.get("/videos?pricing=subscription")
    assert "Video 0001" in subscription.text
    assert "Video 0002" not in subscription.text


def test_adult_duration_hms_filters_and_sort_use_seconds(tmp_path) -> None:
    wishlist = build_wishlist_db(tmp_path / "wishlist.db")
    adult = build_adult_db(tmp_path / "adult" / "state.db")
    client = TestClient(create_app(make_settings(str(wishlist), str(adult))))
    filtered = client.get("/videos?dur_min=60")
    assert "Video 0001" in filtered.text
    assert "Video 0002" not in filtered.text
    sorted_rows = client.get("/videos?sort=duration&dir=desc")
    assert sorted_rows.text.index("Video 0001") < sorted_rows.text.index("Video 0002")


def test_adult_sql_duration_parser_matches_python_parser() -> None:
    import sqlite3

    from storm_monitor_explorer.web.routes_adult import _DURATION_SQL

    inputs = (
        "5:00",
        "20:15",
        "1:05:30",
        "10:00:00",
        "bad",
        "1:70:00",
        "1:05:xx",
        "1x:05:30",
        "3:05x:30",
    )
    with sqlite3.connect(":memory:") as database:
        parsed = [
            database.execute(
                f"SELECT {_DURATION_SQL} FROM (SELECT ? AS duration)", (value,)
            ).fetchone()[0]
            for value in inputs
        ]
    assert parsed == [parse_duration(value) for value in inputs]


def test_adult_detail_has_htmx_target_and_plain_link_fallback(tmp_path) -> None:
    wishlist = build_wishlist_db(tmp_path / "wishlist.db")
    adult = build_adult_db(tmp_path / "adult" / "state.db")
    client = TestClient(create_app(make_settings(str(wishlist), str(adult))))
    page = client.get("/videos")
    assert 'hx-target="#adult-detail-1"' in page.text
    assert 'hx-swap="outerHTML"' in page.text
    assert 'class="video-detail-link" href="/videos/detail?site=' in page.text
    assert ">Open details</a>" in page.text
    page_response = client.get(
        "/videos/detail?site=Example+Subscription&item_id=https%3A%2F%2Fexample.test%2Fvideos%2Fsubscription-0001"
    )
    assert page_response.status_code == 200
    assert '<main id="main-content">' in page_response.text
    assert "Synthetic description" in page_response.text
    assert "Subscription videos don't have a per-video price history." in page_response.text
    assert "<svg" not in page_response.text
    fragment = client.get(
        "/videos/detail?site=Example+Subscription&item_id=https%3A%2F%2Fexample.test%2Fvideos%2Fsubscription-0001",
        headers={"HX-Request": "true", "HX-Target": "adult-detail-1"},
    )
    assert fragment.status_code == 200
    assert '<main id="main-content">' not in fragment.text
    assert fragment.text.lstrip().startswith('<tr class="adult-detail-row"')
    assert 'id="adult-detail-1"' in fragment.text
    assert fragment.text.rstrip().endswith("</tr>")
    assert "Synthetic description" in fragment.text


def test_adult_incompatible_page_uses_adult_heading(tmp_path) -> None:
    from storm_monitor_explorer.config import Settings

    wishlist = build_wishlist_db(tmp_path / "wishlist.db")
    adult = build_adult_db(tmp_path / "adult" / "state.db")
    mountinfo = tmp_path / "mountinfo"
    mountinfo.write_text(
        f"24 21 8:1 /adult {tmp_path.resolve()} rw,relatime - ext4 /dev/sda1 rw\n",
        encoding="utf-8",
    )
    settings = Settings(
        _env_file=None,
        auth_mode="none",
        allow_unauthenticated=True,
        host="127.0.0.1",
        wishlist_db_path=wishlist,
        adult_db_path=adult,
        mountinfo_path=mountinfo,
    )
    page = TestClient(create_app(settings)).get("/videos")
    assert page.status_code == 503
    import re

    heading = re.search(r"<h1>([^<]+)</h1>", page.text)
    assert heading is not None
    assert heading.group(1) == "Videos"


def test_adult_toolbar_keeps_common_filters_visible_and_rest_in_more(tmp_path) -> None:
    wishlist = build_wishlist_db(tmp_path / "wishlist.db")
    adult = build_adult_db(tmp_path / "adult" / "state.db")
    client = TestClient(create_app(make_settings(str(wishlist), str(adult))))
    response = client.get(
        "/videos?site=Example+Purchase&tag=tag-a&dur_min=15&age_min=7&discount_min=0"
    )
    assert response.status_code == 200
    html = response.text
    visible_start = html.index('class="toolbar-visible"')
    more_start = html.index('class="toolbar-more"')
    assert visible_start < more_start
    for name in ("q", "q_in", "site", "creator", "performer", "tag", "pricing"):
        assert html.index(f'name="{name}"') < more_start
    for name in ("site", "creator", "performer", "tag"):
        assert f'type="checkbox" name="{name}"' in html
    for name in (
        "tag_mode",
        "type",
        "dur_min",
        "dur_max",
        "price_below",
        "price_min",
        "seen_after",
        "seen_before",
        "discount_min",
        "sale_basis",
        "age_min",
        "age_max",
        "notified",
        "per_page",
    ):
        assert html.index(f'name="{name}"') > more_start
    assert "More (3 active)" in html


def test_adult_table_uses_responsive_column_classes_and_sort_helpers(tmp_path) -> None:
    wishlist = build_wishlist_db(tmp_path / "wishlist.db")
    adult = build_adult_db(tmp_path / "adult" / "state.db")
    client = TestClient(create_app(make_settings(str(wishlist), str(adult))))
    html = client.get("/videos?sort=title").text
    headers = table_headers(html)
    assert has_sort_header(html, "Title", "ascending")
    assert {"Type", "Reference", "Notified", "Tags", "Site", "First seen"} <= {
        text for _attrs, text, _href in headers
    }
    for column in ("type", "reference", "notified", "tags"):
        assert f"col-{column}" in html
    for column in ("site", "first-seen"):
        assert f"col-{column}" in html
    css = (Path(__file__).parents[2] / "src/storm_monitor_explorer/static/css/app.css").read_text()
    assert "@media (max-width: 1100px)" in css
    assert ".adult-table .col-type" in css
    assert ".adult-table .col-reference" in css
    assert ".adult-table .col-notified" in css
    assert ".adult-table .col-tags" in css
    assert "@media (max-width: 820px)" in css
    assert ".adult-table .col-site" in css
    assert ".adult-table .col-first-seen" in css


def test_adult_export_links_keep_current_query_and_presets_still_apply(tmp_path) -> None:
    wishlist = build_wishlist_db(tmp_path / "wishlist.db")
    adult = build_adult_db(tmp_path / "adult" / "state.db")
    preset_path = tmp_path / "views.yaml"
    preset_path.write_text(
        "- tab: adult\n  name: Subscription videos\n  query:\n    pricing: subscription\n"
        "    sort: title\n"
    )
    client = TestClient(
        create_app(make_settings(str(wishlist), str(adult), saved_views_path=str(preset_path)))
    )
    response = client.get("/videos?q=Video+0002&site=Example+Purchase&tag=tag-a&sort=title")
    assert response.status_code == 200
    assert 'href="/videos/items.csv?' in response.text
    assert 'href="/videos/items.json?' in response.text
    assert "q=Video+0002" in response.text
    assert "site=Example+Purchase" in response.text
    assert "tag=tag-a" in response.text
    assert 'href="/videos?pricing=subscription&amp;sort=title"' in response.text
    preset_response = client.get("/videos?pricing=subscription&sort=title")
    assert "Video 0001" in preset_response.text
    assert "Video 0002" not in preset_response.text


def test_adult_type_none_combines_with_typed_filter(tmp_path) -> None:
    wishlist = build_wishlist_db(tmp_path / "wishlist.db")
    adult = build_adult_db(tmp_path / "adult" / "state.db")
    client = TestClient(create_app(make_settings(str(wishlist), str(adult))))
    response = client.get("/videos?type=%28none%29&type=Clip")
    assert response.status_code == 200
    assert "Video 0002" in response.text
    assert "duplicate slug" in response.text


def test_adult_price_text_guard_matches_python_parser(tmp_path) -> None:
    import sqlite3

    wishlist = build_wishlist_db(tmp_path / "wishlist.db")
    adult = build_adult_db(tmp_path / "adult" / "state.db", variant="today")
    with sqlite3.connect(adult) as database:
        for index, price in enumerate(("abc", "$9.99", "", "9.99", None)):
            database.execute(
                "INSERT INTO seen_items (site_name,item_id,title,url,first_seen_at,"
                "notified_at,price,video_type) VALUES (?,?,?,?,?,?,?,?)",
                (
                    "Synthetic Purchase",
                    f"https://example.test/price/{index}",
                    f"Price Case {index}",
                    f"https://example.test/price/{index}",
                    "2026-12-01 00:00:00",
                    None,
                    price,
                    "Clip",
                ),
            )
    client = TestClient(create_app(make_settings(str(wishlist), str(adult))))
    prices_page = client.get("/videos")
    for index in range(5):
        assert f"Price Case {index}" in prices_page.text
    assert "9.99" in prices_page.text
    assert ">0.00<" not in prices_page.text
    assert parse_price("9.99") == 999
    assert all(parse_price(value) is None for value in ("abc", "$9.99", "", None))
    from storm_monitor_explorer.web.routes_adult import _NUMERIC_PRICE_SQL, _make_row

    assert (
        _make_row({"price": "9.99", "first_seen_at": "2026-12-01"}, False)["pricing_model"]
        == "per_video"
    )
    for value in ("abc", "$9.99", "", None):
        assert (
            _make_row({"price": value, "first_seen_at": "2026-12-01"}, False)["pricing_model"]
            == "subscription"
        )
    with sqlite3.connect(adult) as database:
        sql_models = database.execute(
            f"SELECT price, CASE WHEN {_NUMERIC_PRICE_SQL} "
            "THEN 'per_video' ELSE 'subscription' END FROM seen_items "
            "WHERE site_name='Synthetic Purchase' ORDER BY item_id"
        ).fetchall()
    assert {str(model) for _price, model in sql_models} == {"per_video", "subscription"}
    assert all(
        (parse_price(price) is not None) == (model == "per_video") for price, model in sql_models
    )


def test_adult_today_schema_disables_discount_controls_and_ignores_url_filter(tmp_path) -> None:
    wishlist = build_wishlist_db(tmp_path / "wishlist.db")
    adult = build_adult_db(tmp_path / "adult" / "state.db", variant="today")
    client = TestClient(create_app(make_settings(str(wishlist), str(adult))))
    response = client.get("/videos?discount_min=20")
    assert response.status_code == 200
    assert "Unavailable" in response.text
    assert "discount_min was ignored" in response.text


def test_adult_tab_slug_and_label_are_configurable(tmp_path) -> None:
    wishlist = build_wishlist_db(tmp_path / "wishlist.db")
    adult = build_adult_db(tmp_path / "adult" / "state.db", variant="today")
    client = TestClient(
        create_app(
            make_settings(
                str(wishlist), str(adult), adult_tab_slug="catalog", adult_tab_label="Catalog"
            )
        )
    )
    assert client.get("/catalog").status_code == 200
    assert "Catalog" in client.get("/catalog").text
    assert client.get("/videos").status_code == 404


def test_adult_discount_basis_precedence_and_subscription_exclusion(tmp_path) -> None:
    wishlist = build_wishlist_db(tmp_path / "wishlist.db")
    adult = build_adult_db(tmp_path / "adult" / "state.db")
    import sqlite3

    with sqlite3.connect(adult) as connection:
        connection.execute(
            "INSERT INTO seen_items "
            "(site_name,item_id,title,url,first_seen_at,video_id,pricing_model,"
            "first_price_cents,current_price_cents,list_price_cents,price_checked_at) "
            "VALUES ('Example Purchase','https://example.test/video/3004','Video 0003',"
            "'https://example.test/video/3004','2026-11-20 00:00:00','3004','per_video',"
            "2000,1500,NULL,'2026-11-25 00:00:00')"
        )
    client = TestClient(create_app(make_settings(str(wishlist), str(adult))))
    list_price = client.get("/videos?discount_min=25&sale_basis=list_price")
    assert "Video 0002</a>" in list_price.text
    assert "Video 0002 duplicate slug" not in list_price.text
    price_drop = client.get("/videos?discount_min=25&sale_basis=price_drop")
    assert "Video 0002 duplicate slug" in price_drop.text
    below_first = client.get("/videos?discount_min=25&sale_basis=below_first")
    assert "Video 0003" in below_first.text
    assert "Video 0002</a>" not in below_first.text
    excluded = client.get("/videos?discount_min=80")
    assert "1 subscription-site videos are not shown" in excluded.text
    assert "Video 0001" not in excluded.text


def test_adult_price_history_is_grouped_by_video_id_and_price_staleness_is_visible(
    tmp_path,
) -> None:
    wishlist = build_wishlist_db(tmp_path / "wishlist.db")
    adult = build_adult_db(tmp_path / "adult" / "state.db")
    client = TestClient(create_app(make_settings(str(wishlist), str(adult))))
    response = client.get("/videos?discount_min=45&sale_basis=price_drop")
    assert response.status_code == 200
    assert "Video 0002 duplicate slug" in response.text
    assert "Stale price" in response.text
    detail = client.get(
        "/videos/detail?site=Example+Purchase&item_id="
        "https%3A%2F%2Fexample.test%2Fvideo%2F3002-first-slug"
    )
    assert detail.status_code == 200
    assert "Price history" in detail.text
    assert "Synthetic description" not in detail.text


def test_adult_discount_sort_keeps_subscriptions_last_in_both_directions(tmp_path) -> None:
    wishlist = build_wishlist_db(tmp_path / "wishlist.db")
    adult = build_adult_db(tmp_path / "adult" / "state.db")
    client = TestClient(create_app(make_settings(str(wishlist), str(adult))))
    ascending = client.get("/videos?sort=discount&dir=asc").text
    descending = client.get("/videos?sort=discount&dir=desc").text
    assert ascending.index("Video 0001") > ascending.index("Video 0002 duplicate slug")
    assert descending.index("Video 0001") > descending.index("Video 0002 duplicate slug")


def test_adult_discount_sort_keeps_mixed_null_discount_rows_last(tmp_path) -> None:
    import sqlite3

    wishlist = build_wishlist_db(tmp_path / "wishlist.db")
    adult = build_adult_db(tmp_path / "adult" / "state.db")
    with sqlite3.connect(adult) as connection:
        connection.execute(
            "UPDATE seen_items SET current_price_cents=NULL WHERE item_id LIKE '%first-slug'"
        )
    client = TestClient(create_app(make_settings(str(wishlist), str(adult))))
    for direction in ("asc", "desc"):
        payload = client.get(f"/api/v1/videos/items?sort=discount&dir={direction}").json()
        items = payload["items"]
        null_item = next(item for item in items if item["item_id"].endswith("first-slug"))
        assert null_item["discount_pct"] is None
        first_null = next(index for index, item in enumerate(items) if item["discount_pct"] is None)
        assert first_null > 0
        assert all(item["discount_pct"] is None for item in items[first_null:])


def test_adult_facets_are_unfiltered_and_filters_have_visible_validation(tmp_path) -> None:
    wishlist = build_wishlist_db(tmp_path / "wishlist.db")
    adult = build_adult_db(tmp_path / "adult" / "state.db")
    client = TestClient(create_app(make_settings(str(wishlist), str(adult))))
    response = client.get("/videos?site=Example+Purchase&pricing=bogus&per_page=1&age_min=3")
    assert response.status_code == 200
    assert "Example Subscription" in response.text
    assert "Invalid pricing value was ignored" in response.text
    assert "Invalid per_page value was ignored" in response.text
    assert "Invalid age_min value was ignored" in response.text


def test_adult_facets_are_cached_separately_from_page_results(tmp_path) -> None:
    wishlist = build_wishlist_db(tmp_path / "wishlist.db")
    adult = build_adult_db(tmp_path / "adult" / "state.db")
    app = create_app(make_settings(str(wishlist), str(adult)))
    client = TestClient(app)

    response = client.get("/videos")

    assert response.status_code == 200
    cached_keys = set(app.state.sources["adult"].query_cache._values)
    assert "adult-facets" in cached_keys
    assert len(cached_keys) > 1


def test_adult_search_matches_multiple_terms_and_quoted_phrases(tmp_path) -> None:
    wishlist = build_wishlist_db(tmp_path / "wishlist.db")
    adult = build_adult_db(tmp_path / "adult" / "state.db")
    client = TestClient(create_app(make_settings(str(wishlist), str(adult))))
    assert "Video 0002 duplicate slug" in client.get('/videos?q="Video 0002" duplicate').text
    assert "Video 0001" not in client.get('/videos?q="Video 0002" duplicate').text


def test_adult_tag_any_and_all_modes_use_json_each(tmp_path) -> None:
    wishlist = build_wishlist_db(tmp_path / "wishlist.db")
    adult = build_adult_db(tmp_path / "adult" / "state.db")
    client = TestClient(create_app(make_settings(str(wishlist), str(adult))))
    any_match = client.get("/videos?tag=tag-a&tag=tag-b&tag_mode=any")
    all_match = client.get("/videos?tag=tag-a&tag=tag-b&tag_mode=all")
    assert "Video 0001" in any_match.text
    assert "Video 0001" in all_match.text
    assert "Video 0002 duplicate slug" not in all_match.text


def test_adult_more_filters_and_search_field_are_applied_and_validated(tmp_path) -> None:
    wishlist = build_wishlist_db(tmp_path / "wishlist.db")
    adult = build_adult_db(tmp_path / "adult" / "state.db")
    client = TestClient(create_app(make_settings(str(wishlist), str(adult))))
    filtered = client.get("/videos?seen_after=2026-11-24&price_min=11&q_in=desc&per_page=25")
    assert "0 videos" in filtered.text
    assert '<option value="desc" selected>Description</option>' in filtered.text
    invalid = client.get("/videos?seen_after=yesterday&price_min=bad")
    assert "Invalid seen_after value was ignored" in invalid.text
    assert "Invalid price_min value was ignored" in invalid.text


def test_adult_filters_persist_state_and_pagination_preserves_query(tmp_path) -> None:
    wishlist = build_wishlist_db(tmp_path / "wishlist.db")
    adult = build_adult_db(tmp_path / "adult" / "state.db")
    client = TestClient(create_app(make_settings(str(wishlist), str(adult))))
    response = client.get(
        "/videos?pricing=per_video&creator=Creator+A&tag=tag-a&tag_mode=all&type=Clip&notified=no&discount_min=25&per_page=25"
    )
    assert '<option value="per_video" selected>Per-video purchase</option>' in response.text
    assert 'type="checkbox" name="creator" value="Creator A" checked' in response.text
    assert '<option value="all" selected>All</option>' in response.text
    assert '<option value="no" selected>No</option>' in response.text
    assert 'type="checkbox" name="tag" value="tag-a" checked' in response.text


def test_adult_detail_chart_handles_zero_and_null_prices(tmp_path) -> None:
    import sqlite3

    wishlist = build_wishlist_db(tmp_path / "wishlist.db")
    adult = build_adult_db(tmp_path / "adult" / "state.db")
    with sqlite3.connect(adult) as connection:
        connection.execute("UPDATE price_observations SET price_cents=0")
    client = TestClient(create_app(make_settings(str(wishlist), str(adult))))
    detail_url = (
        "/videos/detail?site=Example+Purchase&item_id="
        "https%3A%2F%2Fexample.test%2Fvideo%2F3002-first-slug"
    )
    assert client.get(detail_url).status_code == 200
    assert "USD 0.00" in client.get(detail_url).text
    from storm_monitor_explorer.web.svg import compute_price_chart

    assert (
        compute_price_chart(
            [{"observed_at": "2026-01-01T00:00:00Z", "price_cents": None}],
            currency="USD",
            display_timezone="UTC",
            source="video",
        ).kind
        == "empty"
    )


def test_adult_zero_price_discount_and_site_scoped_duplicate_match_design(tmp_path) -> None:
    import sqlite3

    wishlist = build_wishlist_db(tmp_path / "wishlist.db")
    adult = build_adult_db(tmp_path / "adult" / "state.db")
    with sqlite3.connect(adult) as connection:
        connection.execute(
            "UPDATE seen_items SET current_price_cents=0 WHERE item_id LIKE '%first-slug'"
        )
        connection.execute(
            "INSERT INTO seen_items (site_name,item_id,title,url,first_seen_at,video_id,"
            "pricing_model,first_price_cents,current_price_cents) "
            "VALUES ('Another Site','https://example.test/duplicate','Video duplicate',"
            "'https://example.test/duplicate','2026-01-01','3002','per_video',2000,1000)"
        )
    client = TestClient(create_app(make_settings(str(wishlist), str(adult))))
    rows = client.get("/api/v1/videos/items").json()["items"]
    zero_price = next(row for row in rows if row["item_id"].endswith("first-slug"))
    duplicate = next(row for row in rows if row["item_id"].endswith("second-slug"))
    assert zero_price["discount_pct"] == 100
    assert duplicate["duplicate"] is False


def test_adult_same_site_duplicates_use_grouped_membership_without_correlated_scan(
    tmp_path,
) -> None:
    import sqlite3

    from storm_monitor_explorer.web.routes_adult import _DUPLICATE_SQL

    wishlist = build_wishlist_db(tmp_path / "wishlist.db")
    adult = build_adult_db(tmp_path / "adult" / "state.db")
    with sqlite3.connect(adult) as connection:
        connection.execute("DROP INDEX idx_seen_items_site_video")
        plan = connection.execute(
            f"EXPLAIN QUERY PLAN SELECT {_DUPLICATE_SQL} FROM seen_items"
        ).fetchall()
        assert not any("CORRELATED" in str(row).upper() for row in plan)
        rows = [
            (
                "Example Purchase",
                f"https://example.test/bulk/{index}",
                f"Bulk {index}",
                f"https://example.test/bulk/{index}",
                "2026-12-01",
                str(9000 + index // 2),
                "per_video",
                2000,
                1000,
            )
            for index in range(4000)
        ]
        connection.executemany(
            "INSERT INTO seen_items (site_name,item_id,title,url,first_seen_at,video_id,"
            "pricing_model,first_price_cents,current_price_cents) VALUES (?,?,?,?,?,?,?,?,?)",
            rows,
        )
    client = TestClient(create_app(make_settings(str(wishlist), str(adult))))
    items = client.get("/api/v1/videos/items?per_page=250&q=Bulk").json()["items"]
    assert all(row["duplicate"] for row in items)


@pytest.mark.slow
def test_adult_duplicate_scale_query_returns_page_and_uses_no_correlated_scan(tmp_path) -> None:
    import sqlite3

    wishlist = build_wishlist_db(tmp_path / "wishlist.db")
    adult = build_adult_db(tmp_path / "adult" / "state.db")
    with sqlite3.connect(adult) as connection:
        connection.execute("DROP INDEX idx_seen_items_site_video")
        rows = [
            (
                "Scale Site",
                f"https://example.test/scale/{index}",
                f"Scale {index}",
                f"https://example.test/scale/{index}",
                "2026-12-01",
                str(100000 + index // 250),
                "per_video",
                2000,
                1000,
            )
            for index in range(50_000)
        ]
        connection.executemany(
            "INSERT INTO seen_items (site_name,item_id,title,url,first_seen_at,video_id,"
            "pricing_model,first_price_cents,current_price_cents) VALUES (?,?,?,?,?,?,?,?,?)",
            rows,
        )
    client = TestClient(create_app(make_settings(str(wishlist), str(adult))))
    response = client.get("/api/v1/videos/items?per_page=250")
    assert response.status_code == 200
    assert len(response.json()["items"]) == 250
    assert response.json()["total"] == 50_003


def test_adult_delivery_failure_projects_badge_and_filter(tmp_path) -> None:
    import sqlite3

    wishlist = build_wishlist_db(tmp_path / "wishlist.db")
    adult = build_adult_db(tmp_path / "adult" / "state.db")
    with sqlite3.connect(adult) as connection:
        connection.execute(
            "INSERT INTO failed_notifications (site_name,item_id,attempt_count,last_error) "
            "VALUES (?,?,?,?)",
            (
                "Example Subscription",
                "https://example.test/videos/subscription-0001",
                3,
                "synthetic failure",
            ),
        )
    client = TestClient(create_app(make_settings(str(wishlist), str(adult))))
    html = client.get("/videos")
    api = client.get("/api/v1/videos/items")
    filtered = client.get("/api/v1/videos/items?delivery_failing=1").json()
    assert "Delivery failing" in html.text
    item = next(row for row in api.json()["items"] if row["item_id"].endswith("subscription-0001"))
    assert item["delivery_failing"] is True
    assert any(row["item_id"].endswith("subscription-0001") for row in filtered["items"])


def test_adult_sale_basis_requires_discount_filter_and_reports_invalid_values(tmp_path) -> None:
    wishlist = build_wishlist_db(tmp_path / "wishlist.db")
    adult = build_adult_db(tmp_path / "adult" / "state.db")
    client = TestClient(create_app(make_settings(str(wishlist), str(adult))))
    query = "/videos?sale_basis=bad&sale_basis=list_price"
    html = client.get(query)
    api = client.get("/api/v1/videos/items?sale_basis=bad&sale_basis=list_price")
    notices = json.loads(api.headers["x-notices"])
    assert "Invalid sale_basis value was ignored." in notices
    assert "sale_basis requires discount_min and was ignored." in notices
    assert all(notice in html.text for notice in notices)


def test_adult_staleness_configuration_uses_only_price_freshness_setting() -> None:
    assert "adult_stale_after_hours" not in Settings.model_fields
    assert "adult_price_stale_after_hours" in Settings.model_fields


def test_adult_detail_caps_observations_with_visible_notice(tmp_path) -> None:
    import sqlite3
    from datetime import datetime, timedelta

    wishlist = build_wishlist_db(tmp_path / "wishlist.db")
    adult = build_adult_db(tmp_path / "adult" / "state.db")
    with sqlite3.connect(adult) as connection:
        connection.execute(
            "DELETE FROM price_observations WHERE site_name='Example Purchase' AND video_id='3003'"
        )
        connection.executemany(
            "INSERT INTO price_observations (site_name,video_id,observed_at,price_cents,currency) "
            "VALUES ('Example Purchase','3003',?,?, 'USD')",
            [
                (
                    (datetime(2025, 1, 1) + timedelta(days=index)).isoformat(" "),
                    index + 1,
                )
                for index in range(501)
            ],
        )
    client = TestClient(create_app(make_settings(str(wishlist), str(adult))))
    response = client.get(
        "/videos/detail?site=Example+Purchase&item_id="
        "https%3A%2F%2Fexample.test%2Fvideo%2F3002-first-slug"
        "&page=1"
    )
    assert response.status_code == 200
    assert "Showing 500 of 501 observations." in response.text
    assert "Current USD 5.01" in response.text
    assert "2025-01-01 00:00" in response.text
    assert "$5.01</td>" in response.text
    assert "$0.02</td>" in response.text
    assert "$0.01</td>" not in response.text
    assert response.text.count("<tr>") == 501


def test_video_chart_reports_unavailable_history_capability(tmp_path) -> None:
    import sqlite3

    wishlist = build_wishlist_db(tmp_path / "wishlist.db")
    adult = build_adult_db(tmp_path / "adult" / "state.db")
    with sqlite3.connect(adult) as connection:
        connection.execute("DROP TABLE price_observations")
    client = TestClient(create_app(make_settings(str(wishlist), str(adult))))
    response = client.get(
        "/videos/detail?site=Example+Purchase&item_id="
        "https%3A%2F%2Fexample.test%2Fvideo%2F3002-first-slug"
    )
    assert response.status_code == 200
    assert "Price history isn't available." in response.text


def test_adult_detail_history_pages_are_newest_first_without_overlap(tmp_path) -> None:
    import sqlite3
    from datetime import datetime, timedelta

    wishlist = build_wishlist_db(tmp_path / "wishlist.db")
    adult = build_adult_db(tmp_path / "adult" / "state.db")
    with sqlite3.connect(adult) as connection:
        connection.execute(
            "DELETE FROM price_observations WHERE site_name='Example Purchase' AND video_id='3003'"
        )
        connection.executemany(
            "INSERT INTO price_observations "
            "(site_name,video_id,observed_at,price_cents,currency) VALUES "
            "('Example Purchase','3003',?,?, 'USD')",
            [
                (
                    (datetime(2023, 1, 1) + timedelta(days=index)).isoformat(" "),
                    index,
                )
                for index in range(1001)
            ],
        )
    client = TestClient(create_app(make_settings(str(wishlist), str(adult))))
    url = (
        "/videos/detail?site=Example+Purchase&item_id="
        "https%3A%2F%2Fexample.test%2Fvideo%2F3002-first-slug"
    )
    first = client.get(url + "&page=1", headers={"HX-Request": "true"})
    second = client.get(url + "&page=2", headers={"HX-Request": "true"})
    assert first.status_code == second.status_code == 200
    assert "Showing 500 of 1001 observations." in first.text
    assert "$10.00</td>" in first.text
    assert "$5.02</td>" in first.text
    assert "$5.00</td>" not in first.text
    assert "$5.00</td>" in second.text
    assert "$0.01</td>" in second.text
    assert "$5.01</td>" not in second.text
    assert "site=Example+Purchase" in second.text and "item_id=" in second.text
    assert "page=1" in second.text


@pytest.mark.parametrize("page", ["-1", "bogus"])
def test_adult_detail_invalid_page_falls_back_with_notice(tmp_path, page: str) -> None:
    wishlist = build_wishlist_db(tmp_path / "wishlist.db")
    adult = build_adult_db(tmp_path / "adult" / "state.db")
    client = TestClient(create_app(make_settings(str(wishlist), str(adult))))
    response = client.get(
        "/videos/detail?site=Example+Purchase&item_id="
        "https%3A%2F%2Fexample.test%2Fvideo%2F3002-first-slug&page=" + page,
        headers={"HX-Request": "true"},
    )
    assert response.status_code == 200
    assert "Invalid page value was ignored." in response.text


def test_adult_age_filters_are_dropdowns_and_no_pricing_discount_sort_is_canonical(
    tmp_path,
) -> None:
    wishlist = build_wishlist_db(tmp_path / "wishlist.db")
    adult = build_adult_db(tmp_path / "adult" / "state.db", variant="legacy")
    settings = make_settings(str(wishlist), str(adult), long_standing_days=200)
    client = TestClient(create_app(settings))
    response = client.get("/videos?age_min=200&discount_min=20&sort=discount")
    assert response.status_code == 200
    assert '<select name="age_min">' in response.text
    assert '<option value="200" selected>200 days</option>' in response.text
    assert '<input type="number" min="0" name="age_min"' not in response.text
    assert 'aria-sort="descending"' in response.text
    assert 'href="/videos?age_min=200&amp;sort=title"' in response.text
    assert 'href="/videos?age_min=200&amp;discount_min=20&amp;sort=discount' not in response.text


def test_adult_price_drop_basis_requires_no_list_price(tmp_path) -> None:
    import sqlite3

    wishlist = build_wishlist_db(tmp_path / "wishlist.db")
    adult = build_adult_db(tmp_path / "adult" / "state.db")
    with sqlite3.connect(adult) as connection:
        connection.execute(
            "UPDATE seen_items SET current_price_cents=1000,list_price_cents=900 "
            "WHERE site_name='Example Purchase' AND video_id IN ('3002','3003')"
        )
        connection.execute(
            "INSERT INTO price_observations "
            "(site_name,video_id,observed_at,price_cents,currency) "
            "VALUES ('Example Purchase','3003','2026-12-01 00:00:00',2000,'USD')"
        )
    client = TestClient(create_app(make_settings(str(wishlist), str(adult))))
    response = client.get("/videos?discount_min=20&sale_basis=price_drop")
    assert response.status_code == 200
    assert "Video 0002 duplicate slug" not in response.text


def test_adult_ten_x_queries_stay_bounded_and_page_urls_keep_filters(tmp_path, monkeypatch) -> None:
    import sqlite3
    import time

    from storm_monitor_explorer.web import routes_adult

    wishlist = build_wishlist_db(tmp_path / "wishlist.db")
    adult = build_adult_db(tmp_path / "adult" / "state.db")
    with sqlite3.connect(adult) as connection:
        for index in range(27):
            connection.execute(
                "INSERT INTO seen_items (site_name,item_id,title,url,first_seen_at,notified_at,"
                "performers,tags,duration,video_type,creator,price,video_id,pricing_model,"
                "first_price_cents,current_price_cents,list_price_cents,price_checked_at) "
                "VALUES (?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                (
                    "Example Purchase",
                    f"https://example.test/video/scale-{index}",
                    f"Scale video {index:02d}",
                    f"https://example.test/video/scale-{index}",
                    "2026-12-01 00:00:00",
                    None,
                    '["Performer A"]',
                    '["tag-a", "tag-b"]',
                    "10:00",
                    "Clip",
                    "Creator A",
                    "10.00",
                    f"S{index}",
                    "per_video",
                    2000,
                    1000,
                    1500,
                    "2026-12-01 00:00:00",
                ),
            )
    calls = 0
    original = routes_adult._make_row

    def count_mapped(*args, **kwargs):
        nonlocal calls
        calls += 1
        return original(*args, **kwargs)

    monkeypatch.setattr(routes_adult, "_make_row", count_mapped)
    client = TestClient(create_app(make_settings(str(wishlist), str(adult))))
    start = time.perf_counter()
    default = client.get("/videos?per_page=25&q=video")
    default_duration = time.perf_counter() - start
    assert default.status_code == 200
    assert "30 videos" in default.text
    assert "page=2" in default.text
    assert "q=video" in default.text
    start = time.perf_counter()
    heavy = client.get(
        "/videos?tag=tag-a&tag=tag-b&tag_mode=all&performer=Performer+A&creator=Creator+A&pricing=per_video&per_page=25"
    )
    heavy_duration = time.perf_counter() - start
    assert heavy.status_code == 200
    assert default_duration < 2.0
    assert heavy_duration < 2.0
    assert calls <= 50


def test_adult_invalid_notices_do_not_repeat_from_cached_result(tmp_path) -> None:
    wishlist = build_wishlist_db(tmp_path / "wishlist.db")
    adult = build_adult_db(tmp_path / "adult" / "state.db")
    client = TestClient(create_app(make_settings(str(wishlist), str(adult))))
    url = "/videos?dur_min=bad&seen_after=2026-02-30&discount_min=17"
    for _ in range(2):
        rendered = client.get(url).text
        assert rendered.count("Invalid dur_min value was ignored.") == 1
        assert rendered.count("Invalid seen_after value was ignored.") == 1
        assert rendered.count("Invalid discount_min value was ignored.") == 1
    assert "Invalid dur_min" not in client.get("/videos").text
