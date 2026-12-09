"""Wishlist Changes, Lists, and item detail views."""

from __future__ import annotations

import sqlite3
from datetime import UTC, date, datetime
from decimal import Decimal, InvalidOperation
from typing import Any, cast
from urllib.parse import urlencode

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse
from starlette.templating import Jinja2Templates

from storm_monitor_explorer.sources.base import SQLiteSource
from storm_monitor_explorer.sources.wishlists import (
    WISHLIST_ITEM_COLUMNS,
    normalize_identifier,
    parse_utc,
    safe_external_url,
    wishlist_age_map,
    wishlist_sale_map,
)
from storm_monitor_explorer.web.context import template_context, unambiguous_cache_key
from storm_monitor_explorer.web.dates import date_range_bounds
from storm_monitor_explorer.web.params import PAGE_OPTIONS
from storm_monitor_explorer.web.svg import PriceChart, compute_price_chart

router = APIRouter()
DETAIL_OBSERVATION_LIMIT = 100


def _source(request: Request) -> SQLiteSource:
    source: SQLiteSource | None = request.app.state.sources.get("wishlists")
    if source is None:
        raise HTTPException(status_code=404)
    return source


def _templates(request: Request) -> Jinja2Templates:
    return cast(Jinja2Templates, request.app.state.templates)


def _context(request: Request, title: str, **values: Any) -> dict[str, Any]:
    return template_context(request, title, **values)


