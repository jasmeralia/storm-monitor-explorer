"""Sorting URLs and headers stay aligned with each tab's natural directions."""

from __future__ import annotations

import re
from html import unescape
from urllib.parse import parse_qs, urlsplit

import pytest
from fastapi.testclient import TestClient
from tests.fixtures.builders import build_trakt_db, build_wishlist_db

from storm_monitor_explorer.app import create_app
from storm_monitor_explorer.config import Settings
from storm_monitor_explorer.web.params import parse_wishlist_state
from storm_monitor_explorer.web.presets import parse_trakt_state


def _client(tmp_path) -> TestClient:
    wishlist = build_wishlist_db(tmp_path / "wishlists.db")
    trakt = build_trakt_db(tmp_path / "trakt.db")
    settings = Settings(
        _env_file=None,
        auth_mode="none",
        allow_unauthenticated=True,
        host="127.0.0.1",
        wishlist_db_path=str(wishlist),
        trakt_db_path=str(trakt),
    )
    return TestClient(create_app(settings))


LABELS = {
    "wishlists": {
        "name": "Name",
        "wishlist": "Wishlist",
        "platform": "Platform",
        "format": "Format / size",
        "price": "Price",
        "reference": "Reference",
        "discount": "Discount %",
        "available": "Available",
        "age": "On list for",
        "last_seen": "Last seen",
    },
    "trakt": {
        "title": "Title",
        "year": "Year",
        "type": "Type",
        "quality": "Quality",
        "price": "Price",
        "reference": "Pre-drop price",
        "discount": "Discount %",
        "age": "On watchlist for",
        "last_seen": "Last observed",
    },
}


def _sort_link(html: str, tab: str, key: str) -> str:
    label = re.escape(LABELS[tab][key])
    match = re.search(rf'<a href="([^"]*)"[^>]*>{label}</a>', html)
    assert match is not None, f"missing sort link for {key}"
    return unescape(match.group(1))


def _direction(url: str, tab: str) -> str:
    query = parse_qs(urlsplit(url).query)
    if tab == "trakt":
        return parse_trakt_state(query).direction
    return parse_wishlist_state(query).direction


CASES = [
    ("wishlists", "/wishlists", "name", "asc"),
    ("wishlists", "/wishlists", "wishlist", "asc"),
    ("wishlists", "/wishlists", "platform", "asc"),
    ("wishlists", "/wishlists", "format", "asc"),
    ("wishlists", "/wishlists", "price", "desc"),
    ("wishlists", "/wishlists", "reference", "desc"),
    ("wishlists", "/wishlists", "discount", "desc"),
    ("wishlists", "/wishlists", "available", "asc"),
    ("wishlists", "/wishlists", "age", "desc"),
    ("wishlists", "/wishlists", "last_seen", "desc"),
    ("trakt", "/trakt", "title", "asc"),
    ("trakt", "/trakt", "year", "desc"),
    ("trakt", "/trakt", "type", "asc"),
    ("trakt", "/trakt", "quality", "asc"),
    ("trakt", "/trakt", "price", "desc"),
    ("trakt", "/trakt", "reference", "desc"),
    ("trakt", "/trakt", "discount", "desc"),
    ("trakt", "/trakt", "age", "desc"),
    ("trakt", "/trakt", "last_seen", "desc"),
]


@pytest.mark.parametrize("tab,path,key,natural", CASES)
def test_sort_header_round_trips_directions_and_aria_sort(
    tmp_path, tab: str, path: str, key: str, natural: str
) -> None:
    client = _client(tmp_path)
    default_url = f"{path}?sort={key}"
    assert _direction(default_url, tab) == natural

    other = (
        "type"
        if tab == "trakt" and key == "title"
        else "title"
        if tab == "trakt"
        else "platform"
        if key == "name"
        else "name"
    )
    first = client.get(f"{path}?sort={other}")
    first_url = _sort_link(first.text, tab, key)
    assert _direction(first_url, tab) == natural
    first_page = client.get(first_url)
    first_aria = "ascending" if natural == "asc" else "descending"
    assert re.search(
        rf'<th[^>]*aria-sort="{first_aria}"[^>]*>\s*<a[^>]*>{re.escape(LABELS[tab][key])}',
        first_page.text,
    )

    second_url = _sort_link(first_page.text, tab, key)
    assert second_url != first_url
    opposite = "desc" if natural == "asc" else "asc"
    assert _direction(second_url, tab) == opposite
    second_page = client.get(second_url)
    second_aria = "ascending" if opposite == "asc" else "descending"
    assert re.search(
        rf'<th[^>]*aria-sort="{second_aria}"[^>]*>\s*<a[^>]*>{re.escape(LABELS[tab][key])}',
        second_page.text,
    )
