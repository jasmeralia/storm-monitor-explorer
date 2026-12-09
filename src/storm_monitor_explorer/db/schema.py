"""Order-independent foreign schema fingerprints and capability detection."""

# pylint: disable=too-many-branches,too-many-locals

from __future__ import annotations

import hashlib
import sqlite3
from collections.abc import Mapping
from dataclasses import dataclass, field
from os import PathLike
from pathlib import Path
from urllib.parse import quote

SchemaStatus = str


@dataclass(frozen=True)
class SchemaSpec:
    """Required columns and all-or-nothing optional capability groups."""

    required: Mapping[str, set[str]]
    optional: Mapping[str, Mapping[str, set[str]]] = field(default_factory=dict)
    planned: set[str] = field(default_factory=set)
    known_fingerprints: Mapping[str, str] = field(default_factory=dict)


@dataclass(frozen=True)
class SchemaResult:
    """Status and detected capabilities for one database snapshot."""

    status: SchemaStatus
    fingerprint: str
    capabilities: frozenset[str]
    missing_required: Mapping[str, set[str]]
    missing_optional: Mapping[str, set[str]]
    label: str | None
    tables: Mapping[str, Mapping[str, str]]


def inspect_schema(database: str | Path | sqlite3.Connection) -> dict[str, dict[str, str]]:
    """Return declared types for all table columns, never relying on column order."""
    close = False
    if isinstance(database, (str, PathLike)):
        uri_path = quote(str(Path(database).resolve()), safe="/")
        connection = sqlite3.connect(f"file:{uri_path}?mode=ro", uri=True)
        close = True
    else:
        connection = database
    try:
        table_names = [
            str(row[0])
            for row in connection.execute(
                "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
            )
        ]
        result: dict[str, dict[str, str]] = {}
        for table in table_names:
            result[table] = {
                str(row[0]): str(row[1] or "")
                # Resolve the pragma outside the monitor's schema to avoid name shadowing.
                for row in connection.execute(
                    "SELECT name, type FROM temp.pragma_table_info(?)", (table,)
                )
            }
        return result
    finally:
        if close:
            connection.close()


def classify_schema(database: str | Path | sqlite3.Connection, spec: SchemaSpec) -> SchemaResult:
    """Fingerprint a schema and classify required and optional feature groups."""
    tables = inspect_schema(database)
    relevant: dict[str, set[str]] = {
        table: set(columns) for table, columns in spec.required.items()
    }
    for groups in spec.optional.values():
        for table, columns in groups.items():
            relevant.setdefault(table, set()).update(columns)
    fingerprint_source = sorted(
        (table, column, tables.get(table, {}).get(column, "<missing>").upper())
        for table, columns in relevant.items()
        for column in columns
    )
    fingerprint = hashlib.sha256(repr(fingerprint_source).encode()).hexdigest()[:12]
    missing_required: dict[str, set[str]] = {}
    for table, columns in spec.required.items():
        absent = set(columns) - set(tables.get(table, {}))
        if table not in tables:
            absent.add("<table>")
        if absent:
            missing_required[table] = absent
    capabilities: set[str] = set()
    missing_optional: dict[str, set[str]] = {}
    partial_optional: set[str] = set()
    for capability, groups in spec.optional.items():
        missing: set[str] = set()
        present_count = 0
        for table, columns in groups.items():
            if table not in tables:
                missing.update(f"{table}.{column}" for column in columns)
            else:
                present = columns & set(tables[table])
                present_count += len(present)
                missing.update(f"{table}.{column}" for column in columns - present)
        if missing:
            missing_optional[capability] = missing
            if present_count:
                partial_optional.add(capability)
        else:
            capabilities.add(capability)
    if missing_required:
        status = "incompatible"
    elif any(
        capability not in spec.planned or capability in partial_optional
        for capability in missing_optional
    ):
        status = "degraded"
    elif spec.known_fingerprints and fingerprint not in spec.known_fingerprints:
        status = "ok_unrecognized"
    else:
        status = "ok"
    return SchemaResult(
        status,
        fingerprint,
        frozenset(capabilities),
        missing_required,
        missing_optional,
        spec.known_fingerprints.get(fingerprint),
        tables,
    )
