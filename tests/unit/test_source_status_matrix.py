"""Configured-source route matrix using only synthetic schema fixtures."""

from __future__ import annotations

from itertools import combinations

import pytest
from fastapi.testclient import TestClient
from tests.fixtures.builders import build_adult_db, build_trakt_db, build_wishlist_db
from tests.unit.test_api_exports import _settings

from storm_monitor_explorer.app import create_app

SOURCE_ROUTES = (
    "/wishlists",
    "/wishlists/changes",
    "/wishlists/lists",
    "/wishlists/item?platform=example_store&list=LIST0001&id=ITEM0001",
    "/api/v1/wishlists/items",
    "/wishlists/items.csv",
    "/wishlists/items.json",
    "/trakt",
    "/trakt/alerts",
    "/videos",
    "/videos/detail?site=Example+Purchase&item_id=https%3A%2F%2Fexample.test%2Fvideo%2F3002-first-slug",
)


def _client(tmp_path, variants: dict[str, str] | None = None) -> TestClient:
    variants = variants or {}
    wishlist = build_wishlist_db(
        tmp_path / "wishlists.db", variant=variants.get("wishlists", "current")
    )
    trakt = build_trakt_db(tmp_path / "trakt.db", variant=variants.get("trakt", "current"))
    adult = build_adult_db(
        tmp_path / "adult" / "state.db", variant=variants.get("adult", "current")
    )
    return TestClient(create_app(_settings(wishlist, trakt, adult)))


@pytest.mark.parametrize(
    "source,variants",
    [
        ("wishlists", {"wishlists": variant})
        for variant in ("current", "legacy", "migrated", "broken")
    ]
    + [("trakt", {"trakt": variant}) for variant in ("current", "legacy", "migrated", "broken")]
    + [
        ("adult", {"adult": variant})
        for variant in ("current", "legacy", "pricing_partial", "broken")
    ],
)
def test_configured_source_routes_never_return_500_for_schema_fixtures(
    tmp_path, source: str, variants: dict[str, str]
) -> None:
    client = _client(tmp_path, variants)
    routes = (
        [route for route in SOURCE_ROUTES if route.startswith(("/wishlists", "/api/v1"))]
        if source == "wishlists"
        else (
            [route for route in SOURCE_ROUTES if route.startswith("/trakt")]
            if source == "trakt"
            else [route for route in SOURCE_ROUTES if route.startswith("/videos")]
        )
    )
    for route in routes:
        response = client.get(route)
        assert response.status_code != 500, (source, variants, route, response.text)


def test_missing_database_is_gated_for_all_source_backed_routes(tmp_path) -> None:
    settings = _settings(
        tmp_path / "missing-wishlist.db",
        tmp_path / "missing-trakt.db",
        tmp_path / "missing-adult" / "state.db",
    )
    client = TestClient(create_app(settings))
    for route in SOURCE_ROUTES:
        response = client.get(route)
        assert response.status_code == 503, (route, response.status_code, response.text)
        if route.startswith(("/api/v1", "/wishlists/items")):
            assert response.json()["error"]["status"] == "unavailable"
        else:
            assert "unavailable" in response.text.lower()


@pytest.mark.parametrize(
    "source,variant", [("wishlists", "broken"), ("trakt", "broken"), ("adult", "broken")]
)
def test_incompatible_source_uses_status_panel(tmp_path, source: str, variant: str) -> None:
    client = _client(tmp_path, {source: variant})
    route = {"wishlists": "/wishlists", "trakt": "/trakt", "adult": "/videos"}[source]
    response = client.get(route)
    assert response.status_code == 503
    assert "incompatible" in response.text.lower()


def test_legacy_wishlist_lists_and_csv_export_support_missing_optional_price_column(
    tmp_path,
) -> None:
    client = _client(tmp_path, {"wishlists": "legacy"})
    for route in ("/wishlists/lists", "/wishlists/items.csv"):
        assert client.get(route).status_code == 200


@pytest.mark.parametrize(
    "enabled",
    [
        combo
        for size in range(1, 4)
        for combo in combinations(("wishlists", "trakt", "adult"), size)
    ],
)
def test_home_nav_shows_exactly_the_configured_source_tabs(
    tmp_path, enabled: tuple[str, ...]
) -> None:
    paths = {
        "wishlists": tmp_path / "wishlists.db",
        "trakt": tmp_path / "trakt.db",
        "adult": tmp_path / "adult" / "state.db",
    }
    if "wishlists" in enabled:
        build_wishlist_db(paths["wishlists"])
    if "trakt" in enabled:
        build_trakt_db(paths["trakt"])
    if "adult" in enabled:
        build_adult_db(paths["adult"])
    client = TestClient(
        create_app(
            _settings(
                paths["wishlists"] if "wishlists" in enabled else None,
                paths["trakt"] if "trakt" in enabled else None,
                paths["adult"] if "adult" in enabled else None,
            )
        )
    )
    nav = client.get("/").text.split('<nav aria-label="Sources">', 1)[1].split("</nav>", 1)[0]
    assert ("Wishlists" in nav) is ("wishlists" in enabled)
    assert ("Trakt" in nav) is ("trakt" in enabled)
    assert ("Videos" in nav) is ("adult" in enabled)
