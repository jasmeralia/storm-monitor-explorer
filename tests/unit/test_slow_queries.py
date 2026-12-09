"""Slow-query logging through the configured read-only source registry."""

from __future__ import annotations

import json
import logging
import sqlite3
import time
from contextlib import closing
from itertools import count

import pytest
from pydantic import ValidationError
from tests.fixtures.builders import build_wishlist_db

from storm_monitor_explorer.config import Settings
from storm_monitor_explorer.db.connection import ReadOnlyDatabase
from storm_monitor_explorer.db.schema import inspect_schema
from storm_monitor_explorer.db.slow_queries import SlowQueryConnection
from storm_monitor_explorer.logging import JsonFormatter
from storm_monitor_explorer.sources.registry import build_registry


@pytest.fixture
def settings(tmp_path, monkeypatch) -> Settings:
    monkeypatch.delenv("SLOW_QUERY_MS", raising=False)
    return Settings(
        _env_file=None,
        auth_mode="none",
        allow_unauthenticated=True,
        host="127.0.0.1",
        wishlist_db_path=build_wishlist_db(tmp_path / "synthetic-monitor.db"),
    )


def slow_query_records(caplog) -> list[logging.LogRecord]:
    return [
        record for record in caplog.records if record.getMessage().startswith("slow SQLite query:")
    ]


def test_reader_rejects_negative_slow_query_threshold(tmp_path) -> None:
    with pytest.raises(ValueError, match="slow_query_ms"):
        ReadOnlyDatabase(tmp_path / "synthetic.db", slow_query_ms=-1)


def test_slow_query_connection_defaults_and_caps_normalized_sql(monkeypatch, caplog) -> None:
    ticks = count(step=500_000_000)
    monkeypatch.setattr(time, "perf_counter_ns", lambda: next(ticks))
    caplog.set_level(logging.WARNING)
    comment = "é" * 1500
    with closing(sqlite3.connect(":memory:", factory=SlowQueryConnection)) as database:
        cursor = database.execute(f"SELECT  ?\n /* {comment} */", ("synthetic value",))
        assert cursor.fetchone() == ("synthetic value",)

    (record,) = slow_query_records(caplog)
    template = record.getMessage().removeprefix("slow SQLite query: ")
    assert template.startswith("SELECT ? /* ")
    assert template.endswith("...")
    assert 2046 <= len(template.encode("utf-8")) <= 2048
    assert record.duration_ms == 500
    assert record.source == "unknown"
    assert "synthetic value" not in caplog.text


def test_slow_query_threshold_reads_defaults_dotenv_and_environment(
    settings, tmp_path, monkeypatch
) -> None:
    assert settings.slow_query_ms == 500
    env_file = tmp_path / "synthetic.env"
    env_file.write_text("SLOW_QUERY_MS=125\n", encoding="utf-8")
    values = settings.model_dump(exclude={"slow_query_ms"})
    assert Settings(_env_file=env_file, **values).slow_query_ms == 125
    monkeypatch.setenv("SLOW_QUERY_MS", "0")
    assert Settings(_env_file=env_file, **values).slow_query_ms == 0
    monkeypatch.setenv("SLOW_QUERY_MS", "-1")
    with pytest.raises(ValidationError, match="slow_query_ms"):
        Settings(_env_file=env_file, **values)