@router.get("/wishlists/changes", response_class=HTMLResponse)
def changes(request: Request) -> HTMLResponse:
    """Display the source event feed with shareable filters."""
    # Parse, apply, and render the bounded feed within one request scope.
    # pylint: disable=too-many-locals,too-many-branches,too-many-statements
    source = _source(request)
    source_status = source.status()
    if "events" not in source_status.capabilities and source_status.status != "busy":
        raise HTTPException(status_code=404)
    history_available = "history" in source_status.capabilities
    event_types = request.query_params.getlist("type")
    page, per_page, page_notices = _pagination(request)
    platforms = request.query_params.getlist("platform")
    selected_lists = request.query_params.getlist("list")
    search = request.query_params.get("q", "").strip()
    direction = request.query_params.get("direction", "")
    date_after = request.query_params.get("date_after", "")
    date_before = request.query_params.get("date_before", "")
    change_min = request.query_params.get("change_min", "")
    change_max = request.query_params.get("change_max", "")
    sort_columns = {
        "date": "julianday(ts)",
        "platform": "platform COLLATE NOCASE",
        "name": "name COLLATE NOCASE",
        "from": "from_price_cents",
        "to": "to_price_cents",
        "event": "event_type COLLATE NOCASE",
        "change": "CASE WHEN from_price_cents>0 THEN "
        "100.0*(to_price_cents-from_price_cents)/from_price_cents END",
    }
    sort_key = request.query_params.get("sort", "date")
    if sort_key not in sort_columns:
        sort_key = "date"
        page_notices.append("Invalid sort value was ignored.")
    sort_direction = request.query_params.get("dir", "desc")
    if sort_direction not in {"asc", "desc"}:
        sort_direction = "desc"
        page_notices.append("Invalid dir value was ignored.")
    query = (
        "SELECT ts, platform, wishlist_id, event_type, item_id, name, "
        "from_price_cents, to_price_cents FROM events"
    )
    clauses: list[str] = []
    params: list[object] = []
    for column, values in (
        ("event_type", event_types),
        ("platform", platforms),
        ("wishlist_id", selected_lists),
    ):
        if values:
            clauses.append(f"{column} IN ({', '.join('?' for _ in values)})")
            params.extend(values)
    if search:
        escaped_search = search.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        clauses.append("name LIKE ? ESCAPE '\\'")
        params.append(f"%{escaped_search}%")
    if direction == "down":
        clauses.append("(event_type != 'price_change' OR to_price_cents < from_price_cents)")
    elif direction == "up":
        clauses.append("(event_type != 'price_change' OR to_price_cents > from_price_cents)")
    for key, value in (("date_after", date_after), ("date_before", date_before)):
        if value:
            try:
                date.fromisoformat(value)
            except ValueError:
                page_notices.append(f"Invalid {key} date was ignored.")
            else:
                start, end = date_range_bounds(value, request.app.state.settings.display_timezone)
                operator, bound = (">=", start) if key == "date_after" else ("<", end)
                clauses.append(f"julianday(ts) {operator} julianday(?)")
                params.append(bound)
    for value, operator in ((change_min, ">="), (change_max, "<=")):
        if value:
            try:
                amount = Decimal(value)
                if not amount.is_finite():
                    raise InvalidOperation
                change_bound = float(amount)
            except (InvalidOperation, ValueError):
                field_name = "change_min" if operator == ">=" else "change_max"
                page_notices.append(f"Invalid {field_name} value was ignored.")
                continue
            clauses.append(
                f"(event_type!='price_change' OR (from_price_cents>0 AND "
                f"100.0*(to_price_cents-from_price_cents)/from_price_cents {operator} ?))"
            )
            params.append(change_bound)
    if clauses:
        query += " WHERE " + " AND ".join(f"({clause})" for clause in clauses)
    where_sql = query[
        len(
            "SELECT ts, platform, wishlist_id, event_type, item_id, name, "
            "from_price_cents, to_price_cents FROM events"
        ) :
    ]
    total_sql = "SELECT COUNT(*) FROM events" + where_sql
    order_params: list[object] = []
    query += (
        f" ORDER BY ({sort_columns[sort_key]}) IS NULL, {sort_columns[sort_key]} "
        f"{sort_direction.upper()}, rowid DESC, platform ASC, item_id ASC LIMIT ? OFFSET ?"
    )

    def fetch(database: Any) -> dict[str, Any]:
        facet_platforms = [
            str(row[0])
            for row in database.execute(
                "SELECT DISTINCT platform FROM events ORDER BY platform COLLATE NOCASE"
            )
        ]
        facet_lists = [
            dict(row)
            for row in database.execute(
                "SELECT DISTINCT platform, wishlist_id FROM events "
                "ORDER BY platform COLLATE NOCASE, wishlist_id COLLATE NOCASE"
            )
        ]
        total = int(database.execute(total_sql, params).fetchone()[0])
        result = [
            dict(row)
            for row in database.execute(
                query, [*params, *order_params, per_page, (page - 1) * per_page]
            ).fetchall()
        ]
        for row in result:
            row["wishlist_name"] = request.app.state.wishlist_resolver.resolve(
                row["platform"], row["wishlist_id"]
            )
            row["has_history"] = history_available and bool(
                database.execute(
                    "SELECT 1 FROM item_observations WHERE platform=? AND wishlist_id=? "
                    "AND item_id=? LIMIT 1",
                    (row["platform"], row["wishlist_id"], row["item_id"]),
                ).fetchone()
            )
            old, new = row["from_price_cents"], row["to_price_cents"]
            row["change_pct"] = (
                round(100 * (new - old) / old, 2)
                if row["event_type"] == "price_change" and old and old > 0 and new is not None
                else None
            )
        return {"rows": result, "total": total, "platforms": facet_platforms, "lists": facet_lists}

    cache_params = [
        (key, value)
        for key, value in request.query_params.multi_items()
        if key not in {"page", "per_page"}
    ]
    cache_key = urlencode(
        [
            *sorted(cache_params),
            ("limit", str(per_page)),
            ("offset", str((page - 1) * per_page)),
        ]
    )
    root = request.app.state.settings.root_path.rstrip("/")
    try:
        fetched, stale_cache = source.read_cached(
            "changes:" + cache_key, fetch, force_read=source_status.status == "busy"
        )
    except sqlite3.OperationalError as exc:
        if "locked" not in str(exc).lower() and "busy" not in str(exc).lower():
            raise
        response = _templates(request).TemplateResponse(
            request,
            "wishlists/error.html",
            _context(
                request,
                "Wishlist changes",
                source_status=source_status.as_dict(),
                notices=[*page_notices, "Source busy, retrying shortly."],
                retry_url=f"{root}/wishlists/changes",
            ),
            status_code=503,
        )
        response.headers["Retry-After"] = "2"
        return response
    query_params = list(request.query_params.multi_items())

    def page_link(target: int) -> str:
        values = [(key, value) for key, value in query_params if key != "page"]
        values.append(("page", str(target)))
        return f"{root}/wishlists/changes?{urlencode(values)}"

    sort_urls = {}
    for key in sort_columns:
        sort_params: list[tuple[str, str]] = [
            (name, value) for name, value in query_params if name not in {"sort", "dir", "page"}
        ]
        natural_direction = "desc" if key in {"date", "from", "to", "change"} else "asc"
        next_direction = (
            ("desc" if sort_direction == "asc" else "asc") if sort_key == key else natural_direction
        )
        sort_params.extend((("sort", key), ("dir", next_direction)))
        sort_urls[key] = f"{root}/wishlists/changes?{urlencode(sort_params)}"

    pages = max(1, (fetched["total"] + per_page - 1) // per_page)
    if stale_cache:
        page_notices.append(
            source.reader.last_degraded_reason or "Showing a possibly stale result."
        )
    list_options = []
    for row in fetched["lists"]:
        resolved_name = request.app.state.wishlist_resolver.resolve(
            row["platform"], row["wishlist_id"]
        )
        list_options.append({**row, "label": f"{row['platform']} · {resolved_name}"})
    return _templates(request).TemplateResponse(
        request,
        "wishlists/changes.html",
        _context(
            request,
            "Wishlist changes",
            rows=fetched["rows"],
            platforms=fetched["platforms"],
            lists=fetched["lists"],
            list_options=list_options,
            total=fetched["total"],
            page=page,
            per_page=per_page,
            page_count=pages,
            previous_url=page_link(page - 1) if page > 1 else "",
            next_url=page_link(page + 1) if page < pages else "",
            notices=page_notices,
            sort_urls=sort_urls,
            sort_key=sort_key,
            sort_direction=sort_direction,
        ),
    )


@router.get("/wishlists/lists", response_class=HTMLResponse)
def lists(request: Request) -> HTMLResponse:
    """Show configured lists, stored lists, and orphaned stored lists."""
    # pylint: disable=too-many-locals,too-many-statements
    source = _source(request)

    resolver = request.app.state.wishlist_resolver
    settings = request.app.state.settings
    cutoff = datetime.now(UTC).timestamp() - settings.wishlist_stale_after_hours * 3600

    def fetch(database: Any) -> list[dict[str, Any]]:
        item_columns = {str(value[1]) for value in database.execute('PRAGMA table_info("items")')}
        on_sale = (
            "SUM(CASE WHEN compare_at_price_cents>price_cents AND price_cents>0 THEN 1 ELSE 0 END)"
            if "compare_at_price_cents" in item_columns
            else "0"
        )
        observed_at_expr = (
            "(SELECT o.observed_at FROM item_observations o "
            "WHERE o.platform=items.platform AND o.wishlist_id=items.wishlist_id "
            "AND o.observed_at<>'' ORDER BY o.observed_at DESC LIMIT 1)"
            if database.execute(
                "SELECT 1 FROM sqlite_master WHERE type='table' AND name='item_observations'"
            ).fetchone()
            else "NULL"
        )
        stored = database.execute(
            "SELECT platform, wishlist_id, COUNT(*) AS items, "
            "SUM(CASE WHEN available=1 THEN 1 ELSE 0 END) AS available, "
            "SUM(CASE WHEN price_cents<=0 OR price_cents IS NULL "
            "THEN 1 ELSE 0 END) AS unknown_price, "
            f"{on_sale} AS on_sale, MAX(NULLIF(last_seen,'')) AS last_seen, "
            f"{observed_at_expr} AS observed_at "
            "FROM items GROUP BY platform, wishlist_id ORDER BY platform, wishlist_id LIMIT 10000"
        ).fetchall()
        now = datetime.now(UTC)
        ages = {
            (str(row["platform"]), str(row["wishlist_id"]), str(row["item_id"])): str(
                row["first_added_at"]
            )
            for row in (wishlist_age_map(database) or [])
        }
        sale_values = wishlist_sale_map(database, now, settings.wishlist_sale_lookback_days)
        item_metrics: dict[tuple[str, str], dict[str, int]] = {}
        for item in database.execute(
            "SELECT platform, wishlist_id, item_id, first_seen FROM items"
        ):
            key = (str(item[0]), str(item[1]))
            added = ages.get((*key, str(item[2])), str(item[3] or ""))
            try:
                age_days = max(0, (now - parse_utc(added)).days)
            except ValueError:
                age_days = 0
            metrics = item_metrics.setdefault(key, {"oldest": 0, "on_sale": 0})
            metrics["oldest"] = max(metrics["oldest"], age_days)
            sale = sale_values.get((*key, str(item[2])))
            if sale is not None and sale[2] is not None and float(str(sale[2])) > 0:
                metrics["on_sale"] += 1
        result: dict[tuple[str, str], dict[str, Any]] = {}
        configured = {
            (entry["platform"], normalize_identifier(entry["identifier"]))
            for entry in resolver.entries
        }
        for row in stored:
            platform, identifier = str(row[0]), str(row[1])
            last_seen = str(row[6] or row[7] or "") or None
            stale = not last_seen
            if last_seen:
                try:
                    stale = parse_utc(last_seen).timestamp() < cutoff
                except ValueError:
                    stale = True
            is_configured = (platform, normalize_identifier(identifier)) in configured
            result[(platform, identifier)] = {
                "platform": platform,
                "identifier": identifier,
                "name": resolver.resolve(platform, identifier),
                "wishlist_url": resolver.wishlist_url(platform, identifier),
                "items": int(row[2]),
                "available": int(row[3] or 0),
                "unknown_price": int(row[4] or 0),
                "on_sale": item_metrics.get((platform, identifier), {}).get("on_sale", 0),
                "last_seen": last_seen,
                "oldest": item_metrics.get((platform, identifier), {}).get("oldest", 0),
                "stale": stale,
                "status": (
                    ("stale" if stale else "fresh")
                    if is_configured
                    else "orphaned"
                    if resolver.config_loaded
                    else "fresh"
                ),
            }
        for entry in resolver.entries:
            key = (entry["platform"], entry["identifier"])
            matching = next(
                (
                    value
                    for value in result.values()
                    if value["platform"] == key[0]
                    and normalize_identifier(value["identifier"]) == normalize_identifier(key[1])
                ),
                None,
            )
            if matching is None:
                result[key] = {
                    "platform": key[0],
                    "identifier": key[1],
                    "name": entry["name"],
                    "wishlist_url": resolver.wishlist_url(key[0], key[1]),
                    "items": 0,
                    "available": 0,
                    "unknown_price": 0,
                    "on_sale": 0,
                    "oldest": 0,
                    "last_seen": "",
                    "stale": False,
                    "status": "never stored",
                }
            else:
                matching["name"] = entry["name"]
        for value in result.values():
            value["wishlist_url_safe"] = safe_external_url(value["wishlist_url"])
        return sorted(
            result.values(),
            key=lambda row: (row["name"].casefold(), row["platform"], row["identifier"]),
        )

    source_status = source.status()
    try:
        rows, stale_cache = source.read_cached(
            "wishlist-lists", fetch, force_read=source_status.status == "busy"
        )
    except sqlite3.OperationalError as exc:
        if "locked" not in str(exc).lower() and "busy" not in str(exc).lower():
            raise
        response = _templates(request).TemplateResponse(
            request,
            "wishlists/error.html",
            _context(
                request,
                "Wishlist lists",
                source_status=source_status.as_dict(),
                notices=["Source busy, retrying shortly."],
                retry_url=f"{request.app.state.settings.root_path.rstrip('/')}/wishlists/lists",
            ),
            status_code=503,
        )
        response.headers["Retry-After"] = "2"
        return response
    facets = {
        "platform": sorted({str(row["platform"]) for row in rows}),
        "list": [
            {"platform": str(row["platform"]), "wishlist_id": str(row["identifier"])}
            for row in rows
        ],
    }
    page, per_page, page_notices = _pagination(request)
    if stale_cache:
        page_notices.append(
            source.reader.last_degraded_reason or "Showing a possibly stale result."
        )
    search = request.query_params.get("q", "").strip().casefold()
    if search:
        rows = [
            row
            for row in rows
            if search
            in " ".join(str(row[key]) for key in ("name", "platform", "identifier")).casefold()
        ]
    sort_keys = {
        "name",
        "platform",
        "items",
        "available",
        "on_sale",
        "unknown_price",
        "oldest",
        "last_seen",
        "status",
    }
    sort_key = request.query_params.get("sort", "name")
    if sort_key not in sort_keys:
        sort_key = "name"
        page_notices.append("Invalid sort value was ignored.")
    direction = request.query_params.get("dir", "asc")
    if direction not in {"asc", "desc"}:
        direction = "asc"
        page_notices.append("Invalid dir value was ignored.")

    def sort_value(row: dict[str, Any]) -> tuple[bool, Any]:
        value = row.get(sort_key)
        return value is None or value == "", value.casefold() if isinstance(value, str) else value

    rows_without_value = [
        row for row in rows if row.get(sort_key) is None or row.get(sort_key) == ""
    ]
    rows_with_value = [
        row for row in rows if row.get(sort_key) is not None and row.get(sort_key) != ""
    ]
    rows_with_value.sort(key=sort_value, reverse=direction == "desc")
    rows = rows_with_value + rows_without_value
    total = len(rows)
    pages = max(1, (total + per_page - 1) // per_page)
    page = min(page, pages)
    root = request.app.state.settings.root_path.rstrip("/")
    query_params = list(request.query_params.multi_items())

    def page_link(target: int) -> str:
        values = [(key, value) for key, value in query_params if key != "page"]
        values.append(("page", str(target)))
        return f"{root}/wishlists/lists?{urlencode(values)}"

    sort_urls: dict[str, str] = {}
    for key in sort_keys:
        values = [
            (name, value) for name, value in query_params if name not in {"sort", "dir", "page"}
        ]
        natural_direction = "desc" if key in {"date", "from", "to", "change"} else "asc"
        next_direction = (
            ("desc" if direction == "asc" else "asc") if sort_key == key else natural_direction
        )
        values.extend((("sort", key), ("dir", next_direction)))
        sort_urls[key] = f"{root}/wishlists/lists?{urlencode(values)}"

    return _templates(request).TemplateResponse(
        request,
        "wishlists/lists.html",
        _context(
            request,
            "Wishlist lists",
            rows=rows[(page - 1) * per_page : page * per_page],
            facets=facets,
            total=total,
            page=page,
            per_page=per_page,
            page_count=pages,
            previous_url=page_link(page - 1) if page > 1 else "",
            next_url=page_link(page + 1) if page < pages else "",
            notices=page_notices,
            sort_urls=sort_urls,
            sort_key=sort_key,
            sort_direction=direction,
        ),
    )


@router.get("/wishlists/item", response_class=HTMLResponse)
def item_detail(request: Request) -> HTMLResponse:
    """Show one item and its retained event and observation history."""
    # Keep the item key, history, and chart in one bounded request scope.
    # pylint: disable=too-many-locals,too-many-statements
    source = _source(request)
    platform = request.query_params.get("platform", "")
    wishlist_id = request.query_params.get("list", "")
    item_id = request.query_params.get("id", "")
    if not all((platform, wishlist_id, item_id)):
        raise HTTPException(status_code=400, detail="platform, list, and id are required")
    try:
        page = int(request.query_params.get("page", "1"))
        if not 1 <= page <= 1_000_000:
            raise ValueError
        page_notice = ""
    except ValueError:
        page = 1
        page_notice = "Invalid page value was ignored."

    capabilities = source.status().capabilities

    def fetch(database: Any) -> dict[str, Any]:
        item_columns = {str(value[1]) for value in database.execute('PRAGMA table_info("items")')}
        selected_columns = list(WISHLIST_ITEM_COLUMNS)
        selected_columns.extend(
            column for column in ("binding", "compare_at_price_cents") if column in item_columns
        )
        row = database.execute(
            "SELECT "
            + ", ".join(selected_columns)
            + " FROM items WHERE platform=? AND wishlist_id=? AND item_id=?",
            (platform, wishlist_id, item_id),
        ).fetchone()
        observations: list[dict[str, Any]] = []
        chart_observations: list[dict[str, Any]] = []
        observation_total = 0
        observations_truncated = False
        if "history" in capabilities:
            observation_total = int(
                database.execute(
                    "SELECT COUNT(*) FROM item_observations "
                    "WHERE platform=? AND wishlist_id=? AND item_id=?",
                    (platform, wishlist_id, item_id),
                ).fetchone()[0]
            )
            selected_observations = [
                dict(value)
                for value in database.execute(
                    "SELECT observed_at, price_cents, available, present, name, currency, "
                    "compare_at_price_cents, id FROM item_observations "
                    "WHERE platform=? AND wishlist_id=? AND item_id=? "
                    "ORDER BY observed_at DESC, id DESC LIMIT ? OFFSET ?",
                    (
                        platform,
                        wishlist_id,
                        item_id,
                        DETAIL_OBSERVATION_LIMIT,
                        (page - 1) * DETAIL_OBSERVATION_LIMIT,
                    ),
                ).fetchall()
            ]
            observations = selected_observations
            chart_observations = [
                dict(value)
                for value in database.execute(
                    "SELECT observed_at, price_cents, available, present, name, currency, "
                    "compare_at_price_cents, id FROM item_observations "
                    "WHERE platform=? AND wishlist_id=? AND item_id=? "
                    "ORDER BY observed_at ASC, id ASC",
                    (platform, wishlist_id, item_id),
                ).fetchall()
            ]
            observations_truncated = observation_total > DETAIL_OBSERVATION_LIMIT
        events: list[dict[str, Any]] = []
        if "events" in capabilities:
            events = [
                dict(value)
                for value in database.execute(
                    "SELECT ts, event_type, from_price_cents, to_price_cents FROM events "
                    "WHERE platform=? AND wishlist_id=? AND item_id=? "
                    "ORDER BY julianday(ts) DESC, id DESC",
                    (platform, wishlist_id, item_id),
                ).fetchall()
            ]
        if row is None:
            if not observations:
                return {"item": None, "observations": [], "events": events}
            latest = chart_observations[-1]
            item = {
                "platform": platform,
                "wishlist_id": wishlist_id,
                "item_id": item_id,
                "name": latest.get("name", item_id),
                "price_cents": latest.get("price_cents"),
                "currency": latest.get("currency", ""),
                "available": latest.get("available"),
                "first_seen": chart_observations[0]["observed_at"],
                "last_seen": latest["observed_at"],
            }
        else:
            item = dict(row)
        return {
            "item": item,
            "observations": observations,
            "chart_observations": chart_observations,
            "observations_truncated": observations_truncated,
            "observation_total": observation_total,
            "events": events,
        }

    result, _ = source.read_cached(
        unambiguous_cache_key("item", platform, wishlist_id, item_id, str(page)), fetch
    )
    if result["item"] is None:
        raise HTTPException(status_code=404)
    observations = result["observations"]
    chart_observations = result.get("chart_observations", [])
    chart_currency = str(result["item"].get("currency") or "USD")
    currencies = {str(row.get("currency") or chart_currency) for row in chart_observations}
    if chart_observations:
        chart_currency = str(chart_observations[-1].get("currency") or chart_currency)
    mixed_note = (
        f"Values are shown as {chart_currency}; this item's retained history includes "
        "multiple currencies."
        if len(currencies) > 1
        else ""
    )
    has_history = "history" in capabilities
    chart: PriceChart = (
        compute_price_chart(
            chart_observations,
            currency=chart_currency,
            display_timezone=request.app.state.settings.display_timezone,
            note=mixed_note,
        )
        if has_history
        else PriceChart("unavailable", chart_currency)
    )
    query = urlencode({"platform": platform, "list": wishlist_id, "id": item_id})
    page_count = max(
        1,
        (int(result["observation_total"]) + DETAIL_OBSERVATION_LIMIT - 1)
        // DETAIL_OBSERVATION_LIMIT,
    )
    context = _context(
        request,
        str(result["item"]["name"]),
        item=result["item"],
        observations=observations,
        observations_truncated=result["observations_truncated"],
        observation_total=result["observation_total"],
        page=page,
        page_count=page_count,
        previous_url=f"?{query}&page={page - 1}" if page > 1 else "",
        next_url=f"?{query}&page={page + 1}" if page < page_count else "",
        events=result["events"],
        chart=chart,
        notices=[page_notice] if page_notice else [],
        product_url_safe=safe_external_url(result["item"].get("product_url")),
        wishlist_url_safe=safe_external_url(
            request.app.state.wishlist_resolver.wishlist_url(platform, wishlist_id)
        ),
    )
    template = (
        "wishlists/item_drawer.html"
        if request.headers.get("HX-Request", "").lower() == "true"
        else "wishlists/item.html"
    )
    return _templates(request).TemplateResponse(request, template, context)


def _pagination(request: Request) -> tuple[int, int, list[str]]:
    """Parse page controls with safe defaults and one notice per invalid field."""
    settings = request.app.state.settings
    notices: list[str] = []
    try:
        page = int(request.query_params.get("page", "1"))
        if not 1 <= page <= 1_000_000:
            raise ValueError
    except ValueError:
        page = 1
        notices.append("Invalid page value was ignored.")
    try:
        per_page = int(request.query_params.get("per_page", str(settings.default_page_size)))
        export_limit = getattr(request.state, "export_limit", None)
        if isinstance(export_limit, int):
            per_page = export_limit
        elif per_page not in PAGE_OPTIONS or per_page > settings.max_page_size:
            raise ValueError
    except ValueError:
        per_page = settings.default_page_size
        notices.append("Invalid per_page value was ignored.")
    return page, per_page, notices
