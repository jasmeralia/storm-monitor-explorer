"""Phase 1 tests for the read-only data-access core."""

from __future__ import annotations

import hashlib
import os
import sqlite3
import stat
import subprocess
import sys
import threading
import time
from concurrent.futures import ThreadPoolExecutor
from pathlib import Path

import pytest

from storm_monitor_explorer.db import cache, connection, mounts, query, schema


def test_core_api_symbols_are_present() -> None:
    assert hasattr(connection, "ReadOnlyDatabase")
    assert hasattr(mounts, "classify_mount")
    assert hasattr(mounts, "wal_header")
    assert hasattr(schema, "SchemaSpec")
    assert hasattr(schema, "classify_schema")
    assert hasattr(cache, "SnapshotCache")
    assert hasattr(cache, "snapshot_token")
    assert hasattr(query, "SortSpec")
    assert hasattr(query, "QueryBuilder")


def test_reader_query_duration_ewma_uses_alpha_point_two(monkeypatch, tmp_path) -> None:
    reader = connection.ReadOnlyDatabase(tmp_path / "synthetic.db")
    samples = iter((0.0, 0.1, 1.0, 1.2))
    monkeypatch.setattr(connection.time, "monotonic", lambda: next(samples))
    monkeypatch.setattr(reader, "_run_with_connection", lambda _operation, immutable: None)
    reader.run_read(lambda _database: None)
    reader.run_read(lambda _database: None)
    assert reader.query_duration_ewma_ms == pytest.approx(120.0)
    assert reader.last_query_at is not None


def test_mountinfo_classifies_file_directory_nested_and_shared_shapes(tmp_path) -> None:
    fixture_dir = Path(__file__).parents[1] / "fixtures" / "mountinfo"
    single = (fixture_dir / "single_file.txt").read_text(encoding="utf-8")
    directory = (fixture_dir / "directory.txt").read_text(encoding="utf-8")
    nested = (fixture_dir / "nested.txt").read_text(encoding="utf-8")
    assert mounts.classify_mount("/app/data/wishlist.sqlite3", single) == "file"
    assert mounts.classify_mount("/app/data/adult/monitor.db", directory) == "directory"
    assert mounts.classify_mount("/app/data/adult/monitor.db", nested) == "directory"
    assert mounts.classify_mount("/unmounted/monitor.db", directory) == "other"
    check = mounts.validate_mount_shape("/app/data/wishlist.sqlite3", False, single)
    assert check.status == "ok"
    assert check.warning == "single-file mount: hot-journal detection unavailable"
    wal_rejected = mounts.validate_mount_shape("/app/data/wishlist.sqlite3", True, single)
    assert wal_rejected.status == "incompatible"
    assert "WAL database must be mounted as a directory" in wal_rejected.reason

    db_path = tmp_path / "monitor.db"
    db_path.touch()
    (tmp_path / "unrelated.txt").write_text("synthetic", encoding="utf-8")
    assert mounts.shared_directory_file_count(db_path) == 1


def test_shared_directory_counts_subdirectories_as_entries(tmp_path) -> None:
    database = tmp_path / "state.db"
    database.touch()
    (tmp_path / "related-subtree").mkdir()
    assert mounts.shared_directory_file_count(database) == 1


def test_schema_fingerprint_ignores_unrelated_tables_but_tracks_spec_columns() -> None:
    spec = schema.SchemaSpec(required={"records": {"id", "name"}})
    database = sqlite3.connect(":memory:")
    database.execute("CREATE TABLE records (id INTEGER, name TEXT)")
    first = schema.classify_schema(database, spec).fingerprint
    database.execute("CREATE TABLE unrelated (secret TEXT)")
    assert schema.classify_schema(database, spec).fingerprint == first
    database.execute("ALTER TABLE records ADD COLUMN added INTEGER")
    extended_spec = schema.SchemaSpec(required={"records": {"id", "name", "added"}})
    assert schema.classify_schema(database, extended_spec).fingerprint != first


