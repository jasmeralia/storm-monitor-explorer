"""External links open in a new tab; internal links keep the current tab."""

from __future__ import annotations

from html.parser import HTMLParser

from fastapi.testclient import TestClient
from tests.fixtures.builders import build_adult_db, build_trakt_db, build_wishlist_db

from storm_monitor_explorer.app import create_app
from storm_monitor_explorer.config import Settings

EXTERNAL_PREFIXES = ("http://", "https://")
PAGES = [
    ("/wishlists", {}),
    ("/wishlists/lists", {}),
    ("/wishlists/item?platform=example_store&list=LIST0001&id=ITEM0001", {}),
    ("/wishlists/item?platform=example_store&list=LIST0001&id=ITEM0001", {"HX-Request": "true"}),
    ("/trakt", {}),
    ("/videos", {}),
]


class _AnchorParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.anchors: list[dict[str, str]] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "a":
            self.anchors.append({name: value or "" for name, value in attrs})


def _anchors(html: str) -> list[dict[str, str]]:
    parser = _AnchorParser()
    parser.feed(html)
    return parser.anchors


def _is_external(anchor: dict[str, str]) -> bool:
    return anchor.get("href", "").startswith(EXTERNAL_PREFIXES)


def _client(tmp_path) -> TestClient:
    wishlist = build_wishlist_db(tmp_path / "wishlists.db")
    trakt = build_trakt_db(tmp_path / "trakt.db")
    adult = build_adult_db(tmp_path / "adult" / "state.db")
    settings = Settings(
        _env_file=None,
        auth_mode="none",
        allow_unauthenticated=True,
        host="127.0.0.1",
        wishlist_db_path=str(wishlist),
        trakt_db_path=str(trakt),
        adult_db_path=str(adult),
    )
    return TestClient(create_app(settings))


def test_external_links_open_in_a_new_tab_with_noopener(tmp_path) -> None:
    client = _client(tmp_path)
    for url, headers in PAGES:
        response = client.get(url, headers=headers)
        assert response.status_code == 200, url
        external = [anchor for anchor in _anchors(response.text) if _is_external(anchor)]
        assert external, f"no external links found on {url}"
        for anchor in external:
            assert anchor.get("target") == "_blank", (url, anchor["href"])
            rel = anchor.get("rel", "").split()
            assert "noopener" in rel and "noreferrer" in rel, (url, anchor["href"])


def test_internal_links_keep_the_current_tab(tmp_path) -> None:
    client = _client(tmp_path)
    for url, headers in PAGES:
        response = client.get(url, headers=headers)
        for anchor in _anchors(response.text):
            href = anchor.get("href", "")
            if href and not _is_external(anchor):
                assert "target" not in anchor, (url, href)
