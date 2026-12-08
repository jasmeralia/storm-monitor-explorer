"""API, export, and preset checks over synthetic databases."""

import csv
import io
import json
import sqlite3
from html.parser import HTMLParser
from pathlib import Path

import pytest
from fastapi.testclient import TestClient
from tests.fixtures.builders import build_adult_db, build_trakt_db, build_wishlist_db

from storm_monitor_explorer.app import create_app
from storm_monitor_explorer.config import Settings


def test_wishlist_json_api_matches_html_total_and_rows(tmp_path) -> None:
    wishlist = build_wishlist_db(tmp_path / "wishlist.db")
    client = TestClient(create_app(_settings(wishlist)))
    html = client.get("/wishlists?q=Item+0001")
    api = client.get("/api/v1/wishlists/items?q=Item+0001")
    assert api.status_code == 200
    payload = api.json()
    assert payload["total"] == 1
    assert payload["items"][0]["item_id"] == "ITEM0001"
    assert set(payload) == {"items", "total", "page", "per_page", "sort", "facets", "source_status"}
    assert "Item 0001" in html.text


def test_csv_escapes_formula_values_and_obeys_export_row_cap(tmp_path) -> None:
    wishlist = build_wishlist_db(tmp_path / "wishlist.db")
    with sqlite3.connect(wishlist) as connection:
        connection.execute("UPDATE items SET name='=SUM(1,1)' WHERE item_id='ITEM0001'")
    client = TestClient(create_app(_settings(wishlist, export_max_rows=1)))
    response = client.get("/wishlists/items.csv")
    assert response.status_code == 200
    parsed = list(csv.reader(io.StringIO(response.text)))
    assert parsed[1][0] == "'=SUM(1,1)"
    assert len(parsed) == 2
    assert response.headers["x-export-truncated"] == "true"


def test_csv_price_column_contains_known_price_cents(tmp_path) -> None:
    wishlist = build_wishlist_db(tmp_path / "wishlist.db")
    client = TestClient(create_app(_settings(wishlist)))
    parsed = list(csv.reader(io.StringIO(client.get("/wishlists/items.csv").text)))
    price_index = parsed[0].index("price_cents")
    assert parsed[1][price_index] == "1200"


def test_wishlist_item_exports_include_html_reference_fields(tmp_path) -> None:
    wishlist = build_wishlist_db(tmp_path / "wishlist.db")
    client = TestClient(create_app(_settings(wishlist)))
    html = client.get("/wishlists?q=Item+0001").text
    csv_response = client.get("/wishlists/items.csv?q=Item+0001")
    json_response = client.get("/wishlists/items.json?q=Item+0001").json()
    csv_rows = list(csv.DictReader(io.StringIO(csv_response.text)))
    required = {"reference_cents", "discount_pct", "sale_basis"}
    assert required <= set(csv_rows[0])
    assert required <= set(json_response["items"][0])
    assert "vs list price" in html
    assert csv_rows[0]["reference_cents"] == "2400"
    assert csv_rows[0]["sale_basis"] == "list_price"
    assert json_response["items"][0]["reference_cents"] == 2400


def test_busy_wishlist_export_requires_full_cached_export(tmp_path) -> None:
    wishlist = build_wishlist_db(tmp_path / "wishlist.db")
    client = TestClient(create_app(_settings(wishlist, db_busy_timeout_ms=20)))
    assert client.get("/wishlists?per_page=25").status_code == 200
    writer = sqlite3.connect(wishlist, timeout=0.02)
    try:
        writer.execute("BEGIN EXCLUSIVE")
        writer.execute("UPDATE items SET name='pending write' WHERE item_id='ITEM0001'")
        response = client.get("/wishlists/items.csv")
        assert response.status_code == 503
        assert response.headers["retry-after"] == "2"
        assert response.json()["error"]["status"] == "busy"
    finally:
        writer.rollback()
        writer.close()


def test_busy_wishlist_export_uses_cached_full_export(tmp_path) -> None:
    wishlist = build_wishlist_db(tmp_path / "wishlist.db")
    client = TestClient(create_app(_settings(wishlist, db_busy_timeout_ms=20)))
    warmed = client.get("/wishlists/items.csv")
    assert warmed.status_code == 200
    writer = sqlite3.connect(wishlist, timeout=0.02)
    try:
        writer.execute("BEGIN EXCLUSIVE")
        writer.execute("UPDATE items SET name='pending write' WHERE item_id='ITEM0001'")
        response = client.get("/wishlists/items.csv")
        assert response.status_code == 200
        assert response.headers["x-export-truncated"] == "false"
        assert len(list(csv.DictReader(io.StringIO(response.text)))) == 2
    finally:
        writer.rollback()
        writer.close()


def test_adult_export_escapes_title_performer_and_tag_cells(tmp_path) -> None:
    wishlist = build_wishlist_db(tmp_path / "wishlist.db")
    adult = build_adult_db(tmp_path / "adult" / "state.db")
    with sqlite3.connect(adult) as connection:
        connection.execute(
            "UPDATE seen_items SET title=?, performers=?, tags=? WHERE title=?",
            ("@video", '["=SUM(1,1)"]', '["+tag"]', "Video 0002"),
        )
    client = TestClient(create_app(_settings(wishlist, adult=adult)))
    response = client.get("/videos/items.csv")
    rows = list(csv.DictReader(io.StringIO(response.text)))
    row = next(value for value in rows if value["title"] == "'@video")
    assert row["performer_values"] == "'=SUM(1,1)"
    assert row["tag_values"] == "'+tag"


