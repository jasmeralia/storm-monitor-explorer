"""Adult scan timestamps: detail display and JSON item fields."""

from __future__ import annotations

from fastapi.testclient import TestClient
from tests.fixtures.builders import build_adult_db, build_wishlist_db

from storm_monitor_explorer.app import create_app
from storm_monitor_explorer.config import Settings

SUBSCRIPTION_ID = "https%3A%2F%2Fexample.test%2Fvideos%2Fsubscription-0001"
PURCHASE_ID = "https%3A%2F%2Fexample.test%2Fvideo%2F3002-first-slug"


def _client(tmp_path, adult_path) -> TestClient:
    wishlist = build_wishlist_db(tmp_path / "wishlist.db")
    settings = Settings(
        _env_file=None,
        auth_mode="none",
        allow_unauthenticated=True,
        host="127.0.0.1",
        wishlist_db_path=wishlist,
        adult_db_path=adult_path,
    )
    return TestClient(create_app(settings))


def test_adult_detail_shows_last_scan_for_subscription_rows_only(tmp_path) -> None:
    adult = build_adult_db(tmp_path / "adult" / "monitor.db")
    client = _client(tmp_path, adult)
    subscription = client.get(
        f"/videos/detail?site=Example+Subscription&item_id={SUBSCRIPTION_ID}",
        headers={"HX-Request": "true"},
    )
    assert subscription.status_code == 200
    assert "Last scanned" in subscription.text
    assert 'datetime="2026-12-07 00:00:00"' in subscription.text
    purchase = client.get(
        f"/videos/detail?site=Example+Purchase&item_id={PURCHASE_ID}",
        headers={"HX-Request": "true"},
    )
    assert purchase.status_code == 200
    assert "Last scanned" not in purchase.text


def test_adult_items_api_exposes_last_scanned_at_when_column_exists(tmp_path) -> None:
    adult = build_adult_db(tmp_path / "adult" / "monitor.db")
    items = _client(tmp_path, adult).get("/api/v1/videos/items").json()["items"]
    by_id = {row["item_id"]: row for row in items}
    subscription = by_id["https://example.test/videos/subscription-0001"]
    assert subscription["last_scanned_at"] == "2026-12-07 00:00:00"
    assert by_id["https://example.test/video/3002-first-slug"]["last_scanned_at"] is None


def test_adult_views_without_scan_timestamps_omit_last_scanned(tmp_path) -> None:
    adult = build_adult_db(tmp_path / "adult" / "monitor.db", variant="v3")
    client = _client(tmp_path, adult)
    detail = client.get(
        f"/videos/detail?site=Example+Subscription&item_id={SUBSCRIPTION_ID}",
        headers={"HX-Request": "true"},
    )
    assert detail.status_code == 200
    assert "Last scanned" not in detail.text
    items = client.get("/api/v1/videos/items").json()["items"]
    assert items
    assert all(row.get("last_scanned_at") is None for row in items)
