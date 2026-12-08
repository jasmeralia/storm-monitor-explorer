"""Cross-format list-view equivalence over synthetic schemas."""

from __future__ import annotations

import csv
import io
import json
import sqlite3
from html.parser import HTMLParser

import pytest
from fastapi.testclient import TestClient
from tests.fixtures.builders import build_adult_db, build_trakt_db, build_wishlist_db
from tests.unit.test_api_exports import _settings

from storm_monitor_explorer.app import create_app


class _BodyRows(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.rows: list[list[str]] = []
        self._in_body = False
        self._in_row = False
        self._in_cell = False
        self._cell: list[str] = []
        self._row: list[str] = []
        self._skip_row = False

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "tbody":
            self._in_body = True
        elif tag == "tr" and self._in_body:
            row_classes = dict(attrs).get("class", "").split()
            self._skip_row = bool({"wishlist-detail-row", "adult-detail-row"} & set(row_classes))
            self._in_row = True
            self._row = []
        elif tag in {"td", "th"} and self._in_row:
            self._in_cell = True
            self._cell = []

    def handle_endtag(self, tag: str) -> None:
        if tag in {"td", "th"} and self._in_cell:
            self._row.append(" ".join("".join(self._cell).split()))
            self._in_cell = False
        elif tag == "tr" and self._in_row:
            if not self._skip_row and not (len(self._row) == 1 and self._row[0].startswith("No ")):
                self.rows.append(self._row)
            self._in_row = False
        elif tag == "tbody":
            self._in_body = False

    def handle_data(self, data: str) -> None:
        if self._in_cell:
            self._cell.append(data)


VIEWS = (
    ("wishlists", "items", "/wishlists", "name", "q=Item+0001&sort=name&dir=asc"),
    (
        "wishlists",
        "changes",
        "/wishlists/changes",
        "name",
        "q=Item+0001&direction=down&sort=name&dir=asc",
    ),
    (
        "wishlists",
        "lists",
        "/wishlists/lists",
        "name",
        "q=example_store&sort=platform&dir=asc",
    ),
    ("trakt", "items", "/trakt", "title", "q=Title+0001&sort=title&dir=asc"),
    (
        "trakt",
        "alerts",
        "/trakt/alerts",
        "title",
        "q=Title+0001&discount_min=0&sort=title&dir=asc",
    ),
    ("adult", "items", "/videos", "title", "q=Video+0001&sort=title&dir=asc"),
)


@pytest.mark.parametrize("schema_mode", ["ok", "degraded"])
@pytest.mark.parametrize("tab,view,html_path,key,filter_query", VIEWS)
def test_html_api_and_exports_keep_rows_in_the_same_order(
    tmp_path, schema_mode: str, tab: str, view: str, html_path: str, key: str, filter_query: str
) -> None:
    wishlist_variant = "current" if schema_mode == "ok" else "migrated"
    trakt_variant = "current" if schema_mode == "ok" else "migrated"
    adult_variant = "current" if schema_mode == "ok" else "pricing_partial"
    wishlist = build_wishlist_db(tmp_path / "wishlist.db", variant=wishlist_variant)
    trakt = build_trakt_db(tmp_path / "trakt.db", variant=trakt_variant)
    adult = build_adult_db(tmp_path / "adult" / "state.db", variant=adult_variant)
    client = TestClient(create_app(_settings(wishlist, trakt, adult)))
    export_base = "/videos/items" if tab == "adult" else f"/{tab}/{view}"
    for query in ("", filter_query, "page=2&per_page=25"):
        suffix = f"?{query}" if query else ""
        html = client.get(html_path + suffix)
        api_path = "/api/v1/videos/items" if tab == "adult" else f"/api/v1/{tab}/{view}"
        api = client.get(f"{api_path}{suffix}")
        assert html.status_code == api.status_code == 200
        api_names = [str(row[key]) for row in api.json()["items"]]
        parser = _BodyRows()
        parser.feed(html.text)
        assert len(parser.rows) == len(api_names)
        for name, cells in zip(api_names, parser.rows, strict=True):
            assert any(name in cell for cell in cells)

        exported = client.get(f"{export_base}.json?{query}" if query else f"{export_base}.json")
        exported_csv = client.get(f"{export_base}.csv?{query}" if query else f"{export_base}.csv")
        assert exported.status_code == exported_csv.status_code == 200
        json_names = [str(row[key]) for row in exported.json()["items"]]
        csv_rows = list(csv.DictReader(io.StringIO(exported_csv.text)))
        csv_names = [row[key] for row in csv_rows]
        assert csv_names == json_names
        if not query.startswith("page=2"):
            assert api_names == json_names


@pytest.mark.parametrize(
    "tab,view,html_path,export_base",
    [
        ("wishlists", "items", "/wishlists", "/wishlists/items"),
        ("wishlists", "changes", "/wishlists/changes", "/wishlists/changes"),
        ("wishlists", "lists", "/wishlists/lists", "/wishlists/lists"),
        ("trakt", "items", "/trakt", "/trakt/items"),
        ("trakt", "alerts", "/trakt/alerts", "/trakt/alerts"),
        ("adult", "items", "/videos", "/videos/items"),
    ],
)
def test_invalid_sort_notices_match_html_api_and_exports(
    tmp_path, tab: str, view: str, html_path: str, export_base: str
) -> None:
    wishlist = build_wishlist_db(tmp_path / "wishlist.db")
    trakt = build_trakt_db(tmp_path / "trakt.db")
    adult = build_adult_db(tmp_path / "adult" / "state.db")
    client = TestClient(create_app(_settings(wishlist, trakt, adult)))
    query = "sort=invalid-sort&dir=sideways"
    html = client.get(f"{html_path}?{query}")
    api_path = "/api/v1/videos/items" if tab == "adult" else f"/api/v1/{tab}/{view}"
    api = client.get(f"{api_path}?{query}")
    exported = client.get(f"{export_base}.json?{query}")
    assert html.status_code == api.status_code == exported.status_code == 200
    assert json.loads(api.headers["x-notices"]) == json.loads(exported.headers["x-notices"])
    assert all(notice in html.text for notice in json.loads(api.headers["x-notices"]))


def test_default_page_one_and_two_are_disjoint_and_cover_every_list_view(tmp_path) -> None:
    wishlist = build_wishlist_db(tmp_path / "wishlist.db")
    trakt = build_trakt_db(tmp_path / "trakt.db")
    adult = build_adult_db(tmp_path / "adult" / "state.db")
    with sqlite3.connect(wishlist) as db:
        db.execute("DELETE FROM items")
        db.execute("DELETE FROM events")
        for index in range(51):
            db.execute(
                "INSERT INTO events (ts,platform,wishlist_id,event_type,item_id,name) "
                "VALUES ('2026-01-01','synthetic','LIST0001','added',?,?)",
                (f"EVENT{index:03d}", f"Page event {index:03d}"),
            )
            db.execute(
                "INSERT INTO items (platform,wishlist_id,item_id,name,first_seen,last_seen) "
                "VALUES ('synthetic',?,?,?,?,'2026-12-01')",
                (
                    f"LIST{index:03d}",
                    f"LISTITEM{index:03d}",
                    f"Page item {index:03d}",
                    "2026-01-01",
                ),
            )
    with sqlite3.connect(trakt) as db:
        db.execute("DELETE FROM watchlist_items")
        db.execute("DELETE FROM notification_log")
        for index in range(51):
            db.execute(
                "INSERT INTO watchlist_items "
                "(trakt_id,media_type,title,first_seen_at,last_seen_at) "
                "VALUES (?,'movie',?,'2026-01-01','2026-12-01')",
                (8000 + index, f"Page title {index:03d}"),
            )
            db.execute(
                "INSERT INTO notification_log "
                "(trakt_id,media_type,quality,notified_at,price,original_price) "
                "VALUES (?,'movie','HD','2026-01-01',10,20)",
                (8000 + index,),
            )
    with sqlite3.connect(adult) as db:
        db.execute("DELETE FROM seen_items")
        for index in range(51):
            db.execute(
                "INSERT INTO seen_items (site_name,item_id,title,url,first_seen_at,video_id) "
                "VALUES ('Synthetic Site',?,?,?,'2026-01-01',?)",
                (
                    f"https://example.test/{index:03d}",
                    f"Page video {index:03d}",
                    f"https://example.test/{index:03d}",
                    f"PAGE{index:03d}",
                ),
            )
    client = TestClient(create_app(_settings(wishlist, trakt, adult)))
    views = (
        ("/api/v1/wishlists/items", "item_id"),
        ("/api/v1/wishlists/changes", ("ts", "item_id", "event_type")),
        ("/api/v1/wishlists/lists", "identifier"),
        ("/api/v1/trakt/items", "trakt_id"),
        ("/api/v1/trakt/alerts", ("notified_at", "trakt_id", "quality")),
        ("/api/v1/videos/items", "item_id"),
    )
    for endpoint, identity_fields in views:
        first = client.get(endpoint + "?page=1").json()
        second = client.get(endpoint + "?page=2").json()
        fields = (identity_fields,) if isinstance(identity_fields, str) else identity_fields
        first_ids = {tuple(row[field] for field in fields) for row in first["items"]}
        second_ids = {tuple(row[field] for field in fields) for row in second["items"]}
        assert len(first_ids) == 50, endpoint
        assert first_ids.isdisjoint(second_ids), endpoint
        assert len(first_ids | second_ids) == first["total"], endpoint