def test_exports_are_not_retained_in_the_general_query_cache(tmp_path) -> None:
    wishlist = build_wishlist_db(tmp_path / "wishlist.db")
    app = create_app(_settings(wishlist))
    client = TestClient(app)
    assert client.get("/wishlists/items.csv").status_code == 200
    source = app.state.sources["wishlists"]
    assert source.query_cache._values == {}


def test_request_logs_never_include_search_terms(tmp_path, caplog) -> None:
    wishlist = build_wishlist_db(tmp_path / "wishlist.db")
    client = TestClient(create_app(_settings(wishlist)))
    with caplog.at_level("INFO", logger="storm_monitor_explorer.requests"):
        response = client.get("/wishlists?q=secret-term")
    assert response.status_code == 200
    assert "secret-term" not in caplog.text
    assert any(getattr(record, "q_length", None) == 11 for record in caplog.records)


def test_request_logging_uses_configured_adult_slug(tmp_path, caplog) -> None:
    wishlist = build_wishlist_db(tmp_path / "wishlist.db")
    adult = build_adult_db(tmp_path / "adult" / "state.db")
    settings = _settings(wishlist, adult=adult, adult_tab_slug="catalog")
    with caplog.at_level("INFO", logger="storm_monitor_explorer.requests"):
        response = TestClient(create_app(settings)).get("/catalog")
    assert response.status_code == 200
    request_record = next(
        record for record in caplog.records if record.name == "storm_monitor_explorer.requests"
    )
    assert request_record.source == "adult"


def test_json_export_contains_all_matching_rows_and_truncation_metadata(tmp_path) -> None:
    wishlist = build_wishlist_db(tmp_path / "wishlist.db")
    client = TestClient(create_app(_settings(wishlist, export_max_rows=1)))
    response = client.get("/wishlists/items.json")
    payload = response.json()
    assert payload["total"] == 2
    assert payload["exported"] == 1
    assert payload["truncated"] is True
    assert response.headers["x-export-truncated"] == "true"
    assert response.headers["content-disposition"] == 'attachment; filename="wishlist-items.json"'


def test_changes_pages_and_export_keep_distinct_event_identities(tmp_path) -> None:
    wishlist = build_wishlist_db(tmp_path / "wishlist.db")
    with sqlite3.connect(wishlist) as db:
        db.executemany(
            "INSERT INTO events (ts, platform, wishlist_id, event_type, item_id, name) "
            "VALUES (?, 'example_store', 'LIST0001', 'added', ?, ?)",
            [
                (
                    f"2026-01-{(index % 28) + 1:02d}T00:00:00+00:00",
                    f"EVT{index:03d}",
                    f"Event {index:03d}",
                )
                for index in range(33)
            ],
        )
    client = TestClient(create_app(_settings(wishlist)))

    page_two_first = client.get("/api/v1/wishlists/changes?page=2&per_page=25").json()
    page_one_second = client.get("/api/v1/wishlists/changes?page=1&per_page=25").json()
    page_one_again = client.get("/api/v1/wishlists/changes?page=1&per_page=25").json()
    page_two_again = client.get("/api/v1/wishlists/changes?page=2&per_page=25").json()

    def identity(row: dict[str, object]) -> tuple[object, object, object]:
        return row["ts"], row["item_id"], row["event_type"]

    ids_one = {identity(row) for row in page_one_second["items"]}
    ids_two = {identity(row) for row in page_two_first["items"]}
    assert page_one_second["per_page"] == 25
    assert len(ids_one) == 25
    assert len(ids_two) == 11
    assert ids_one.isdisjoint(ids_two), ids_one & ids_two
    assert {identity(row) for row in page_one_again["items"]} == ids_one
    assert {identity(row) for row in page_two_again["items"]} == ids_two

    exported = client.get("/wishlists/changes.json?per_page=25").json()
    exported_ids = [identity(row) for row in exported["items"]]
    assert exported["total"] == exported["exported"] == 36
    assert len(exported_ids) == len(set(exported_ids))


def test_busy_wishlist_returns_retryable_503_across_html_api_and_exports(tmp_path) -> None:
    wishlist = build_wishlist_db(tmp_path / "wishlist.db")
    client = TestClient(create_app(_settings(wishlist, db_busy_timeout_ms=20)))
    writer = sqlite3.connect(wishlist, timeout=0.02)
    try:
        writer.execute("BEGIN EXCLUSIVE")
        writer.execute("UPDATE items SET name='pending write' WHERE item_id='ITEM0001'")
        for url in (
            "/wishlists",
            "/api/v1/wishlists/items",
            "/wishlists/items.json",
            "/wishlists/items.csv",
        ):
            response = client.get(url)
            assert response.status_code == 503, (url, response.status_code, response.text)
            assert response.headers["retry-after"] == "2"
            if "json" in url or "api" in url or url.endswith(".csv"):
                assert response.json()["error"]["status"] == "busy"
                assert response.json()["error"]["retryable"] is True
            else:
                assert "Source busy" in response.text
        assert client.get("/api/v1/status").status_code == 503
    finally:
        writer.rollback()
        writer.close()

    recovered = client.get("/api/v1/wishlists/items")
    assert recovered.status_code == 200