def test_wal_directory_mount_must_be_read_only_and_single_file_rules_remain() -> None:
    database = "/app/data/adult/state.db"
    readonly = "24 21 8:1 /adult /app/data/adult ro,relatime - ext4 /dev/sda1 ro"
    writable = "24 21 8:1 /adult /app/data/adult rw,relatime - ext4 /dev/sda1 rw"
    assert mounts.validate_mount_shape(database, True, readonly).status == "ok"
    rejected = mounts.validate_mount_shape(database, True, writable)
    assert rejected.status == "incompatible"
    assert "read-only" in rejected.reason
    single_file = "24 21 8:1 /state.db /app/data/adult/state.db ro - ext4 /dev/sda1 ro"
    assert mounts.validate_mount_shape(database, True, single_file).status == "incompatible"
    assert mounts.validate_mount_shape(database, False, single_file).warning.startswith(
        "single-file mount"
    )


def test_writable_wal_parent_is_refused_without_creating_sidecars(tmp_path) -> None:
    db_path = tmp_path / "writable-wal.db"
    db = sqlite3.connect(db_path)
    try:
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("CREATE TABLE records (value TEXT)")
        db.execute("INSERT INTO records VALUES ('synthetic')")
        db.commit()
    finally:
        db.close()
    assert not Path(f"{db_path}-wal").exists()
    assert not Path(f"{db_path}-shm").exists()
    mountinfo = f"24 21 8:1 /data {tmp_path} rw,relatime - ext4 /dev/sda1 rw"
    reader = connection.ReadOnlyDatabase(db_path, mountinfo=mountinfo)
    with pytest.raises(sqlite3.OperationalError, match="must be read-only"):
        reader.run_read(lambda db: db.execute("SELECT value FROM records").fetchone()[0])
    assert not Path(f"{db_path}-wal").exists()
    assert not Path(f"{db_path}-shm").exists()


def test_wal_clean_close_falls_back_for_verified_ro_mount_and_reports_missing_file(
    tmp_path, monkeypatch
) -> None:
    db_path = tmp_path / "clean-close.db"
    db = sqlite3.connect(db_path)
    try:
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("CREATE TABLE records (value TEXT)")
        db.execute("INSERT INTO records VALUES ('complete')")
        db.commit()
    finally:
        db.close()
    assert not Path(f"{db_path}-wal").exists()
    assert not Path(f"{db_path}-shm").exists()
    mountinfo = f"24 21 8:1 /data {tmp_path} ro,relatime - ext4 /dev/sda1 ro"
    reader = connection.ReadOnlyDatabase(db_path, mountinfo=mountinfo)
    original = reader._run_with_connection
    attempts = []

    def sqlite_cantopen(operation, immutable):
        attempts.append(immutable)
        if not immutable:
            raise sqlite3.OperationalError("unable to open database file")
        return original(operation, immutable)

    monkeypatch.setattr(reader, "_run_with_connection", sqlite_cantopen)
    result, degraded = reader.run_read(
        lambda db: db.execute("SELECT value FROM records").fetchone()[0]
    )
    assert (result, degraded, attempts) == ("complete", True, [False, True])

    missing = connection.ReadOnlyDatabase(tmp_path / "missing.db", mountinfo=mountinfo)
    with pytest.raises(sqlite3.OperationalError):
        missing.run_read(lambda db: db.execute("SELECT 1").fetchone()[0])


def test_wal_live_writer_uses_normal_readonly_connection(tmp_path) -> None:
    db_path = tmp_path / "live-writer.db"
    writer = sqlite3.connect(db_path)
    writer.execute("PRAGMA journal_mode=WAL")
    writer.execute("CREATE TABLE records (value TEXT)")
    writer.execute("INSERT INTO records VALUES ('visible commit')")
    writer.commit()
    mountinfo = f"24 21 8:1 /data {tmp_path} ro,relatime - ext4 /dev/sda1 ro"
    reader = connection.ReadOnlyDatabase(db_path, mountinfo=mountinfo)
    try:
        result, degraded = reader.run_read(
            lambda db: db.execute("SELECT value FROM records").fetchone()[0]
        )
        assert (result, degraded, reader.last_degraded_reason) == ("visible commit", False, None)
    finally:
        writer.close()


def test_wal_header_reads_sqlite_journal_mode_byte(tmp_path) -> None:
    db_path = tmp_path / "wal.db"
    with sqlite3.connect(db_path) as db:
        db.execute("PRAGMA journal_mode=WAL")
        db.execute("CREATE TABLE values_table (id INTEGER)")
        db.commit()
    assert mounts.wal_header(db_path) is True
    assert mounts.wal_header(tmp_path / "missing.db") is None


