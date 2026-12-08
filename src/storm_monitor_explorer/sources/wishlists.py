"""Wishlist monitor schema contract."""

from __future__ import annotations

import json
from datetime import UTC, datetime, timedelta
from decimal import Decimal
from pathlib import Path
from typing import Any
from urllib.parse import quote, urlsplit

from storm_monitor_explorer.config import DEFAULT_WISHLIST_URL_TEMPLATES, Settings
from storm_monitor_explorer.db.query import QueryBuilder, SortSpec
from storm_monitor_explorer.db.schema import SchemaSpec
from storm_monitor_explorer.web.dates import date_range_bounds
from storm_monitor_explorer.web.params import WishlistFilterState

WISHLIST_ITEM_COLUMNS = (
    "platform",
    "wishlist_id",
    "item_id",
    "name",
    "price_cents",
    "currency",
    "product_url",
    "image_url",
    "available",
    "first_seen",
    "last_seen",
)

SCHEMA = SchemaSpec(
    required={"items": set(WISHLIST_ITEM_COLUMNS)},
    optional={
        "binding": {"items": {"binding"}},
        "list_price": {"items": {"compare_at_price_cents"}},
        "events": {
            "events": {
                "id",
                "ts",
                "platform",
                "wishlist_id",
                "event_type",
                "item_id",
                "name",
                "from_price_cents",
                "to_price_cents",
            }
        },
        "history": {
            "item_observations": {
                "observed_at",
                "platform",
                "wishlist_id",
                "item_id",
                "name",
                "price_cents",
                "available",
                "present",
            }
        },
    },
    known_fingerprints={
        "eeb79d386cff": "current and migrated",
        "2cbf43fc9f3a": "legacy items-only",
    },
)


def normalize_identifier(identifier: str) -> str:
    """Normalize URL and bare wishlist identifiers to their last path component."""
    parsed = urlsplit(identifier)
    path = parsed.path if parsed.scheme or parsed.netloc else identifier
    return path.rstrip("/").rsplit("/", maxsplit=1)[-1].lower()


