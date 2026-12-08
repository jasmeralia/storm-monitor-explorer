"""Theme markup and sign-in stylesheet regressions."""

from __future__ import annotations

import re
from html.parser import HTMLParser

from argon2 import PasswordHasher
from fastapi.testclient import TestClient
from tests.fixtures.builders import build_wishlist_db

from storm_monitor_explorer.app import create_app
from storm_monitor_explorer.config import Settings


class _InlineCodeParser(HTMLParser):
    def __init__(self) -> None:
        super().__init__()
        self.violations: list[str] = []

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        attributes = dict(attrs)
        if tag == "style":
            self.violations.append("style element")
        if tag == "script" and "src" not in attributes:
            self.violations.append("inline script")
        for name in attributes:
            if name.lower() == "style":
                self.violations.append("style attribute")
            if name.lower().startswith("on"):
                self.violations.append(f"event handler {name}")


def _client(tmp_path) -> TestClient:
    wishlist = build_wishlist_db(tmp_path / "synthetic-wishlist.db")
    settings = Settings(
        _env_file=None,
        auth_mode="password",
        auth_username="synthetic-user",
        auth_password_hash=PasswordHasher(time_cost=1, memory_cost=8, parallelism=1).hash(
            "synthetic-password"
        ),
        session_secret="c3ludGhldGljLXNlc3Npb24tc2VjcmV0LWZvci10ZXN0cw==",
        wishlist_db_path=str(wishlist),
        cookie_secure=False,
        host="127.0.0.1",
    )
    return TestClient(create_app(settings))


def _signed_in_client(tmp_path) -> TestClient:
    client = _client(tmp_path)
    login = client.get("/login")
    token = re.search(r'name="csrf_token" value="([^"]+)"', login.text)
    assert token is not None
    response = client.post(
        "/login",
        data={
            "csrf_token": token.group(1),
            "username": "synthetic-user",
            "password": "synthetic-password",
            "next": "/",
        },
        follow_redirects=False,
    )
    assert response.status_code == 303
    return client


def test_main_pages_contain_no_inline_styles_scripts_or_event_handlers(tmp_path) -> None:
    client = _signed_in_client(tmp_path)

    for path in ("/", "/status", "/account"):
        response = client.get(path)
        assert response.status_code == 200
        parser = _InlineCodeParser()
        parser.feed(response.text)
        assert parser.violations == [], (path, parser.violations)

    login = client.get("/login")
    parser = _InlineCodeParser()
    parser.feed(login.text)
    assert parser.violations == []


def test_login_stylesheet_precedes_form_and_is_served(tmp_path) -> None:
    client = _client(tmp_path)
    login = client.get("/login")
    stylesheet = re.search(r'<link rel="stylesheet" href="([^"]+)"', login.text)
    form = login.text.find("<form")

    assert stylesheet is not None
    assert form >= 0
    assert login.text.index(stylesheet.group(0)) < form
    stylesheet_response = client.get(stylesheet.group(1))
    assert stylesheet_response.status_code == 200
    assert "text/css" in stylesheet_response.headers["content-type"]


def test_served_app_javascript_has_drawer_close_handler(tmp_path) -> None:
    response = _client(tmp_path).get("/static/js/app.js")
    assert response.status_code == 200
    assert "data-close-detail" in response.text