def test_schema_fingerprint_ignores_column_order_and_capability_groups_are_atomic(
    tmp_path,
) -> None:
    first = tmp_path / "first.db"
    second = tmp_path / "second.db"
    for path, columns in (
        (first, "id INTEGER, title TEXT, extra TEXT"),
        (second, "extra TEXT, title TEXT, id INTEGER"),
    ):
        with sqlite3.connect(path) as db:
            db.execute(f"CREATE TABLE records ({columns})")
    spec = schema.SchemaSpec(
        required={"records": {"id", "title"}},
        optional={"metadata": {"records": {"extra", "another"}}},
        planned={"metadata"},
    )
    first_result = schema.classify_schema(first, spec)
    second_result = schema.classify_schema(second, spec)
    assert first_result.fingerprint == second_result.fingerprint
    assert first_result.status == "degraded"
    assert "metadata" not in first_result.capabilities
    assert first_result.missing_optional["metadata"] == {"records.another"}


def test_schema_variants_report_required_missing_optional_and_planned_caps(tmp_path) -> None:
    required = tmp_path / "required.db"
    with sqlite3.connect(required) as db:
        db.execute("CREATE TABLE records (id INTEGER, title TEXT)")
    spec = schema.SchemaSpec(
        required={"records": {"id", "title"}, "events": {"id"}},
        optional={"history": {"observations": {"id", "item_id"}}},
    )
    result = schema.classify_schema(required, spec)
    assert result.status == "incompatible"
    assert "events" in result.missing_required

    with sqlite3.connect(required) as db:
        db.execute("CREATE TABLE events (id INTEGER)")
    result = schema.classify_schema(required, spec)
    assert result.status == "degraded"
    assert "history" in result.missing_optional

    planned = schema.SchemaSpec(
        required={"records": {"id"}},
        optional={"sale": {"records": {"price", "compare_price"}}},
        planned={"sale"},
    )
    planned_result = schema.classify_schema(required, planned)
    assert planned_result.status == "ok"
    with sqlite3.connect(required) as db:
        db.execute("ALTER TABLE records ADD COLUMN price INTEGER")
    assert schema.classify_schema(required, planned).status == "degraded"


def test_query_builder_binds_filters_escapes_like_and_rejects_unknown_sorts() -> None:
    builder = query.QueryBuilder("items", ("platform", "wishlist_id", "item_id"))
    builder.add_text_search(("name",), '  50%_off\\ "limited edition"')
    builder.add_in("platform", ["example_store", "example_registry"])
    builder.add_range("price_cents", minimum=500, maximum=2000)
    sql, params = builder.select_sql(
        columns=("name", "price_cents"),
        sort="price",
        direction="desc",
        sorts={"price": query.SortSpec("price_cents", "desc")},
        limit=50,
        offset=0,
    )
    assert "LIKE ? ESCAPE" in sql
    assert params[0] == r"%50\%\_off\\%"
    assert "%limited edition%" in params[1]
    assert "price_cents >= ?" in sql and "price_cents <= ?" in sql
    assert "ORDER BY (price_cents IS NULL) ASC, price_cents DESC" in sql
    assert sql.endswith("LIMIT ? OFFSET ?")
    assert params[-2:] == (50, 0)
    assert "OR" not in sql.split("WHERE", 1)[1].split("ORDER BY", 1)[0]
    assert builder.order_sql("price", "asc", {"price": query.SortSpec("price_cents", "desc")})
    with pytest.raises(ValueError, match="unsupported sort"):
        builder.order_sql("name; DROP TABLE items", "asc", {})


def test_query_builder_wraps_each_clause_to_preserve_boolean_precedence() -> None:
    builder = query.QueryBuilder("items", ("item_id",))
    builder.add_clause("platform = ?", ("example_store",))
    builder.add_clause("price_cents <= 0 OR price_cents IS NULL")
    assert builder.where_sql() == (
        " WHERE (platform = ?) AND (price_cents <= 0 OR price_cents IS NULL)"
    )