def test_busy_wishlist_serves_warmed_cache_as_stale_and_recovers(tmp_path) -> None:
    wishlist = build_wishlist_db(tmp_path / "wishlist.db")
    client = TestClient(create_app(_settings(wishlist, db_busy_timeout_ms=20)))
    assert client.get("/api/v1/wishlists/items?q=Item").status_code == 200
    source = client.app.state.sources["wishlists"]
    assert any(key.startswith("/wishlists") for key in source.reader._last_success)
    writer = sqlite3.connect(wishlist, timeout=0.02)
    try:
        writer.execute("BEGIN EXCLUSIVE")
        writer.execute("UPDATE items SET name='pending write' WHERE item_id='ITEM0001'")
        assert client.get("/api/v1/status").json()["sources"]["wishlists"]["status"] == "busy"
        busy_status = client.get("/api/v1/status").json()["sources"]["wishlists"]
        assert set(busy_status) == {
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
        api = client.get("/api/v1/wishlists/items?q=Item")
        assert api.status_code == 200
        assert api.headers["x-result-stale"] == "true"
        assert any("stale" in notice.lower() for notice in json.loads(api.headers["x-notices"])), (
            api.json(),
            source.reader.last_degraded_reason,
            list(source.reader._last_success),
        )
        html = client.get("/wishlists?q=Item")
        assert html.status_code == 200
        assert "possibly stale" in html.text
        csv_export = client.get("/wishlists/items.csv?q=Item")
        assert csv_export.status_code == 503
        assert csv_export.headers["retry-after"] == "2"
        assert csv_export.json()["error"]["status"] == "busy"
    finally:
        writer.rollback()
        writer.close()


def test_busy_content_views_return_retryable_503_panels(tmp_path, monkeypatch) -> None:
    from tests.fixtures.builders import build_adult_db, build_trakt_db

    wishlist = build_wishlist_db(tmp_path / "wishlist.db")
    trakt = build_trakt_db(tmp_path / "trakt.db")
    adult = build_adult_db(tmp_path / "adult" / "state.db")
    client = TestClient(create_app(_settings(wishlist, trakt=trakt, adult=adult)))
    paths = {
        "wishlists": [
            "/wishlists/changes",
            "/wishlists/lists",
            "/wishlists/item?platform=example_store&list=LIST0001&id=ITEM0001",
        ],
        "trakt": ["/trakt", "/trakt/alerts"],
        "adult": [
            "/videos",
            "/videos/detail?site=Example+Subscription&item_id="
            "https%3A%2F%2Fexample.test%2Fvideos%2Fsubscription-0001",
        ],
    }
    for source_name, urls in paths.items():
        source = client.app.state.sources[source_name]
        original = source.read_cached

        def busy(*_args, **_kwargs):
            raise sqlite3.OperationalError("database is locked")

        for url in urls:
            monkeypatch.setattr(source, "read_cached", busy)
            response = client.get(url)
            assert response.status_code == 503, (url, response.text)
            assert response.headers["retry-after"] == "2"
            assert "Source busy, retrying shortly." in response.text
            monkeypatch.setattr(source, "read_cached", original)


@pytest.mark.parametrize(
    ("error_message", "expected_status", "expected_reason", "retryable"),
    [
        ("interrupted", "timeout", "Query timed out, retry shortly.", True),
        ("database disk image is malformed", "unavailable", "Source unavailable.", False),
    ],
)
def test_operational_errors_return_source_503_for_html_and_json(
    tmp_path, monkeypatch, error_message, expected_status, expected_reason, retryable
) -> None:
    wishlist = build_wishlist_db(tmp_path / "wishlist.db")
    client = TestClient(create_app(_settings(wishlist)), raise_server_exceptions=False)
    source = client.app.state.sources["wishlists"]

    def fail(*_args, **_kwargs):
        raise sqlite3.OperationalError(error_message)

    monkeypatch.setattr(source, "read_cached", fail)
    html = client.get("/wishlists")
    assert html.status_code == 503
    assert 'class="error-panel"' in html.text
    assert f"<h2>Source {expected_status}</h2>" in html.text
    assert expected_reason in html.text
    api = client.get("/api/v1/wishlists/items")
    assert api.status_code == 503
    if retryable:
        assert api.headers["retry-after"] == "2"
    else:
        assert "retry-after" not in api.headers
    assert api.json() == {
        "error": {
            "status": expected_status,
            "reason": expected_reason,
            "retryable": retryable,
        }
    }


def test_prefixed_busy_api_errors_use_the_matching_source(tmp_path, monkeypatch) -> None:
    from fastapi import Request

    from storm_monitor_explorer.app import require_usable_source

    wishlist = build_wishlist_db(tmp_path / "wishlist.db")
    trakt = build_trakt_db(tmp_path / "trakt.db")
    adult = build_adult_db(tmp_path / "adult" / "state.db")
    app = create_app(_settings(wishlist, trakt=trakt, adult=adult, root_path="/monitor"))
    client = TestClient(app, root_path="/monitor", raise_server_exceptions=False)

    async def add_root_path_after_routing(request: Request) -> None:
        request.scope["path"] = f"/monitor{request.scope['path']}"

    app.dependency_overrides[require_usable_source] = add_root_path_after_routing
    test_cases = {
        "trakt": (trakt, "/api/v1/trakt/items"),
        "adult": (adult, "/api/v1/videos/items"),
    }
    for source_name, (database_path, url) in test_cases.items():
        source = app.state.sources[source_name]

        def busy(*_args, **_kwargs):
            raise sqlite3.OperationalError(
                "database is locked: attempt to write a readonly database"
            )

        monkeypatch.setattr(source, "read_cached", busy)
        monkeypatch.setattr(
            "storm_monitor_explorer.app.has_hot_rollback_journal",
            lambda path, expected=database_path: Path(path) == Path(expected),
        )
        response = client.get(url)
        assert response.status_code == 503
        error_body = response.json()["error"]
        assert error_body["status"] == "degraded"
        assert "monitor must reopen" in error_body["reason"]


def test_extreme_numeric_filters_are_ignored_with_notices(tmp_path) -> None:
    wishlist = build_wishlist_db(tmp_path / "wishlist.db")
    trakt = build_trakt_db(tmp_path / "trakt.db")
    adult = build_adult_db(tmp_path / "adult" / "state.db")
    client = TestClient(create_app(_settings(wishlist, trakt=trakt, adult=adult)))
    cases = [
        ("/wishlists?price_below=1e999999999", "price_below"),
        ("/wishlists?price_min=1e999999999", "price_min"),
        ("/wishlists?price_below=Infinity", "price_below"),
        ("/wishlists?page=99999999999999999999999", "page"),
        ("/wishlists?per_page=99999999999999999999", "per_page"),
        ("/videos?dur_min=99999999999999999999", "dur_min"),
        ("/videos?dur_max=99999999999999999999", "dur_max"),
        ("/videos?age_min=99999999999999999999", "age_min"),
        ("/trakt?year_min=99999999999999999999", "year_min"),
        ("/wishlists/items.json?price_below=1e999999999", "price_below"),
        ("/wishlists/items.csv?price_below=1e999999999", "price_below"),
        ("/videos/items.json?price_min=1e999999999", "price_min"),
        ("/videos/items.csv?price_min=1e999999999", "price_min"),
    ]
    for url, field in cases:
        response = client.get(url)
        assert response.status_code == 200, (url, response.text)
        notice_text = (
            response.headers.get("x-notices", "")
            if "json" in url
            else response.headers.get("x-notices", "")
            if ".csv" in url
            else response.text
        )
        assert f"Invalid {field} value was ignored." in notice_text, url
    assert client.get("/api/v1/wishlists/items?q=Item").status_code == 200


def test_presets_are_rendered_and_invalid_entries_are_ignored(tmp_path) -> None:
    wishlist = build_wishlist_db(tmp_path / "wishlist.db")
    preset_path = tmp_path / "saved-views.yaml"
    preset_path.write_text(
        "- tab: wishlists\n  name: Oldest books\n  query: {sort: age, dir: desc}\n"
        "- tab: unknown\n  name: Invalid\n  query: {}\n"
        "- tab: wishlists\n  name: Broken\n  query: not-a-map\n",
        encoding="utf-8",
    )
    client = TestClient(create_app(_settings(wishlist, saved_views_path=preset_path)))
    response = client.get("/wishlists")
    assert response.status_code == 200
    assert "Oldest books" in response.text
    assert "Invalid" not in response.text and "Broken" not in response.text


def test_decimal_hundred_uses_plain_form_and_preset_values(tmp_path) -> None:
    from storm_monitor_explorer.web.params import encode_state, parse_wishlist_state
    from storm_monitor_explorer.web.presets import load_presets

    state = parse_wishlist_state({"price_below": ["100"]})
    assert encode_state(state)["price_below"] == "100"
    path = tmp_path / "decimal-preset.yaml"
    path.write_text(
        "- tab: wishlists\n  name: Hundred dollars\n  query: {price_below: 100}\n",
        encoding="utf-8",
    )
    assert load_presets(path, "wishlists")[0]["url"] == "/wishlists?price_below=100"


def test_readme_preset_example_uses_query_and_parses() -> None:
    import yaml

    readme = Path("README.md").read_text(encoding="utf-8")
    example = readme.split("```yaml\n", maxsplit=1)[1].split("\n```", maxsplit=1)[0]
    entries = yaml.safe_load(example)
    assert entries and all("query" in entry and "params" not in entry for entry in entries)


def test_all_source_get_routes_preserve_fixture_files(tmp_path) -> None:
    wishlist = build_wishlist_db(tmp_path / "wishlist.db")
    trakt = build_trakt_db(tmp_path / "trakt.db")
    adult = build_adult_db(tmp_path / "adult" / "state.db")
    paths = [wishlist, trakt, adult]
    before = {str(path): (path.stat().st_mtime_ns, path.stat().st_size) for path in paths}
    client = TestClient(create_app(_settings(wishlist, trakt, adult)))
    for url in (
        "/wishlists",
        "/wishlists/changes",
        "/wishlists/lists",
        "/wishlists/item?platform=example_store&list=LIST0001&id=ITEM0001",
        "/trakt",
        "/trakt/alerts",
        "/videos",
        "/videos/detail?site=Example+Purchase&item_id=https%3A%2F%2Fexample.test%2Fvideo%2F3002-first-slug",
    ):
        assert client.get(url).status_code == 200
    after = {str(path): (path.stat().st_mtime_ns, path.stat().st_size) for path in paths}
    assert after == before


class _AccessibilityParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.skip_link = False
        self.heading_count = 0
        self.tables: list[dict[str, object]] = []
        self._table: dict[str, object] | None = None
        self._in_head = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        values = dict(attrs)
        if tag == "a" and values.get("href") == "#main-content":
            self.skip_link = True
        if tag == "h1":
            self.heading_count += 1
        if tag == "table":
            self._table = {"caption": False, "headers": []}
            self.tables.append(self._table)
        elif tag == "thead":
            self._in_head = True
        elif tag == "tbody":
            self._in_head = False
        elif tag == "caption" and self._table is not None:
            self._table["caption"] = True
        elif tag == "th" and self._table is not None and self._in_head:
            headers = self._table["headers"]
            assert isinstance(headers, list)
            headers.append(values)


class _StatusMessages(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.messages: list[str] = []
        self._active = False
        self._parts: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "p" and dict(attrs).get("role") == "status":
            self._active = True
            self._parts = []

    def handle_endtag(self, tag: str) -> None:
        if tag == "p" and self._active:
            self.messages.append(" ".join("".join(self._parts).split()))
            self._active = False

    def handle_data(self, data: str) -> None:
        if self._active:
            self._parts.append(data)


def test_primary_tabs_have_skip_link_and_accessible_sortable_tables(tmp_path) -> None:
    wishlist = build_wishlist_db(tmp_path / "wishlist.db")
    trakt = build_trakt_db(tmp_path / "trakt.db")
    adult = build_adult_db(tmp_path / "adult" / "state.db")
    client = TestClient(create_app(_settings(wishlist, trakt, adult)))
    for url in ("/wishlists", "/trakt", "/videos"):
        response = client.get(url)
        parser = _AccessibilityParser()
        parser.feed(response.text)
        assert parser.skip_link is True
        assert parser.heading_count == 1
        assert parser.tables
        for table in parser.tables:
            assert table["caption"] is True
            headers = table["headers"]
            assert isinstance(headers, list)
            for header in headers:
                assert header.get("scope") == "col"
                if "aria-sort" in header:
                    assert header["aria-sort"] in {"ascending", "descending", "none"}


def test_secondary_views_and_status_cards_are_accessible(tmp_path) -> None:
    wishlist = build_wishlist_db(tmp_path / "wishlist.db")
    trakt = build_trakt_db(tmp_path / "trakt.db")
    adult = build_adult_db(tmp_path / "adult" / "state.db")
    client = TestClient(create_app(_settings(wishlist, trakt, adult)))
    for url in (
        "/wishlists/changes",
        "/wishlists/lists",
        "/wishlists/item?platform=example_store&list=LIST0001&id=ITEM0001",
        "/trakt/alerts",
        "/status",
    ):
        response = client.get(url, headers={"accept": "text/html"})
        html = response.text
        parser = _AccessibilityParser()
        parser.feed(html)
        assert parser.heading_count == 1, url
        assert (
            parser.tables
            if url != "/status"
            else html.count('<article class="panel status-card">') == 3
        ), url
        for table in parser.tables:
            assert table["caption"] is True, url
            for header in table["headers"]:
                assert header.get("scope") == "col", (url, header)


def test_sortable_tables_flip_aria_sort_and_keep_keyboard_links(tmp_path) -> None:
    wishlist = build_wishlist_db(tmp_path / "wishlist.db")
    trakt = build_trakt_db(tmp_path / "trakt.db")
    adult = build_adult_db(tmp_path / "adult" / "state.db")
    client = TestClient(create_app(_settings(wishlist, trakt, adult)))
    sort_cases = (
        ("/wishlists?sort=name&dir=asc", "/wishlists?sort=name&dir=desc"),
        (
            "/wishlists/changes?sort=name&dir=asc",
            "/wishlists/changes?sort=name&dir=desc",
        ),
        ("/wishlists/lists?sort=name&dir=asc", "/wishlists/lists?sort=name&dir=desc"),
        ("/trakt?sort=title&dir=asc", "/trakt?sort=title&dir=desc"),
        ("/trakt/alerts?sort=title&dir=asc", "/trakt/alerts?sort=title&dir=desc"),
        ("/videos?sort=title&dir=asc", "/videos?sort=title&dir=desc"),
    )
    for ascending_url, descending_url in sort_cases:
        for url, expected in (
            (ascending_url, "ascending"),
            (descending_url, "descending"),
        ):
            response = client.get(url)
            parser = _AccessibilityParser()
            parser.feed(response.text)
            sortable = [
                header
                for table in parser.tables
                for header in table["headers"]
                if header.get("aria-sort") in {"ascending", "descending"}
            ]
            assert len(sortable) == 1
            assert sortable[0]["aria-sort"] == expected
            assert "href=" in response.text


def test_trakt_and_adult_json_views_exist_and_require_auth(tmp_path) -> None:
    wishlist = build_wishlist_db(tmp_path / "wishlist.db")
    trakt = build_trakt_db(tmp_path / "trakt.db")
    adult = build_adult_db(tmp_path / "adult" / "state.db")
    client = TestClient(create_app(_settings(wishlist, trakt, adult)))
    for url in ("/api/v1/trakt/items", "/api/v1/trakt/alerts", "/api/v1/videos/items"):
        response = client.get(url)
        assert response.status_code == 200
        assert set(response.json()) == {
            "items",
            "total",
            "page",
            "per_page",
            "sort",
            "facets",
            "source_status",
        }

    adult_filtered = client.get("/api/v1/videos/items?q=Video")
    assert adult_filtered.status_code == 200
    assert all("Video" in row["title"] for row in adult_filtered.json()["items"])
    exported = client.get("/trakt/items.csv", params={"q": "Example"})
    assert exported.status_code == 200
    assert exported.headers["content-disposition"] == 'attachment; filename="trakt-items.csv"'
    assert exported.headers["x-export-truncated"] == "false"

    authenticated_app = create_app(
        Settings(
            _env_file=None,
            wishlist_db_path=wishlist,
            trakt_db_path=trakt,
            adult_db_path=adult,
            auth_password_hash="$argon2id$v=19$m=65536,t=3,p=4$ZHVtbXk$ZHVtbXk",
            session_secret="MDEyMzQ1Njc4OWFiY2RlZjAxMjM0NTY3ODlhYmNkZWY=",
        )
    )
    protected = TestClient(authenticated_app)
    assert protected.get("/api/v1/trakt/items").status_code == 401
    assert protected.get("/trakt/items.csv").status_code == 401
    assert protected.get("/trakt", follow_redirects=False).status_code == 303


def test_source_gate_returns_structured_errors_for_api_and_exports(tmp_path) -> None:
    wishlist = build_wishlist_db(tmp_path / "wishlist.db")
    trakt = build_trakt_db(tmp_path / "trakt-broken.db", variant="broken")
    client = TestClient(create_app(_settings(wishlist, trakt)))
    for url in ("/api/v1/trakt/items", "/trakt/items.csv", "/trakt/items.json"):
        response = client.get(url)
        assert response.status_code == 503
        assert response.headers["content-type"].startswith("application/json")
        assert response.json()["error"]["status"] == "incompatible"
    adult = build_adult_db(tmp_path / "adult-broken" / "state.db", variant="broken")
    adult_client = TestClient(create_app(_settings(wishlist, None, adult)))
    for url in ("/api/v1/videos/items", "/videos/items.csv", "/videos/items.json"):
        response = adult_client.get(url)
        assert response.status_code == 503
        assert response.headers["content-type"].startswith("application/json")
        assert response.json()["error"]["status"] == "incompatible"


def test_adult_custom_slug_controls_api_csv_and_busy_error_routes(tmp_path, monkeypatch) -> None:
    wishlist = build_wishlist_db(tmp_path / "wishlist.db")
    adult = build_adult_db(tmp_path / "adult" / "state.db")
    app = create_app(_settings(wishlist, adult=adult, adult_tab_slug="catalog"))
    client = TestClient(app)
    assert client.get("/api/v1/catalog/items").status_code == 200
    assert client.get("/api/v1/adult/items").status_code == 404
    csv_response = client.get("/catalog/items.csv")
    assert 'filename="catalog-items.csv"' in csv_response.headers["content-disposition"]
    source = app.state.sources["adult"]

    def busy(*_args, **_kwargs):
        raise sqlite3.OperationalError("database is locked")

    monkeypatch.setattr(source, "read_cached", busy)
    response = client.get("/api/v1/catalog/items")
    assert response.status_code == 503
    assert response.json() == {
        "error": {
            "status": "busy",
            "reason": "Source busy, retrying shortly.",
            "retryable": True,
        }
    }


def test_invalid_filter_values_are_dropped_from_applied_and_match_html_notices(tmp_path) -> None:
    wishlist = build_wishlist_db(tmp_path / "wishlist.db")
    trakt = build_trakt_db(tmp_path / "trakt.db")
    client = TestClient(create_app(_settings(wishlist, trakt)))
    query = (
        "date_after=not-a-date&change_min=invalid&page=-1&per_page=999&direction=sideways&"
        "type=added&type=removed&platform=example_store&extra=secret"
    )
    api = client.get("/api/v1/wishlists/changes?" + query)
    html = client.get("/wishlists/changes?" + query)
    assert api.status_code == html.status_code == 200
    assert json.loads(api.headers["x-notices"]) == [
        "Invalid page value was ignored.",
        "Invalid per_page value was ignored.",
        "Invalid date_after date was ignored.",
        "Invalid change_min value was ignored.",
    ]
    assert "applied" not in api.json()
    for notice in json.loads(api.headers["x-notices"]):
        assert notice in html.text
    status_messages = _StatusMessages()
    status_messages.feed(html.text)
    assert status_messages.messages == json.loads(api.headers["x-notices"])


def test_export_json_decodes_only_normalized_list_fields() -> None:
    from storm_monitor_explorer.web.routes_api import _json_values

    assert _json_values('["=FORMULA", 2]') == ["=FORMULA", "2"]
    assert _json_values("not-json") == []
    assert _json_values('{"not": "a list"}') == []
    assert _json_values(None) == []


def test_preset_links_render_on_all_three_main_tabs(tmp_path) -> None:
    wishlist = build_wishlist_db(tmp_path / "wishlist.db")
    trakt = build_trakt_db(tmp_path / "trakt.db")
    adult = build_adult_db(tmp_path / "adult" / "state.db")
    preset_path = tmp_path / "saved.yaml"
    preset_path.write_text(
        "- tab: wishlists\n  name: Wishlist preset\n  query: {sort: name}\n"
        "- tab: trakt\n  name: Trakt preset\n  query: {sort: title}\n"
        "- tab: adult\n  name: Adult preset\n  query: {sort: title}\n",
        encoding="utf-8",
    )
    settings = _settings(wishlist, trakt, adult, saved_views_path=preset_path)
    client = TestClient(create_app(settings))
    for url, label in (
        ("/wishlists", "Wishlist preset"),
        ("/trakt", "Trakt preset"),
        ("/videos", "Adult preset"),
    ):
        assert label in client.get(url).text


def test_wishlist_lists_accepts_the_same_search_and_sort_on_html_api_and_export(tmp_path) -> None:
    wishlist = build_wishlist_db(tmp_path / "wishlist.db")
    client = TestClient(create_app(_settings(wishlist)))
    query = "q=example_store&sort=platform&dir=asc"
    html = client.get("/wishlists/lists?" + query)
    api = client.get("/api/v1/wishlists/lists?" + query)
    exported = client.get("/wishlists/lists.json?" + query)
    assert api.json()["total"] == 1
    assert [row["name"] for row in api.json()["items"]] == [
        row["name"] for row in exported.json()["items"]
    ]
    assert api.json()["items"][0]["name"] in html.text
    assert 'aria-sort="ascending"' in html.text


def test_list_view_api_and_export_routes_share_the_standard_rows_shape(tmp_path) -> None:
    wishlist = build_wishlist_db(tmp_path / "wishlist.db")
    trakt = build_trakt_db(tmp_path / "trakt.db")
    adult = build_adult_db(tmp_path / "adult" / "state.db")
    client = TestClient(create_app(_settings(wishlist, trakt, adult)))
    views = (
        ("wishlists", "items", "/wishlists"),
        ("wishlists", "changes", "/wishlists/changes"),
        ("wishlists", "lists", "/wishlists/lists"),
        ("trakt", "items", "/trakt"),
        ("trakt", "alerts", "/trakt/alerts"),
        ("adult", "items", "/videos"),
    )
    for tab, view, html_path in views:
        api_path = "/api/v1/videos/items" if tab == "adult" else f"/api/v1/{tab}/{view}"
        api = client.get(api_path)
        assert api.status_code == 200, (tab, view, api.text)
        payload = api.json()
        assert set(payload) == {
            "items",
            "total",
            "page",
            "per_page",
            "sort",
            "facets",
            "source_status",
        }
        export_base = "/videos/items" if tab == "adult" else f"/{tab}/{view}"
        for suffix in ("csv", "json"):
            exported = client.get(f"{export_base}.{suffix}")
            assert exported.status_code == 200, (tab, view, suffix, exported.text)
        assert client.get(html_path).status_code == 200


def test_timestamp_templates_render_in_configured_timezone(tmp_path) -> None:
    wishlist = build_wishlist_db(tmp_path / "wishlist.db")
    trakt = build_trakt_db(tmp_path / "trakt.db")
    adult = build_adult_db(tmp_path / "adult" / "state.db")
    client = TestClient(
        create_app(
            _settings(
                wishlist,
                trakt,
                adult,
                display_timezone="America/Los_Angeles",
            )
        )
    )
    paths = (
        "/wishlists",
        "/wishlists/changes",
        "/wishlists/lists",
        "/wishlists/item?platform=example_store&list=LIST0001&id=ITEM0001",
        "/trakt",
        "/trakt/alerts",
        "/videos",
        "/videos/detail?site=Example+Purchase&item_id=https%3A%2F%2Fexample.test%2Fvideo%2F3002-first-slug",
    )
    for path in paths:
        response = client.get(path)
        assert response.status_code == 200, path
        assert '<time datetime="' in response.text, path
    status = client.get("/status", headers={"Accept": "text/html"})
    assert status.status_code == 200
    assert '<time datetime="' in status.text


def test_trakt_api_facets_match_html_filter_options(tmp_path) -> None:
    wishlist = build_wishlist_db(tmp_path / "wishlist.db")
    trakt = build_trakt_db(tmp_path / "trakt.db")
    client = TestClient(create_app(_settings(wishlist, trakt)))
    for view, html_path in (("items", "/trakt"), ("alerts", "/trakt/alerts")):
        payload = client.get(f"/api/v1/trakt/{view}").json()
        html = client.get(html_path).text
        assert payload["facets"]["type"] == ["movie", "show"]
        assert payload["facets"]["quality"] == ["UHD", "HD", "SD"]
        for value in (*payload["facets"]["type"], *payload["facets"]["quality"]):
            assert f'value="{value}"' in html


def test_wishlist_list_facets_are_unfiltered(tmp_path) -> None:
    wishlist = build_wishlist_db(tmp_path / "wishlist.db")
    client = TestClient(create_app(_settings(wishlist)))
    payload = client.get("/api/v1/wishlists/lists?q=example_store").json()
    assert payload["facets"]["platform"] == ["example_registry", "example_store"]


def test_trakt_presets_use_the_trakt_query_validator_and_log_invalid_values(
    tmp_path, caplog
) -> None:
    from storm_monitor_explorer.web.presets import load_presets

    path = tmp_path / "trakt-presets.yaml"
    path.write_text(
        "- tab: trakt\n  name: Valid\n  query: {sort: title, dir: asc, per_page: 25}\n"
        "- tab: trakt\n  name: Invalid\n  query: {sort: nonsense}\n",
        encoding="utf-8",
    )
    presets = load_presets(path, "trakt")
    assert [preset["name"] for preset in presets] == ["Valid"]
    assert "invalid parameters" in caplog.text


def test_adult_preset_uses_configured_slug_root_and_escaped_name(tmp_path) -> None:
    from storm_monitor_explorer.web.presets import load_presets

    path = tmp_path / "saved.yaml"
    path.write_text(
        "- tab: adult\n  name: '<script>Example</script>'\n  query: {sort: title, dir: asc}\n",
        encoding="utf-8",
    )
    presets = load_presets(path, "adult", root_path="/prefix/", adult_slug="library")
    assert presets[0]["url"].startswith("/prefix/library?")
    assert "sort=title" in presets[0]["url"]


def test_presets_skip_empty_duplicate_and_invalid_parameter_entries(tmp_path, caplog) -> None:
    from storm_monitor_explorer.web.presets import load_presets

    path = tmp_path / "entries.yaml"
    path.write_text(
        "- tab: wishlists\n  name: Example\n  query: {sort: age}\n"
        "- tab: wishlists\n  name: example\n  query: {sort: name}\n"
        "- tab: wishlists\n  name: '  '\n  query: {}\n"
        "- tab: wishlists\n  name: Invalid filter\n  query: {per_page: 999}\n",
        encoding="utf-8",
    )
    presets = load_presets(path, "wishlists")
    assert [preset["name"] for preset in presets] == ["Example"]
    assert "duplicate name" in caplog.text
    assert "name must not be empty" in caplog.text
    assert "invalid parameters" in caplog.text


def test_malformed_preset_yaml_logs_and_returns_empty(tmp_path, caplog) -> None:
    from storm_monitor_explorer.web.presets import load_presets

    path = tmp_path / "broken.yaml"
    path.write_text("- tab: [broken\n", encoding="utf-8")
    assert load_presets(path, "wishlists") == []
    assert "Unable to load saved views" in caplog.text


def test_saved_presets_cache_parsed_yaml_until_file_identity_changes(tmp_path, monkeypatch) -> None:
    from pathlib import Path

    from storm_monitor_explorer.web import presets

    path = tmp_path / "views.yaml"
    path.write_text("- tab: wishlists\n  name: First\n  query: {}\n", encoding="utf-8")
    reads = 0
    original = Path.read_text

    def counted_read(self: Path, *args, **kwargs):
        nonlocal reads
        reads += 1
        return original(self, *args, **kwargs)

    monkeypatch.setattr(Path, "read_text", counted_read)
    assert presets.load_presets(path, "wishlists")[0]["name"] == "First"
    assert presets.load_presets(path, "wishlists")[0]["name"] == "First"
    assert reads == 1
    path.write_text("- tab: wishlists\n  name: Second\n  query: {}\n", encoding="utf-8")
    assert presets.load_presets(path, "wishlists")[0]["name"] == "Second"
    assert reads == 2


def test_screenshot_script_uses_neutral_page_paths_and_local_port() -> None:
    from scripts.make_screenshots import OUTPUTS, PAGE_OPTIONS, _port

    assert OUTPUTS == {
        "wishlists": "/wishlists",
        "trakt": "/trakt",
        "adult": "/videos",
        "status": "/status",
    }
    assert PAGE_OPTIONS == {"viewport": {"width": 1290, "height": 690}, "color_scheme": "dark"}
    assert 1 <= _port() <= 65535


def test_trakt_and_adult_table_sort_headers_are_keyboard_reachable(tmp_path) -> None:
    wishlist = build_wishlist_db(tmp_path / "wishlist.db")
    trakt = build_trakt_db(tmp_path / "trakt.db")
    adult = build_adult_db(tmp_path / "adult" / "state.db")
    client = TestClient(create_app(_settings(wishlist, trakt, adult)))
    trakt_html = client.get("/trakt").text
    adult_html = client.get("/videos").text
    assert 'href="/trakt?dir=asc&amp;sort=title' in trakt_html
    assert 'aria-sort="none"' in trakt_html
    assert 'href="/videos?sort=title"' in adult_html
    assert 'aria-sort="descending"' in adult_html


def _settings(
    wishlist,
    trakt=None,
    adult=None,
    **values: object,
) -> Settings:
    return Settings(
        _env_file=None,
        auth_mode="none",
        allow_unauthenticated=True,
        host="127.0.0.1",
        wishlist_db_path=wishlist,
        trakt_db_path=trakt,
        adult_db_path=adult,
        **values,
    )


def test_degraded_wishlist_notice_is_announced_as_status(tmp_path, monkeypatch) -> None:
    from dataclasses import replace

    wishlist = build_wishlist_db(tmp_path / "wishlist.db")
    app = create_app(_settings(wishlist))
    source = app.state.sources["wishlists"]
    original_status = source.status()
    monkeypatch.setattr(
        source,
        "status",
        lambda: replace(original_status, status="degraded", reason="fallback active"),
    )
    response = TestClient(app).get("/wishlists")
    assert response.status_code == 200
    assert 'class="notice" role="status"' in response.text


def test_wishlist_source_gate_handles_prefixed_and_disabled_routes(tmp_path) -> None:
    missing = tmp_path / "missing.sqlite3"
    app = create_app(_settings(missing, root_path="/monitor"))
    client = TestClient(app, root_path="/monitor")
    for path in ("/monitor/api/v1/wishlists/items", "/monitor/wishlists/items.json"):
        response = client.get(path)
        assert response.status_code == 503
        assert response.json()["error"]["status"] == "unavailable"

    trakt = build_trakt_db(tmp_path / "trakt.db")
    trakt_client = TestClient(create_app(_settings(None, trakt=trakt)))
    for path in (
        "/wishlists",
        "/api/v1/wishlists/items",
        "/wishlists/items.json",
        "/wishlistsX",
    ):
        assert trakt_client.get(path).status_code == 404


def test_list_export_does_not_repeat_clamped_last_page_after_startup_warmup(
    tmp_path, monkeypatch
) -> None:
    wishlist = build_wishlist_db(tmp_path / "wishlist.db")
    with sqlite3.connect(wishlist) as db:
        db.executemany(
            "INSERT INTO items (platform,wishlist_id,item_id,name,price_cents,currency,"
            "product_url,image_url,available,first_seen,last_seen) "
            "VALUES ('example_store',?,?,?,?, 'USD','','',1,'2026-01-01','2026-12-01')",
            [(f"LIST{n:04d}", f"ITEM{n:04d}", f"List {n:04d}", 100) for n in range(3, 30)],
        )
    app = create_app(_settings(wishlist, default_page_size=25, max_page_size=25))
    client = TestClient(app)
    source = app.state.sources["wishlists"]
    original_connect = source.reader._connect
    connections = []

    def counted_connect(*, immutable=False):
        connections.append(immutable)
        return original_connect(immutable=immutable)

    source.reader._connect = counted_connect
    monkeypatch.setattr(
        app.state.templates,
        "TemplateResponse",
        lambda *_args, **_kwargs: (_ for _ in ()).throw(AssertionError("HTML rendered in export")),
    )
    response = client.get("/wishlists/lists.json")
    assert response.status_code == 200
    payload = response.json()
    identities = [(row["platform"], row["identifier"]) for row in payload["items"]]
    assert len(connections) == 4  # Warmed map and status caches avoid four redundant opens.
    assert payload["total"] == payload["exported"] == 29
    assert len(identities) == len(set(identities)) == 29
    cached = app.state.sources["wishlists"].query_cache._values
    assert cached == {}  # Export pages bypass normal query-cache population.


def test_lifespan_warms_wishlist_maps_before_first_request(tmp_path) -> None:
    wishlist = build_wishlist_db(tmp_path / "wishlist.db")
    app = create_app(_settings(wishlist))
    source = app.state.sources["wishlists"]
    warmed_keys: list[str] = []
    original_read_cached = source.read_cached

    def recording_read_cached(key, operation):
        warmed_keys.append(key)
        return original_read_cached(key, operation)

    source.read_cached = recording_read_cached
    assert warmed_keys == []
    with TestClient(app):
        pass
    assert warmed_keys == [
        "wishlist-reference-map",
        "wishlist-age-map",
        "wishlist-sale-map:" + str(app.state.settings.wishlist_sale_lookback_days),
    ]