class WishlistNameResolver:
    """Resolve display names from safe config fields, overrides, and fallback labels."""

    def __init__(
        self,
        overrides: dict[str, str] | None = None,
        config_path: str | Path | None = None,
        url_templates: dict[str, str] | None = None,
    ) -> None:
        self.overrides = overrides or {}
        self.entries: list[dict[str, str]] = []
        self.config_loaded = self._config_is_loaded(config_path)
        self.url_templates = {**DEFAULT_WISHLIST_URL_TEMPLATES, **(url_templates or {})}
        if config_path is not None:
            self.entries = self._read_config(Path(config_path))
        self._normalized_overrides = {
            normalize_identifier(identifier): name for identifier, name in self.overrides.items()
        }

    @staticmethod
    def _config_is_loaded(path: str | Path | None) -> bool:
        if path is None:
            return False
        try:
            document = json.loads(Path(path).read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return False
        return isinstance(document, dict) and isinstance(document.get("wishlists", []), list)

    @staticmethod
    def _read_config(path: Path) -> list[dict[str, str]]:
        try:
            document = json.loads(path.read_text(encoding="utf-8"))
        except (OSError, json.JSONDecodeError):
            return []
        wishlists = document.get("wishlists", []) if isinstance(document, dict) else []
        if not isinstance(wishlists, list):
            return []
        return [
            {key: str(item[key]) for key in ("platform", "name", "identifier") if key in item}
            for item in wishlists
            if isinstance(item, dict)
            and all(key in item for key in ("platform", "name", "identifier"))
        ]

    def resolve(self, platform: str, identifier: str) -> str:
        """Resolve an exact override, exact config entry, normalized match, or fallback."""
        if identifier in self.overrides:
            return self.overrides[identifier]
        for entry in self.entries:
            if entry["platform"] == platform and entry["identifier"] == identifier:
                return entry["name"]
        normalized = normalize_identifier(identifier)
        if normalized in self._normalized_overrides:
            return self._normalized_overrides[normalized]
        for entry in self.entries:
            if (
                entry["platform"] == platform
                and normalize_identifier(entry["identifier"]) == normalized
            ):
                return entry["name"]
        return f"{platform}:{identifier if not urlsplit(identifier).scheme else normalized}"

    def wishlist_url(self, platform: str, identifier: str) -> str:
        """Return the source wishlist URL, preserving explicit HTTP(S) identifiers."""
        parsed = urlsplit(identifier)
        if parsed.scheme.lower() in {"http", "https"} and parsed.netloc:
            return identifier
        template = self.url_templates.get(platform)
        return template.format(identifier=quote(identifier, safe="")) if template else ""


def parse_utc(value: str | datetime) -> datetime:
    """Parse an ISO timestamp or SQLite timestamp and normalize it to UTC."""
    parsed = (
        value
        if isinstance(value, datetime)
        else datetime.fromisoformat(value.replace("Z", "+00:00"))
    )
    return parsed.replace(tzinfo=UTC) if parsed.tzinfo is None else parsed.astimezone(UTC)


def is_long_standing(age_days: int, threshold: int) -> bool:
    """Return whether age meets the inclusive long-standing threshold."""
    return age_days >= threshold


def safe_external_url(value: str | None) -> str:
    """Allow only absolute HTTP(S) links from untrusted monitor data."""
    if not value:
        return ""
    parsed = urlsplit(value)
    return value if parsed.scheme.lower() in {"http", "https"} and parsed.netloc else ""


def _age_join(
    tables: dict[str, dict[str, str]], cached_age_map: list[dict[str, object]] | None = None
) -> tuple[str, str, bool, str, tuple[object, ...]]:
    """Return a grouped event-age join and lower-bound expression when history exists."""
    if "events" not in tables:
        return "", "0", True, "", ()
    columns = tables["events"]
    if cached_age_map is not None:
        value_rows = ", ".join("(?,?,?,?,?,?,?)" for _ in cached_age_map)
        if not value_rows:
            value_rows = "(SELECT NULL,NULL,NULL,NULL,NULL,NULL,NULL WHERE 0)"
        else:
            value_rows = f"(VALUES {value_rows})"
        age_cte = (
            "WITH age_map(platform,wishlist_id,item_id,first_added_jd,first_added_at,"
            "first_cycle,list_first_cycle) AS MATERIALIZED " + value_rows
        )
        age_params: tuple[object, ...] = tuple(
            value
            for row in cached_age_map
            for value in (
                row["platform"],
                row["wishlist_id"],
                row["item_id"],
                row["first_added_jd"],
                row["first_added_at"],
                row["first_cycle"],
                row["list_first_cycle"],
            )
        )
        join = """
        LEFT JOIN age_map
          ON age_map.platform=i.platform AND age_map.wishlist_id=i.wishlist_id
         AND age_map.item_id=i.item_id
        """
        lower_bound = (
            "CASE WHEN age_map.first_cycle IS NOT NULL "
            "AND age_map.first_cycle = age_map.list_first_cycle THEN 1 ELSE 0 END"
            if "cycle_id" in columns
            else "0"
        )
        return join, lower_bound, False, age_cte, age_params
    cycle_sql = ""
    lower_bound = "0"
    if "cycle_id" in columns:
        cycle_sql = """
            , (SELECT e2.cycle_id FROM events e2
               WHERE e2.platform=e.platform AND e2.wishlist_id=e.wishlist_id
                 AND e2.item_id=e.item_id AND e2.event_type='added'
               ORDER BY julianday(e2.ts), e2.id LIMIT 1) AS first_cycle
            , (SELECT e3.cycle_id FROM events e3
               WHERE e3.platform=e.platform AND e3.wishlist_id=e.wishlist_id
                 AND e3.event_type='added'
               ORDER BY julianday(e3.ts), e3.id LIMIT 1) AS list_first_cycle
        """
        lower_bound = (
            "CASE WHEN age_map.first_cycle IS NOT NULL "
            "AND age_map.first_cycle = age_map.list_first_cycle THEN 1 ELSE 0 END"
        )
    join = (
        """
        LEFT JOIN (
            SELECT e.platform, e.wishlist_id, e.item_id, MIN(julianday(e.ts)) AS first_added_jd,
                   MIN(e.ts) AS first_added_at
        """
        + cycle_sql
        + """
            FROM events e WHERE e.event_type='added'
            GROUP BY e.platform, e.wishlist_id, e.item_id
        ) AS age_map
          ON age_map.platform=i.platform AND age_map.wishlist_id=i.wishlist_id
         AND age_map.item_id=i.item_id
    """
    )
    return join, lower_bound, False, "", ()


def _display_age(age_days: int, lower_bound: bool, understated: bool) -> str:
    years, remainder = divmod(age_days, 365)
    months, days = divmod(remainder, 30)
    pieces = []
    if years:
        pieces.append(f"{years} y")
    if months:
        pieces.append(f"{months} mo")
    if days or not pieces:
        pieces.append(f"{days} d")
    display = " ".join(pieces)
    if lower_bound:
        return f"≥ {display} (since tracking began)"
    if understated:
        return f"{display} (may be understated)"
    return display


def wishlist_reference_map(
    database: Any, resolver: WishlistNameResolver
) -> list[tuple[str, str, str]]:
    """Build the per-snapshot list-name map used by wishlist sorting and facets."""
    keys = database.execute("SELECT DISTINCT platform, wishlist_id FROM items")
    return [
        (str(platform), str(identifier), resolver.resolve(str(platform), str(identifier)))
        for platform, identifier in keys
    ]


def wishlist_age_map(database: Any) -> list[dict[str, object]] | None:
    """Return the earliest add event and tracking cycle per item for one snapshot."""
    columns = {str(row[1]) for row in database.execute('PRAGMA table_info("events")')}
    if not columns:
        return None
    cycle_column = "cycle_id" if "cycle_id" in columns else "NULL"
    rows = database.execute(
        "SELECT platform, wishlist_id, item_id, julianday(ts), ts, "
        + cycle_column
        + " FROM events WHERE event_type='added' ORDER BY julianday(ts), id"
    ).fetchall()
    items: dict[tuple[str, str, str], dict[str, object]] = {}
    lists: dict[tuple[str, str], str | None] = {}
    for platform, wishlist_id, item_id, added_jd, added_at, cycle_id in rows:
        list_key = (str(platform), str(wishlist_id))
        lists.setdefault(list_key, str(cycle_id) if cycle_id is not None else None)
        item_key = (*list_key, str(item_id))
        if item_key not in items:
            items[item_key] = {
                "platform": item_key[0],
                "wishlist_id": item_key[1],
                "item_id": item_key[2],
                "first_added_jd": added_jd,
                "first_added_at": str(added_at),
                "first_cycle": str(cycle_id) if cycle_id is not None else None,
                "list_first_cycle": lists[list_key],
            }
    return list(items.values())


def wishlist_sale_anchor(database: Any, fallback: datetime) -> datetime:
    """Use the newest observation as the stable sale-window anchor for this snapshot."""
    tables = {
        str(row[0])
        for row in database.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name='item_observations'"
        )
    }
    if not tables:
        return fallback
    row = database.execute("SELECT MAX(NULLIF(observed_at,'')) FROM item_observations").fetchone()
    return parse_utc(str(row[0])) if row and row[0] else fallback