def test_sort_spec_nulls_last_for_both_directions_and_tiebreaker() -> None:
    builder = query.QueryBuilder("items", ("platform", "wishlist_id", "item_id"))
    sorts = {"age": query.SortSpec("age_days", "desc")}
    for direction in ("asc", "desc"):
        clause = builder.order_sql("age", direction, sorts)
        assert "(age_days IS NULL) ASC" in clause
        assert f"age_days {direction.upper()}" in clause
        assert clause.endswith("platform ASC, wishlist_id ASC, item_id ASC")


def test_readonly_database_enforces_query_only_timeout_and_preserves_files(tmp_path) -> None:
    db_path = tmp_path / "read-only.db"
    with sqlite3.connect(db_path) as db:
        db.execute("CREATE TABLE records (id INTEGER PRIMARY KEY, label TEXT)")
        db.execute("INSERT INTO records VALUES (1, 'synthetic')")
    digest = hashlib.sha256(db_path.read_bytes()).hexdigest()
    mtime = db_path.stat().st_mtime_ns
    reader = connection.ReadOnlyDatabase(db_path, busy_timeout_ms=10, query_timeout_ms=100)
    result, degraded = reader.run_read(
        lambda db: db.execute("SELECT label FROM records").fetchone()[0]
    )
    assert result == "synthetic" and degraded is False
    with pytest.raises(sqlite3.OperationalError):
        reader.run_read(lambda db: db.execute("DELETE FROM records"))
    assert hashlib.sha256(db_path.read_bytes()).hexdigest() == digest
    assert db_path.stat().st_mtime_ns == mtime
    assert sorted(path.name for path in tmp_path.iterdir()) == ["read-only.db"]


def test_readonly_database_caps_expensive_queries(tmp_path) -> None:
    db_path = tmp_path / "timeout.db"
    with sqlite3.connect(db_path) as db:
        db.execute("CREATE TABLE records (id INTEGER)")
    reader = connection.ReadOnlyDatabase(db_path, query_timeout_ms=1)
    with pytest.raises(sqlite3.OperationalError, match="interrupted"):
        reader.run_read(
            lambda db: db.execute(
                "WITH RECURSIVE n(x) AS (VALUES(0) UNION ALL SELECT x+1 FROM n "
                "WHERE x<10000000) SELECT sum(x) FROM n"
            ).fetchone()
        )


def test_rollback_exclusive_writer_returns_busy_after_bounded_wait(tmp_path) -> None:
    db_path = tmp_path / "busy.db"
    with sqlite3.connect(db_path) as db:
        db.execute("CREATE TABLE records (value INTEGER)")
        db.execute("INSERT INTO records VALUES (1)")
    writer = sqlite3.connect(db_path)
    try:
        writer.execute("BEGIN EXCLUSIVE")
        writer.execute("UPDATE records SET value=2")
        reader = connection.ReadOnlyDatabase(db_path, busy_timeout_ms=25, query_timeout_ms=100)
        with pytest.raises(sqlite3.OperationalError, match="locked"):
            reader.run_read(lambda db: db.execute("SELECT value FROM records").fetchone()[0])
    finally:
        writer.rollback()
        writer.close()


def test_rollback_busy_can_serve_last_result_for_identical_query(tmp_path) -> None:
    db_path = tmp_path / "busy-cache.db"
    with sqlite3.connect(db_path) as db:
        db.execute("CREATE TABLE records (value INTEGER)")
        db.execute("INSERT INTO records VALUES (1)")
    reader = connection.ReadOnlyDatabase(db_path, busy_timeout_ms=10, query_timeout_ms=100)

    def operation(db):
        return db.execute("SELECT value FROM records").fetchone()[0]

    assert reader.run_read(operation, cache_key="records:value")[0] == 1
    writer = sqlite3.connect(db_path)
    try:
        writer.execute("BEGIN EXCLUSIVE")
        writer.execute("UPDATE records SET value=2")
        result, degraded = reader.run_read(operation, cache_key="records:value")
        assert (result, degraded) == (1, True)
        assert reader.last_degraded_reason == "source busy, serving possibly stale cached result"
    finally:
        writer.rollback()
        writer.close()


