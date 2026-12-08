"""Hot rollback journals are classified without changing their files."""

from __future__ import annotations

import hashlib
import subprocess
import sys

from fastapi.testclient import TestClient
from tests.fixtures.builders import build_wishlist_db

from storm_monitor_explorer.app import create_app
from storm_monitor_explorer.config import Settings


def test_hot_journal_is_degraded_and_read_path_never_returns_500(tmp_path) -> None:
    database_path = build_wishlist_db(tmp_path / "synthetic-wishlist.db")
    crash_writer = (
        "import os, sqlite3, sys; "
        "db=sqlite3.connect(sys.argv[1]); "
        "db.execute('PRAGMA journal_mode=DELETE'); "
        "db.execute('PRAGMA cache_size=1'); "
        "db.execute('BEGIN EXCLUSIVE'); "
        "db.execute(\"UPDATE items SET name=printf('%.*c', 1000000, 'x')\"); "
        "os._exit(0)"
    )
    subprocess.run([sys.executable, "-c", crash_writer, str(database_path)], check=True)
    journal_path = database_path.with_name(database_path.name + "-journal")
    assert journal_path.is_file()
    journal_before = journal_path.read_bytes()
    assert journal_before.startswith(bytes.fromhex("d9d505f920a163d7"))
    database_before = hashlib.sha256(database_path.read_bytes()).digest()

    settings = Settings(
        _env_file=None,
        auth_mode="none",
        allow_unauthenticated=True,
        host="127.0.0.1",
        wishlist_db_path=str(database_path),
    )
    client = TestClient(create_app(settings), raise_server_exceptions=False)
    readiness = client.get("/api/v1/status")
    assert readiness.json()["sources"]["wishlists"]["status"] == "degraded"
    html_status = client.get("/status")
    assert "degraded" in html_status.text
    items = client.get("/wishlists")
    assert items.status_code == 503
    assert journal_path.read_bytes() == journal_before
    assert hashlib.sha256(database_path.read_bytes()).digest() == database_before
