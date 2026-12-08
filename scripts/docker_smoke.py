"""Verify password sign-in, readiness, and a known synthetic row in the CI container."""

from __future__ import annotations

import http.cookiejar
import json
import os
from html.parser import HTMLParser
from urllib.error import HTTPError
from urllib.parse import urlencode
from urllib.request import HTTPCookieProcessor, build_opener


class CsrfParser(HTMLParser):
    """Read the login form's hidden CSRF field."""

    def __init__(self) -> None:
        super().__init__()
        self.token = ""

    def handle_starttag(self, tag: str, attrs: list[tuple[str, str | None]]) -> None:
        if tag == "input":
            values = dict(attrs)
            if values.get("name") == "csrf_token":
                self.token = values.get("value") or ""


def main() -> None:
    """Authenticate to the local smoke container and verify protected data routes."""
    base_url = os.environ.get("SMOKE_BASE_URL", "http://127.0.0.1:8080")
    password = os.environ["SMOKE_PASSWORD"]
    cookies = http.cookiejar.CookieJar()
    client = build_opener(HTTPCookieProcessor(cookies))
    login_page = client.open(f"{base_url}/login", timeout=5).read().decode()
    parser = CsrfParser()
    parser.feed(login_page)
    if not parser.token:
        raise RuntimeError("login form did not include a CSRF token")
    response = client.open(
        f"{base_url}/login",
        data=urlencode(
            {
                "username": "admin",
                "password": password,
                "csrf_token": parser.token,
                "next": "/",
            }
        ).encode(),
        timeout=5,
    )
    if response.status != 200 or not any(cookie.name == "session" for cookie in cookies):
        raise RuntimeError("password sign-in did not establish a session")
    try:
        readiness = client.open(f"{base_url}/status", timeout=5).read().decode()
    except HTTPError as error:
        body = error.read().decode()
        raise RuntimeError(f"authenticated readiness returned {error.code}: {body}") from error
    source_state = json.loads(readiness).get("sources", {}).get("wishlists", {}).get("status")
    if source_state not in {"ok", "ok_unrecognized"}:
        raise RuntimeError(
            f"authenticated readiness did not report the fixture as ready: {readiness}"
        )
    try:
        payload = (
            client.open(f"{base_url}/api/v1/wishlists/items?q=Item+0001", timeout=5).read().decode()
        )
    except HTTPError as error:
        raise RuntimeError(f"authenticated wishlist API returned {error.code}") from error
    rows = json.loads(payload).get("items", [])
    if not any(row.get("item_id") == "ITEM0001" for row in rows):
        raise RuntimeError("known synthetic wishlist row was not returned")


if __name__ == "__main__":
    main()