def test_concurrent_degraded_reason_is_thread_local_and_stale_cache_is_bounded(
    tmp_path, monkeypatch
) -> None:
    db_path = tmp_path / "thread-state.db"
    with sqlite3.connect(db_path) as db:
        db.execute("CREATE TABLE records (value TEXT)")
        db.execute("INSERT INTO records VALUES ('healthy')")
    reader = connection.ReadOnlyDatabase(db_path, cache_max_entries=8)

    def busy_operation(_database):
        return "busy"

    def healthy_operation(database):
        return database.execute("SELECT value FROM records").fetchone()[0]

    reader._cache_result("busy-query", "previous result")  # pylint: disable=protected-access
    barrier = threading.Barrier(2)
    original = reader._run_with_connection

    def controlled_run(operation, immutable):
        barrier.wait(timeout=2)
        if operation is busy_operation:
            raise sqlite3.OperationalError("database is locked")
        return original(operation, immutable)

    monkeypatch.setattr(reader, "_run_with_connection", controlled_run)

    def busy_request():
        result, degraded = reader.run_read(busy_operation, cache_key="busy-query")
        return result, degraded, reader.last_degraded_reason

    def healthy_request():
        result, degraded = reader.run_read(healthy_operation, cache_key="healthy-query")
        return result, degraded, reader.last_degraded_reason

    with ThreadPoolExecutor(max_workers=2) as executor:
        busy_future = executor.submit(busy_request)
        healthy_future = executor.submit(healthy_request)
        assert busy_future.result(timeout=3) == (
            "previous result",
            True,
            "source busy, serving possibly stale cached result",
        )
        assert healthy_future.result(timeout=3) == ("healthy", False, None)

    with ThreadPoolExecutor(max_workers=8) as executor:
        list(executor.map(lambda index: reader._cache_result(f"query-{index}", index), range(40)))
    assert len(reader._last_success) <= 8  # pylint: disable=protected-access


def test_stale_result_cache_is_bounded_by_cached_page_rows(tmp_path) -> None:
    db_path = tmp_path / "row-cache.db"
    with sqlite3.connect(db_path) as db:
        db.execute("CREATE TABLE records (value TEXT)")
    reader = connection.ReadOnlyDatabase(db_path)
    for index in range(30):
        reader._cache_result(  # pylint: disable=protected-access
            f"page-{index}", {"rows": [{"value": str(row)} for row in range(1000)]}
        )
    cached_rows = sum(
        len(result.get("rows", []))
        for _, result in reader._last_success.values()  # pylint: disable=protected-access
        if isinstance(result, dict)
    )
    assert cached_rows <= 25_000


@pytest.mark.slow
def test_wal_clean_close_uses_immutable_fallback_only_for_directory_mount(tmp_path) -> None:
    if os.geteuid() == 0:
        pytest.skip(
            "root bypasses directory permissions; CI runs this integration case unprivileged"
        )
    db_path = tmp_path / "wal.db"
    writer = sqlite3.connect(db_path)
    try:
        writer.execute("PRAGMA journal_mode=WAL")
        writer.execute("CREATE TABLE records (value TEXT)")
        writer.execute("INSERT INTO records VALUES ('first')")
        writer.commit()
    finally:
        writer.close()
    assert mounts.wal_header(db_path) is True
    assert not Path(f"{db_path}-wal").exists()
    original_dir_mode = stat.S_IMODE(tmp_path.stat().st_mode)
    os.chmod(tmp_path, 0o500)
    reader = connection.ReadOnlyDatabase(db_path)
    try:
        result, degraded = reader.run_read(
            lambda db: db.execute("SELECT value FROM records").fetchone()[0]
        )
    finally:
        os.chmod(tmp_path, original_dir_mode)
    assert (result, degraded) == ("first", True)
    assert reader.last_degraded_reason == "writer offline (immutable read)"

    mountinfo = f"24 21 8:1 /{db_path.name} {db_path} ro,relatime - ext4 /dev/sda1 ro"
    single_file_reader = connection.ReadOnlyDatabase(db_path, mountinfo=mountinfo)
    assert (
        single_file_reader._can_use_immutable_fallback(
            sqlite3.OperationalError("attempt to write a readonly database")
        )
        is False
    )