def wishlist_sale_map(  # pylint: disable=too-many-locals
    database: Any, now: datetime, lookback_days: int
) -> dict[tuple[str, str, str], tuple[object, object, object]]:
    """Compute reference, sale-basis and discount values for one DB snapshot."""
    tables = {
        str(row[0]): {
            str(column[1]) for column in database.execute(f'PRAGMA table_info("{row[0]!s}")')
        }
        for row in database.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
        )
    }
    item_columns = tables.get("items", set())
    history_columns = tables.get("item_observations", set())
    has_history = {
        "platform",
        "wishlist_id",
        "item_id",
        "present",
        "price_cents",
        "observed_at",
    }.issubset(history_columns)
    sale_cutoff = (parse_utc(now) - timedelta(days=lookback_days)).isoformat()
    history_expr = (
        "(SELECT MAX(o.price_cents) FROM item_observations o "
        "WHERE o.platform=i.platform AND o.wishlist_id=i.wishlist_id "
        "AND o.item_id=i.item_id AND o.present=1 AND o.price_cents>0 "
        "AND julianday(o.observed_at)>=julianday(?))"
        if has_history
        else "NULL"
    )
    last_change_expr = (
        "(SELECT CASE WHEN e.from_price_cents>e.to_price_cents "
        "THEN e.from_price_cents END FROM events e WHERE e.platform=i.platform "
        "AND e.wishlist_id=i.wishlist_id AND e.item_id=i.item_id "
        "AND e.event_type='price_change' ORDER BY julianday(e.ts) DESC, e.id DESC LIMIT 1)"
        if "events" in tables and not has_history
        else "NULL"
    )
    list_price_expr = (
        "CASE WHEN i.compare_at_price_cents>i.price_cents AND i.price_cents>0 "
        "THEN i.compare_at_price_cents END"
        if "compare_at_price_cents" in item_columns
        else "NULL"
    )
    reference_expr = f"COALESCE({list_price_expr}, {history_expr}, {last_change_expr})"
    sale_basis_expr = (
        f"CASE WHEN {list_price_expr} IS NOT NULL THEN 'list_price' "
        f"WHEN {history_expr} IS NOT NULL THEN 'price_drop' "
        f"WHEN {last_change_expr} IS NOT NULL THEN 'last_change' END"
    )
    discount_expr = (
        f"CASE WHEN i.price_cents>0 AND {reference_expr}>i.price_cents "
        f"THEN ROUND(100.0*(1.0-i.price_cents*1.0/{reference_expr}), 2) END"
    )
    params = (
        *([sale_cutoff] * reference_expr.count("?")),
        *([sale_cutoff] * sale_basis_expr.count("?")),
        *([sale_cutoff] * discount_expr.count("?")),
    )
    rows = database.execute(
        "SELECT i.platform, i.wishlist_id, i.item_id, "
        f"{reference_expr}, {sale_basis_expr}, {discount_expr} FROM items AS i",
        params,
    )
    return {
        (str(platform), str(wishlist_id), str(item_id)): (reference, basis, discount)
        for platform, wishlist_id, item_id, reference, basis, discount in rows
    }


