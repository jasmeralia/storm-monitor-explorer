"""Safe CSV / JSON export helpers."""

from __future__ import annotations

import csv
import io
from typing import Any


def escape_csv_cell(value: Any) -> str:
    """Prefix formula-leading text with an apostrophe before CSV encoding."""
    text = "" if value is None else str(value)
    return "'" + text if text.startswith(("=", "+", "-", "@", "\t", "\r")) else text


def rows_to_csv(rows: list[dict[str, Any]], columns: list[str]) -> str:
    """Serialize selected fields with formula injection protection."""
    output = io.StringIO(newline="")
    writer = csv.writer(output, lineterminator="\r\n")
    writer.writerow(columns)
    for row in rows:
        writer.writerow(escape_csv_cell(row.get(column)) for column in columns)
    return output.getvalue()