@pytest.mark.slow
def test_wal_live_writer_is_visible_through_readonly_directory(tmp_path) -> None:
    if os.geteuid() == 0:
        pytest.skip(
            "root bypasses directory permissions; CI runs this integration case unprivileged"
        )
    database_dir = tmp_path / "database"
    control_dir = tmp_path / "control"
    database_dir.mkdir()
    control_dir.mkdir()
    original_database_mode = stat.S_IMODE(database_dir.stat().st_mode)
    db_path = database_dir / "source.db"
    ready = control_dir / "ready"
    go = control_dir / "go"
    committed = control_dir / "committed"
    release = control_dir / "release"
    script = (
        "import pathlib,sqlite3,sys,time; "
        "db=sqlite3.connect(sys.argv[1]); db.execute('PRAGMA journal_mode=WAL'); "
        "db.execute('CREATE TABLE rows(value TEXT)'); "
        "db.execute(\"INSERT INTO rows VALUES('one')\"); db.commit(); "
        "pathlib.Path(sys.argv[2]).touch(); go=pathlib.Path(sys.argv[3]); "
        'exec("while not go.exists(): time.sleep(.01)"); '
        "db.execute(\"INSERT INTO rows VALUES('two')\"); db.commit(); "
        "pathlib.Path(sys.argv[4]).touch(); release=pathlib.Path(sys.argv[5]); "
        'exec("while not release.exists(): time.sleep(.01)"); db.close()'
    )
    process = subprocess.Popen(
        [
            sys.executable,
            "-c",
            script,
            str(db_path),
            str(ready),
            str(go),
            str(committed),
            str(release),
        ]
    )
    try:
        deadline = time.monotonic() + 10
        while not ready.exists() and time.monotonic() < deadline:
            time.sleep(0.01)
        assert ready.exists()
        os.chmod(database_dir, 0o500)
        go.touch()
        deadline = time.monotonic() + 10
        while not committed.exists() and time.monotonic() < deadline:
            time.sleep(0.01)
        assert committed.exists()
        result, degraded = connection.ReadOnlyDatabase(db_path).run_read(
            lambda db: db.execute("SELECT COUNT(*) FROM rows").fetchone()[0]
        )
        assert (result, degraded) == (2, False)
    finally:
        os.chmod(database_dir, original_database_mode)
        release.touch()
        process.wait(timeout=10)


@pytest.mark.slow
def test_visible_hot_rollback_journal_fails_safely_readonly(tmp_path) -> None:
    if os.geteuid() == 0:
        pytest.skip(
            "root bypasses directory permissions; CI runs this integration case unprivileged"
        )
    db_path = tmp_path / "hot.db"
    with sqlite3.connect(db_path) as db:
        db.execute("CREATE TABLE rows(id INTEGER PRIMARY KEY, value TEXT)")
        db.executemany(
            "INSERT INTO rows(value) VALUES(?)", [(f"old-{index}",) for index in range(1500)]
        )
    script = (
        "import sqlite3,sys,os; db=sqlite3.connect(sys.argv[1]); "
        "db.execute('PRAGMA cache_size=1'); db.execute('PRAGMA synchronous=FULL'); "
        "db.execute('BEGIN EXCLUSIVE'); "
        "db.execute(\"UPDATE rows SET value='new-value'\"); os._exit(0)"
    )
    subprocess.run([sys.executable, "-c", script, str(db_path)], check=True)
    journal_path = Path(f"{db_path}-journal")
    assert journal_path.exists()
    original_dir_mode = stat.S_IMODE(tmp_path.stat().st_mode)
    original_db_mode = stat.S_IMODE(db_path.stat().st_mode)
    original_journal_mode = stat.S_IMODE(journal_path.stat().st_mode)
    os.chmod(tmp_path, 0o500)
    os.chmod(db_path, 0o400)
    os.chmod(journal_path, 0o400)
    try:
        with pytest.raises(sqlite3.OperationalError, match="readonly database"):
            connection.ReadOnlyDatabase(db_path).run_read(
                lambda db: db.execute("SELECT value FROM rows LIMIT 1").fetchone()[0]
            )
    finally:
        os.chmod(tmp_path, original_dir_mode)
        os.chmod(db_path, original_db_mode)
        os.chmod(journal_path, original_journal_mode)


def test_snapshot_cache_expires_and_token_changes_invalidate(tmp_path) -> None:
    db_path = tmp_path / "cache.db"
    with sqlite3.connect(db_path) as db:
        db.execute("CREATE TABLE records (id INTEGER)")
    token = cache.snapshot_token(db_path, data_version=1)
    store = cache.SnapshotCache(ttl_seconds=60, max_entries=2)
    store.set("query", token, "old")
    assert store.get("query", token) == "old"
    changed = cache.snapshot_token(db_path, data_version=2)
    assert store.get("query", changed) is None
    store.set("one", changed, 1)
    store.set("two", changed, 2)
    store.set("three", changed, 3)
    assert len(store) == 2