@pytest.mark.parametrize("fetch", ["fetchone", "fetchmany", "fetchall", "iteration"])
def test_slow_query_accumulates_execution_and_fetch_time_without_logging_values(
    settings, monkeypatch, caplog, fetch
) -> None:
    elapsed_ns = 0
    costs_ms = iter((200, 300, 250))
    monkeypatch.setattr(time, "perf_counter_ns", lambda: elapsed_ns)
    caplog.set_level(logging.WARNING)
    source = build_registry(settings)["wishlists"]
    sql = "SELECT tick(:value) AS label UNION ALL SELECT tick(:value) UNION ALL SELECT tick(:value)"
    private_value = "synthetic bound value"

    def tick(value):
        nonlocal elapsed_ns
        elapsed_ns += next(costs_ms) * 1_000_000
        return value

    def read(database):
        nonlocal elapsed_ns
        database.create_function("tick", 1, tick)
        if fetch == "fetchmany":
            cursor = database.cursor()
            cursor.execute(sql, {"value": private_value})
        else:
            cursor = database.execute(sql, {"value": private_value})
        assert not slow_query_records(caplog)
        elapsed_ns += 3_000_000_000
        if fetch == "fetchone":
            rows = [cursor.fetchone()]
        elif fetch == "fetchmany":
            cursor.arraysize = 2
            rows = cursor.fetchmany()
        elif fetch == "fetchall":
            rows = cursor.fetchall()
        else:
            rows = [next(cursor)]
        assert len(slow_query_records(caplog)) == 1
        return [*rows, *cursor.fetchall()]

    rows, degraded = source.read_uncached(read)
    assert not degraded
    assert [row["label"] for row in rows] == [private_value] * 3
    (record,) = slow_query_records(caplog)
    payload = json.loads(JsonFormatter().format(record))
    assert payload["level"] == "warning"
    assert payload["source"] == "wishlists"
    assert payload["duration_ms"] == (750 if fetch in {"fetchmany", "fetchall"} else 500)
    assert payload["message"] == f"slow SQLite query: {sql}"
    assert private_value not in caplog.text
    assert str(settings.wishlist_db_path) not in caplog.text
    assert settings.wishlist_db_path.name not in caplog.text


@pytest.mark.parametrize(("threshold_ms", "cost_ms"), [(500, 499), (0, 600)])
def test_fast_and_disabled_queries_do_not_log(
    settings, monkeypatch, caplog, threshold_ms, cost_ms
) -> None:
    elapsed_ns = 0
    monkeypatch.setattr(time, "perf_counter_ns", lambda: elapsed_ns)
    caplog.set_level(logging.WARNING)
    source = build_registry(settings.model_copy(update={"slow_query_ms": threshold_ms}))[
        "wishlists"
    ]

    def tick():
        nonlocal elapsed_ns
        elapsed_ns += cost_ms * 1_000_000
        return 1

    def read(database):
        database.create_function("tick", 0, tick)
        return database.execute("SELECT tick()").fetchone()[0]

    assert source.read_uncached(read) == (1, False)
    assert not slow_query_records(caplog)


def test_slow_execute_error_keeps_sqlite_exception_in_export_snapshot(
    settings, monkeypatch, caplog
) -> None:
    elapsed_ns = 0
    monkeypatch.setattr(time, "perf_counter_ns", lambda: elapsed_ns)
    caplog.set_level(logging.WARNING)
    source = build_registry(settings)["wishlists"]

    def fail():
        nonlocal elapsed_ns
        elapsed_ns += 600_000_000
        raise ValueError("synthetic callback failure")

    def read(database):
        database.create_function("fail", 0, fail)
        database.execute("SELECT fail()")

    with (
        pytest.raises(sqlite3.OperationalError, match="user-defined function"),
        source.export_snapshot(),
    ):
        source.read_uncached(read)

    (record,) = slow_query_records(caplog)
    assert record.getMessage() == "slow SQLite query: SELECT fail()"
    assert record.source == "wishlists"
    assert record.duration_ms == 600
    assert record.exc_info is None


def test_schema_inspection_binds_database_table_names(settings, monkeypatch, caplog) -> None:
    with closing(sqlite3.connect(settings.wishlist_db_path)) as database:
        database.executescript(
            'CREATE TABLE "synthetic ""private"" table" (label TEXT);'
            "CREATE TABLE pragma_table_info (label INTEGER);"
        )
    ticks = count(step=500_000_000)
    monkeypatch.setattr(time, "perf_counter_ns", lambda: next(ticks))
    caplog.set_level(logging.WARNING)
    source = build_registry(settings)["wishlists"]

    tables, degraded = source.read_uncached(inspect_schema)
    assert not degraded
    assert tables['synthetic "private" table'] == {"label": "TEXT"}
    assert tables["pragma_table_info"] == {"label": "INTEGER"}
    try:
        assert source.status().status == "ok"
    finally:
        if source._version_database is not None:
            source._version_database.close()
    assert any(
        "pragma_table_info(?)" in record.getMessage() for record in slow_query_records(caplog)
    )
    assert "private" not in caplog.text