# pylint: disable=too-many-arguments,too-many-positional-arguments
def wishlist_items_page(
    database: Any,
    state: WishlistFilterState,
    resolver: WishlistNameResolver,
    settings: Settings,
    now: datetime,
    reference_map: list[tuple[str, str, str]] | None = None,
    age_map: list[dict[str, object]] | None = None,
    sale_map: dict[tuple[str, str, str], tuple[object, object, object]] | None = None,
) -> dict[str, Any]:
    """Build one filtered, sorted and paginated wishlist items result."""
    # Keep the source-specific SELECT assembly with its bound filter state.
    # pylint: disable=too-many-locals,too-many-branches,too-many-statements
    tables: dict[str, dict[str, str]] = {}
    table_names = {
        str(row[0])
        for row in database.execute(
            "SELECT name FROM sqlite_master WHERE type='table' AND name NOT LIKE 'sqlite_%'"
        )
    }
    for table in table_names:
        quoted = table.replace('"', '""')
        tables[table] = {
            str(row[1]): str(row[2] or "")
            for row in database.execute(f'PRAGMA table_info("{quoted}")')
        }
    item_columns = tables.get("items", {})
    list_names = (
        reference_map if reference_map is not None else wishlist_reference_map(database, resolver)
    )
    owners = sorted(
        {
            name.split(" - ", maxsplit=1)[0]
            for _, _, name in list_names
            if " - " in name and name.split(" - ", maxsplit=1)[0]
        },
        key=str.casefold,
    )
    age_join, lower_bound_expr, no_history, age_cte, age_cte_params = _age_join(tables, age_map)
    now_utc = parse_utc(now)
    now_text = now_utc.isoformat()
    stale_before = now_utc - timedelta(hours=settings.wishlist_stale_after_hours)
    stale_cutoff = stale_before.isoformat()
    sale_cutoff = (now_utc - timedelta(days=settings.wishlist_sale_lookback_days)).isoformat()
    original_age_jd = (
        "MIN(julianday(i.first_seen), COALESCE(age_map.first_added_jd, julianday(i.first_seen)))"
        if "events" in tables
        else "julianday(i.first_seen)"
    )
    age_expr = f"CAST(julianday(?) - ({original_age_jd}) AS INTEGER)"
    stale_date_expr = (
        "(SELECT MAX(s.last_seen) FROM items s "
        "WHERE s.platform=i.platform AND s.wishlist_id=i.wishlist_id)"
    )
    stale_expr = f"julianday({stale_date_expr}) < julianday(?)"
    builder = QueryBuilder(f"items AS i {age_join}", ("i.platform", "i.wishlist_id", "i.item_id"))
    sale_values = (
        sale_map
        if sale_map is not None
        else wishlist_sale_map(database, now, settings.wishlist_sale_lookback_days)
    )

    def sale_value(index: int, platform: str, wishlist_id: str, item_id: str) -> object | None:
        return sale_values.get((platform, wishlist_id, item_id), (None, None, None))[index]

    database.create_function("wishlist_reference", 3, lambda *key: sale_value(0, *key))
    database.create_function("wishlist_sale_basis", 3, lambda *key: sale_value(1, *key))
    database.create_function("wishlist_discount", 3, lambda *key: sale_value(2, *key))
    item_key = "i.platform, i.wishlist_id, i.item_id"
    reference_expr = f"wishlist_reference({item_key})"
    sale_basis_expr = f"wishlist_sale_basis({item_key})"
    discount_expr = f"wishlist_discount({item_key})"
    if state.q:
        searchable = ["i.name"]
        if state.q_in_url:
            searchable.extend(["i.product_url", "i.item_id"])
        builder.add_text_search(searchable, state.q)
    if state.platform:
        builder.add_in("i.platform", state.platform)
    if state.lists:
        builder.add_in("i.wishlist_id", state.lists)
    if state.owner:
        owner_pairs = [
            (platform, identifier)
            for platform, identifier, name in list_names
            if " - " in name and name.split(" - ", maxsplit=1)[0] == state.owner
        ]
        if owner_pairs:
            clauses = " OR ".join("(i.platform = ? AND i.wishlist_id = ?)" for _ in owner_pairs)
            builder.add_clause(
                f"({clauses})",
                tuple(value for pair in owner_pairs for value in pair),
            )
        else:
            builder.add_clause("0")
    if state.available == "yes":
        builder.add_clause("i.available = ?", (1,))
    elif state.available == "no":
        builder.add_clause("i.available = ?", (0,))
    if state.price_below:
        cents = int(Decimal(state.price_below) * 100)
        builder.add_clause("i.price_cents > 0 AND i.price_cents < ?", (cents,))
    if state.price_min:
        builder.add_clause(
            "i.price_cents > 0 AND i.price_cents >= ?", (int(Decimal(state.price_min) * 100),)
        )
    if state.price_known == "known":
        builder.add_clause("i.price_cents > 0")
    elif state.price_known == "unknown":
        builder.add_clause("i.price_cents <= 0 OR i.price_cents IS NULL")
    if state.discount_min is not None:
        builder.add_clause(
            f"{discount_expr} >= ?",
            (*([sale_cutoff] * discount_expr.count("?")), float(state.discount_min)),
        )
    if state.sale_basis:
        builder.add_clause(
            f"{sale_basis_expr} IN ({', '.join('?' for _ in state.sale_basis)})",
            (*([sale_cutoff] * sale_basis_expr.count("?")), *state.sale_basis),
        )
    if state.formats and "binding" in item_columns:
        builder.add_in("NULLIF(i.binding, '')", state.formats)
    if state.age_min is not None:
        builder.add_clause(f"{age_expr} >= ?", (now_text, state.age_min))
    if state.age_max is not None:
        builder.add_clause(f"{age_expr} <= ?", (now_text, state.age_max))
    original_seen_expr = original_age_jd
    for key, operator in (("added_after", ">="), ("added_before", "<")):
        value = getattr(state, key)
        if value:
            start, end = date_range_bounds(value, settings.display_timezone)
            bound = start if operator == ">=" else end
            builder.add_clause(f"julianday({original_seen_expr}) {operator} julianday(?)", (bound,))
    if state.seen_after:
        start, _ = date_range_bounds(state.seen_after, settings.display_timezone)
        builder.add_clause("julianday(i.last_seen) >= julianday(?)", (start,))
    if state.changed_within is not None and "events" in tables:
        builder.add_clause(
            "EXISTS (SELECT 1 FROM events recent WHERE recent.platform=i.platform "
            "AND recent.wishlist_id=i.wishlist_id AND recent.item_id=i.item_id "
            "AND recent.event_type='price_change' "
            "AND julianday(recent.ts)>=julianday(?) - ?)",
            (now_text, state.changed_within),
        )
    if state.freshness == "stale":
        builder.add_clause(stale_expr, (stale_cutoff,))
    elif state.freshness == "fresh":
        builder.add_clause(f"NOT {stale_expr}", (stale_cutoff,))

    case_parts = ["CASE"]
    case_params: list[object] = []
    for platform, identifier, name in list_names:
        case_parts.append("WHEN i.platform = ? AND i.wishlist_id = ? THEN ?")
        case_params.extend((platform, identifier, name))
    case_parts.append("ELSE i.wishlist_id END COLLATE NOCASE")
    wishlist_sort = " ".join(case_parts) if list_names else "i.wishlist_id COLLATE NOCASE"
    sorts = {
        "name": SortSpec("i.name COLLATE NOCASE", "asc"),
        "wishlist": SortSpec(wishlist_sort, "asc", tuple(case_params)),
        "platform": SortSpec("i.platform COLLATE NOCASE", "asc"),
        "format": SortSpec(
            "NULLIF(i.binding, '') COLLATE NOCASE" if "binding" in item_columns else "NULL", "asc"
        ),
        "price": SortSpec("CASE WHEN i.price_cents > 0 THEN i.price_cents END", "desc"),
        "reference": SortSpec(
            reference_expr, "desc", tuple([sale_cutoff] * reference_expr.count("?"))
        ),
        "discount": SortSpec(
            discount_expr, "desc", tuple([sale_cutoff] * discount_expr.count("?"))
        ),
        "available": SortSpec("i.available", "asc"),
        "age": SortSpec("age_days", "desc"),
        "last_seen": SortSpec("julianday(i.last_seen)", "desc"),
    }
    select_columns = (
        "i.platform, i.wishlist_id, i.item_id, i.name, "
        "CASE WHEN i.price_cents > 0 THEN i.price_cents END AS known_price_cents, "
        "i.currency, i.product_url, i.image_url, i.available, i.first_seen, i.last_seen, "
        + (
            "CASE WHEN age_map.first_added_jd IS NOT NULL "
            "AND age_map.first_added_jd < julianday(i.first_seen) "
            "THEN age_map.first_added_at ELSE i.first_seen END"
            if "events" in tables
            else "i.first_seen"
        )
        + " AS original_first_seen, "
        + ("NULLIF(i.binding, '')" if "binding" in item_columns else "NULL")
        + " AS binding, "
        + f"{reference_expr} AS reference_cents, {sale_basis_expr} AS sale_basis, "
        + f"{discount_expr} AS discount_pct, "
        + f"{age_expr} AS age_days, {lower_bound_expr} AS age_lower_bound, "
        + f"{stale_date_expr} AS list_last_seen"
    )
    sql = (
        f"SELECT {select_columns} FROM {builder.from_sql}"
        + builder.where_sql()
        + builder.order_sql(state.sort, state.direction, sorts)
        + " LIMIT ? OFFSET ?"
    )
    query_params = (
        *([sale_cutoff] * reference_expr.count("?")),
        *([sale_cutoff] * sale_basis_expr.count("?")),
        *([sale_cutoff] * discount_expr.count("?")),
        now_text,
        *builder.params,
        *sorts[state.sort].params,
        *sorts[state.sort].params,
        state.per_page,
        (state.page - 1) * state.per_page,
    )
    rows = [
        dict(row)
        for row in database.execute(age_cte + sql, (*age_cte_params, *query_params)).fetchall()
    ]
    count_sql, count_params = builder.count_sql()
    total = int(
        database.execute(age_cte + count_sql, (*age_cte_params, *count_params)).fetchone()[0]
    )
    stale_summary_sql = (
        f"SELECT COUNT(*), COUNT(DISTINCT i.platform || char(0) || i.wishlist_id) "
        f"FROM {builder.from_sql}"
        + builder.where_sql()
        + (" AND " if builder.where_sql() else " WHERE ")
        + stale_expr
    )
    stale_count, stale_list_count = database.execute(
        age_cte + stale_summary_sql, (*age_cte_params, *builder.params, stale_cutoff)
    ).fetchone()
    for row in rows:
        row["wishlist_name"] = resolver.resolve(row["platform"], row["wishlist_id"])
        row["wishlist_url"] = safe_external_url(
            resolver.wishlist_url(row["platform"], row["wishlist_id"])
        )
        row["product_url_safe"] = safe_external_url(row["product_url"])
        row["image_url_safe"] = safe_external_url(row["image_url"])
        try:
            last_seen = parse_utc(str(row["list_last_seen"])) if row["list_last_seen"] else None
        except ValueError:
            last_seen = None
        row["list_last_seen"] = last_seen.isoformat() if last_seen else None
        row["stale"] = last_seen is None or last_seen < stale_before
        row["age_days"] = max(0, int(row["age_days"] or 0))
        row["discount_pct"] = (
            round(float(row["discount_pct"]), 2) if row["discount_pct"] is not None else None
        )
        row["age_display"] = _display_age(row["age_days"], bool(row["age_lower_bound"]), no_history)
        row["long_standing"] = is_long_standing(row["age_days"], settings.long_standing_days)
    platforms = [
        str(row[0])
        for row in database.execute("SELECT DISTINCT platform FROM items ORDER BY platform")
    ]
    formats = (
        [
            str(row[0])
            for row in database.execute(
                "SELECT DISTINCT binding FROM items WHERE binding != '' ORDER BY binding"
            )
        ]
        if "binding" in item_columns
        else []
    )
    return {
        "items": rows,
        "total": total,
        "page": state.page,
        "per_page": state.per_page,
        "platforms": platforms,
        "lists": list_names,
        "owners": owners,
        "formats": formats,
        "stale_rows": int(stale_count),
        "stale_lists": int(stale_list_count),
        "notices": state.notices,
        "no_history": no_history,
    }