def test_schema_opens_read_only_database_with_uri_sensitive_filename(tmp_path) -> None:
    odd_path = tmp_path / "odd ?#% café.db"
    with sqlite3.connect(odd_path) as db:
        db.execute("CREATE TABLE records (id INTEGER)")
    result = schema.classify_schema(odd_path, schema.SchemaSpec(required={"records": {"id"}}))
    assert result.status == "ok"
    assert result.tables["records"] == {"id": "INTEGER"}


def test_snapshot_cache_concurrent_updates_keep_bounded_entries() -> None:
    from concurrent.futures import ThreadPoolExecutor

    from storm_monitor_explorer.db.cache import SnapshotCache, SnapshotToken

    cache = SnapshotCache[int](ttl_seconds=60, max_entries=256)
    token = SnapshotToken(1, 1, 0, 0, 0)
    with ThreadPoolExecutor(max_workers=12) as pool:
        list(pool.map(lambda index: cache.set(str(index), token, index), range(1000)))
        results = list(pool.map(lambda index: cache.get(str(index), token), range(1000)))
    assert len(cache) == 256
    assert sum(value is not None for value in results) == 256


def test_snapshot_cache_sweeps_expired_entries_on_insert(monkeypatch) -> None:
    from storm_monitor_explorer.db.cache import SnapshotCache, SnapshotToken

    now = 0.0
    monkeypatch.setattr(cache.time, "monotonic", lambda: now)
    store = SnapshotCache[int](ttl_seconds=1, max_entries=3)
    token = SnapshotToken(1, 1, 0, 0, 0)
    store.set("expired", token, 1)
    now = 2.0
    store.set("current", token, 2)
    assert len(store) == 1
    assert store.get("expired", token) is None


def test_reader_cache_counts_mapping_entries_toward_row_cap(tmp_path) -> None:
    reader = connection.ReadOnlyDatabase(tmp_path / "synthetic.db", cache_max_rows=2)
    reader._cache_result("large-map", {("p", "l", str(i)): i for i in range(3)})
    assert reader.stale_result("large-map") is None


def test_export_snapshot_rolls_back_when_begin_succeeds_then_body_fails(tmp_path) -> None:
    from storm_monitor_explorer.sources.base import SourceDefinition, SQLiteSource

    database = tmp_path / "export.db"
    with sqlite3.connect(database) as db:
        db.execute("CREATE TABLE records (id INTEGER)")
    source = SQLiteSource(
        SourceDefinition("records", database, schema.SchemaSpec(required={"records": {"id"}})),
        "",
    )
    captured = []
    transaction_states = []
    original_connect = source.reader._connect

    def capture_connection(immutable=False):
        database_connection = original_connect(immutable=immutable)

        class ConnectionProxy:
            def __getattr__(self, name):
                return getattr(database_connection, name)

            def close(self):
                transaction_states.append(database_connection.in_transaction)
                database_connection.close()

        captured.append(database_connection)
        return ConnectionProxy()

    source.reader._connect = capture_connection
    with pytest.raises(RuntimeError, match="synthetic failure"), source.export_snapshot():
        raise RuntimeError("synthetic failure")
    assert captured and transaction_states == [False]


def test_snapshot_token_drops_broken_version_connection_and_reopens(tmp_path, monkeypatch) -> None:
    from storm_monitor_explorer.sources.base import SourceDefinition, SQLiteSource

    database = tmp_path / "token.db"
    with sqlite3.connect(database) as db:
        db.execute("CREATE TABLE records (id INTEGER)")
    source = SQLiteSource(
        SourceDefinition("records", database, schema.SchemaSpec(required={"records": {"id"}})),
        "",
    )
    first = source.reader._connect()
    source._version_database = first
    first.close()
    with pytest.raises(sqlite3.ProgrammingError):
        source._snapshot_token()
    monkeypatch.setattr(
        source.reader, "_connect", lambda immutable=False: sqlite3.connect(database)
    )
    assert source._snapshot_token().database_size > 0
