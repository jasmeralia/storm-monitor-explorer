"""Whitelisted SQL expressions with bound values, deterministic sorting and paging."""

from __future__ import annotations

import re
from collections.abc import Sequence
from dataclasses import dataclass


@dataclass(frozen=True)
class SortSpec:
    """A trusted SQL expression and its natural initial sort direction."""

    expression: str
    default_dir: str = "asc"
    params: tuple[object, ...] = ()

    def __post_init__(self) -> None:
        if self.default_dir not in {"asc", "desc"}:
            raise ValueError("sort default direction must be asc or desc")


def search_terms(value: str) -> list[str]:
    """Split whitespace-separated terms while preserving double-quoted phrases."""
    return [quoted or plain for quoted, plain in re.findall(r'"([^\"]+)"|(\S+)', value)]


def escape_like(value: str) -> str:
    """Escape SQL LIKE wildcard and escape characters."""
    return value.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")


class QueryBuilder:
    """Build a SELECT query from a trusted table, fixed expressions and bound values."""

    def __init__(self, from_sql: str, primary_key: Sequence[str]) -> None:
        self.from_sql = from_sql
        self.primary_key = tuple(primary_key)
        self._conditions: list[str] = []
        self._params: list[object] = []

    def add_clause(self, expression: str, params: Sequence[object] = ()) -> None:
        self._conditions.append(f"({expression})")
        self._params.extend(params)

    def add_in(self, expression: str, values: Sequence[object]) -> None:
        if values:
            placeholders = ", ".join("?" for _ in values)
            self.add_clause(f"{expression} IN ({placeholders})", values)

    def add_range(
        self, expression: str, minimum: object | None = None, maximum: object | None = None
    ) -> None:
        if minimum is not None:
            self.add_clause(f"{expression} >= ?", (minimum,))
        if maximum is not None:
            self.add_clause(f"{expression} <= ?", (maximum,))

    def add_text_search(self, expressions: Sequence[str], value: str) -> None:
        for term in search_terms(value.strip()):
            pattern = f"%{escape_like(term)}%"
            alternatives = " OR ".join(
                f"{expression} LIKE ? ESCAPE '\\'" for expression in expressions
            )
            self.add_clause(f"({alternatives})", tuple(pattern for _ in expressions))

    def where_sql(self) -> str:
        """Return the WHERE expression, or an empty string."""
        if not self._conditions:
            return ""
        return " WHERE " + " AND ".join(self._conditions)

    @property
    def params(self) -> tuple[object, ...]:
        """Return a copy of the current WHERE parameters."""
        return tuple(self._params)

    def order_sql(self, sort: str, direction: str, sorts: dict[str, SortSpec]) -> str:
        """Return safe ordering SQL with NULLs last and a primary-key tiebreaker."""
        if sort not in sorts:
            raise ValueError(f"unsupported sort: {sort}")
        if direction not in {"asc", "desc"}:
            raise ValueError("direction must be asc or desc")
        spec = sorts[sort]
        key = spec.expression
        parts = [f"({key} IS NULL) ASC", f"{key} {direction.upper()}"]
        parts.extend(f"{column} ASC" for column in self.primary_key)
        return " ORDER BY " + ", ".join(parts)

    def select_sql(  # pylint: disable=too-many-arguments,too-many-positional-arguments
        self,
        columns: Sequence[str],
        sort: str,
        direction: str,
        sorts: dict[str, SortSpec],
        limit: int,
        offset: int,
        select_params: Sequence[object] = (),
    ) -> tuple[str, tuple[object, ...]]:
        """Return the page query and parameters."""
        if limit < 1 or offset < 0:
            raise ValueError("limit must be positive and offset cannot be negative")
        sql = (
            f"SELECT {', '.join(columns)} FROM {self.from_sql}"
            + self.where_sql()
            + self.order_sql(sort, direction, sorts)
            + " LIMIT ? OFFSET ?"
        )
        sort_params = (*sorts[sort].params, *sorts[sort].params)
        return sql, (*select_params, *self._params, *sort_params, limit, offset)

    def count_sql(self) -> tuple[str, tuple[object, ...]]:
        """Return a count query using the same bound filters."""
        return f"SELECT COUNT(*) FROM {self.from_sql}{self.where_sql()}", tuple(self._params)
