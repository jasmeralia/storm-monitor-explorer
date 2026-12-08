# pylint: disable=duplicate-code,too-many-branches
"""Trakt watchlist prices and alert feed."""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any, cast
from urllib.parse import quote, urlencode

from fastapi import APIRouter, HTTPException, Request
from fastapi.responses import HTMLResponse
from starlette.datastructures import QueryParams
from starlette.templating import Jinja2Templates

from storm_monitor_explorer.sources.base import SQLiteSource
from storm_monitor_explorer.sources.wishlists import parse_utc, safe_external_url
from storm_monitor_explorer.web.context import sort_urls as build_sort_urls
from storm_monitor_explorer.web.context import template_context
from storm_monitor_explorer.web.dates import date_range_bounds
from storm_monitor_explorer.web.params import parse_discount_min
from storm_monitor_explorer.web.presets import encode_trakt_state, load_presets, parse_trakt_state

router = APIRouter()


def _source(request: Request) -> SQLiteSource:
    source: SQLiteSource | None = request.app.state.sources.get("trakt")
    if source is None:
        raise HTTPException(status_code=404)
    return source


def _render(
    request: Request, template: str, title: str, status_code: int = 200, **values: Any
) -> HTMLResponse:
    templates = cast(Jinja2Templates, request.app.state.templates)
    return templates.TemplateResponse(
        request,
        template,
        template_context(request, title, **values),
        status_code=status_code,
    )


def _rows_query(source: SQLiteSource, request: Request) -> tuple[str, list[object], dict[str, Any]]:
    """Build the watchlist result set and its value-level filters."""
    # This query is intentionally assembled from the view's full filter contract.
    # pylint: disable=too-many-locals,too-many-branches,too-many-statements
    raw_query = request.query_params
    parsed_state = parse_trakt_state(
        {key: raw_query.getlist(key) for key in raw_query},
        request.app.state.settings.default_page_size,
        request.app.state.settings.max_page_size,
    )
    export_limit = getattr(request.state, "export_limit", None)
    if isinstance(export_limit, int):
        parsed_state.per_page = export_limit
    query = QueryParams(urlencode(encode_trakt_state(parsed_state), doseq=True))
    show_superseded = query.get("show_superseded") == "1"
    status_filter = query.get("status", "current")
    clauses: list[str] = []
    params: list[object] = []
    search = query.get("q", "").strip()
    if search:
        escaped_search = search.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        pattern = f"%{escaped_search}%"
        if search.isdecimal() and len(search) <= 19 and int(search) <= 9223372036854775807:
            clauses.append("(wi.title LIKE ? ESCAPE '\\' OR wi.trakt_id=? OR wi.tmdb_id=?)")
            params.extend((pattern, int(search), int(search)))
        else:
            clauses.append("wi.title LIKE ? ESCAPE '\\'")
            params.append(pattern)
    for column, values in (
        ("wi.media_type", query.getlist("type")),
        ("offer.quality", query.getlist("quality")),
    ):
        if values:
            clauses.append(f"{column} IN ({', '.join('?' for _ in values)})")
            params.extend(values)
    for key, operator in (("year_min", ">="), ("year_max", "<=")):
        value = query.get(key, "")
        if value.isdecimal() and len(value) <= 4 and 1000 <= int(value) <= 9999:
            clauses.append(f"wi.year {operator} ?")
            params.append(int(value))
    for key, operator in (("age_min", ">="), ("age_max", "<=")):
        value = query.get(key, "")
        if value.isdecimal() and int(value) in {7, 14, 30, 60, 90, 180, 365, 730}:
            clauses.append(
                "CAST(julianday(?) - julianday(COALESCE(wi.listed_at,wi.first_seen_at)) "
                f"AS INTEGER) {operator} ?"
            )
            params.extend((datetime.now(UTC).isoformat(), int(value)))
    buyable = query.get("buyable", "any")
    if buyable == "yes":
        clauses.append("offer.price IS NOT NULL")
    elif buyable == "no":
        clauses.append("offer.price IS NULL")
    if status_filter == "current":
        clauses.append("wi.in_watchlist=1 AND wi.in_collection=0")
    elif status_filter == "collected":
        clauses.append("wi.in_collection=1")
    elif status_filter == "removed":
        clauses.append("wi.in_watchlist=0")
    if not show_superseded:
        clauses.append(
            "(offer.id IS NULL OR offer.id=(SELECT p2.id FROM price_history p2 "
            "WHERE p2.trakt_id=wi.trakt_id AND p2.media_type=wi.media_type "
            "ORDER BY julianday(p2.observed_at) DESC, p2.id DESC LIMIT 1))"
        )
    capabilities = source.status().capabilities
    sale_cap = "sale_state" in capabilities
    notification_cap = "notifications" in capabilities
    if sale_cap:
        reference = "wi.reference_price"
        sale_flag = "wi.on_sale"
    else:
        reference = (
            "CASE WHEN alert.original_price>0 AND offer.price<=alert.price "
            "THEN alert.original_price END"
            if notification_cap
            else "NULL"
        )
        sale_flag = f"(offer.price < ? OR ({reference} IS NOT NULL))"
    if query.get("monitor_sale") == "yes":
        clauses.append(sale_flag + "=1")
        if not sale_cap:
            params.append(request.app.state.settings.trakt_sale_price_threshold)
    elif query.get("monitor_sale") == "no":
        clauses.append("COALESCE(NOT (" + sale_flag + "), 1)")
        if not sale_cap:
            params.append(request.app.state.settings.trakt_sale_price_threshold)
    discount_min, invalid_discount = parse_discount_min(raw_query.get("discount_min"))
    if discount_min is not None:
        discount_operator = ">" if discount_min == 0 else ">="
        clauses.append(
            f"(offer.price>0 AND {reference}>0 AND "
            f"100.0*(1.0-offer.price/{reference}) {discount_operator} ? )"
        )
        params.append(discount_min)
    price_below = query.get("price_below", "")
    if price_below:
        try:
            price_limit = float(Decimal(price_below))
        except (ArithmeticError, ValueError):
            price_limit = 0
        if price_limit > 1_000_000_000:
            price_limit = 0
        if 0 < price_limit <= 1_000_000_000:
            clauses.append("offer.price < ?")
            params.append(price_limit)
    price_min = query.get("price_min", "")
    if price_min:
        try:
            price_floor = float(Decimal(price_min))
        except (ArithmeticError, ValueError):
            price_floor = -1
        if price_floor > 1_000_000_000:
            price_floor = -1
        if 0 <= price_floor <= 1_000_000_000:
            clauses.append("offer.price >= ?")
            params.append(price_floor)
    alerted_within = query.get("alerted_within", "")
    if alerted_within.isdecimal() and notification_cap:
        clauses.append(
            "EXISTS (SELECT 1 FROM notification_log recent WHERE "
            "recent.trakt_id=wi.trakt_id AND recent.media_type=wi.media_type "
            "AND julianday(recent.notified_at)>=julianday(?) - ?)"
        )
        params.extend((datetime.now(UTC).isoformat(), int(alerted_within)))
    where_sql = " WHERE " + " AND ".join(clauses) if clauses else ""
    order_key = query.get("sort", "discount" if discount_min is not None else "age")
    order_map = {
        "title": "wi.title COLLATE NOCASE",
        "year": "wi.year",
        "type": "wi.media_type",
        "quality": "CASE offer.quality WHEN 'UHD' THEN 3 WHEN 'HD' THEN 2 WHEN 'SD' THEN 1 END",
        "price": "offer.price",
        "reference": reference,
        "discount": f"100.0*(1.0-offer.price/{reference})",
        "age": "-COALESCE(julianday(wi.listed_at),julianday(wi.first_seen_at))",
        "last_seen": "julianday(wi.last_seen_at)",
        "monitor_sale": "monitor_sale",
        "last_alert": "julianday(alert.notified_at)",
    }
    order = order_map.get(order_key, order_map["age"])
    direction = "ASC" if query.get("dir", "desc") == "asc" else "DESC"
    select = (
        "SELECT wi.trakt_id, wi.media_type, wi.title, wi.year, wi.trakt_slug, wi.tmdb_id, "
        "wi.imdb_id, wi.listed_at, wi.in_watchlist, wi.in_collection, wi.justwatch_url, "
        "wi.image_url, wi.first_seen_at, wi.last_seen_at, "
        "offer.id AS offer_id, offer.quality, offer.price, offer.currency, offer.observed_at, "
        "alert.price AS alert_price, alert.original_price AS alert_original, "
        "alert.notified_at AS last_alert_at, "
        f"{reference} AS reference_price, {sale_flag} AS monitor_sale, "
        "CASE WHEN offer.id IS NOT NULL AND offer.id!=(SELECT p2.id FROM price_history p2 "
        "WHERE p2.trakt_id=wi.trakt_id AND p2.media_type=wi.media_type "
        "ORDER BY julianday(p2.observed_at) DESC, p2.id DESC LIMIT 1) "
        "THEN 1 ELSE 0 END AS superseded "
        "FROM watchlist_items wi LEFT JOIN price_history offer "
        "ON offer.trakt_id=wi.trakt_id AND offer.media_type=wi.media_type "
        + (
            "LEFT JOIN notification_log alert ON alert.id=(SELECT a.id FROM notification_log a "
            "WHERE a.trakt_id=wi.trakt_id AND a.media_type=wi.media_type "
            "AND (offer.quality IS NULL OR a.quality=offer.quality) "
            "ORDER BY julianday(a.notified_at) DESC, a.id DESC LIMIT 1)"
            if notification_cap
            else (
                "LEFT JOIN (SELECT NULL AS price, NULL AS original_price, "
                "NULL AS notified_at) alert ON 1=1"
            )
        )
    )
    if not sale_cap:
        params.insert(0, request.app.state.settings.trakt_sale_price_threshold)
    page_raw = query.get("page", "1")
    page = int(page_raw) if page_raw.isdecimal() and 1 <= int(page_raw) <= 1000000 else 1
    per_page = parsed_state.per_page
    sql = (
        select + where_sql + f" ORDER BY ({order}) IS NULL, {order} {direction}, "
        "wi.trakt_id, wi.media_type LIMIT ? OFFSET ?"
    )
    params.extend((per_page, (page - 1) * per_page))
    from_sql = select[select.rfind("FROM watchlist_items wi") :]
    count_params = params[1:-2] if not sale_cap else params[:-2]
    count_sql = "SELECT COUNT(*) " + from_sql + where_sql
    return (
        sql,
        params,
        {
            "sale_cap": sale_cap,
            "discount_min": discount_min,
            "invalid_discount": invalid_discount,
            "count_sql": count_sql,
            "count_params": count_params,
            "page": page,
            "per_page": per_page,
            "notices": parsed_state.notices,
            "filter_state": parsed_state,
            "sort": query.get("sort", "age"),
            "direction": query.get("dir", "desc"),
        },
    )


@router.get("/trakt", response_class=HTMLResponse)
# pylint: disable=too-many-locals
def watchlist(request: Request) -> HTMLResponse:
    """Render watchlist titles joined to the current offer per title."""
    source = _source(request)
    source_status = source.status()
    if source_status.status == "incompatible":
        return _render(
            request,
            "trakt/error.html",
            "Trakt",
            reason="Requires trakt-watchlist-monitor with the watchlist_items table.",
            status="incompatible",
            status_code=503,
        )
    if source_status.status == "unavailable":
        return _render(
            request,
            "trakt/error.html",
            "Trakt",
            reason=source_status.reason,
            status=source_status.status,
            status_code=503,
        )
    sql, params, options = _rows_query(source, request)

    def fetch(database: Any) -> tuple[list[dict[str, Any]], int]:
        rows = [dict(row) for row in database.execute(sql, params).fetchall()]
        total = int(database.execute(options["count_sql"], options["count_params"]).fetchone()[0])
        now = datetime.now(UTC)
        for row in rows:
            stamp = row.get("listed_at") or row.get("first_seen_at")
            try:
                timestamp = datetime.fromisoformat(str(stamp).replace("Z", "+00:00"))
                if timestamp.tzinfo is None:
                    timestamp = timestamp.replace(tzinfo=UTC)
                row["age_days"] = max(0, (now - timestamp.astimezone(UTC)).days)
            except (TypeError, ValueError):
                row["age_days"] = 0
            price = row.get("price")
            reference = row.get("reference_price")
            row["discount_pct"] = (
                round(100 * (1 - float(price) / float(reference)), 2)
                if price and reference and reference > price
                else None
            )
            row["status_label"] = (
                "collected"
                if row["in_collection"]
                else "removed"
                if not row["in_watchlist"]
                else "current"
            )
            row["justwatch_url_safe"] = safe_external_url(row.get("justwatch_url"))
            row["image_url_safe"] = safe_external_url(row.get("image_url"))
            row["long_standing"] = row["age_days"] >= request.app.state.settings.long_standing_days
            media_type = row.get("media_type")
            slug = row.get("trakt_slug")
            row["trakt_url_safe"] = (
                f"https://trakt.tv/{media_type}s/{quote(str(slug), safe='')}"
                if media_type in {"movie", "show"} and slug
                else ""
            )
            try:
                last_seen = parse_utc(str(row["last_seen_at"]))
            except (TypeError, ValueError):
                last_seen = None
            row["stale"] = last_seen is None or last_seen < (
                now - timedelta(hours=request.app.state.settings.trakt_stale_after_hours)
            )
        return rows, total

    query_key = "trakt:" + request.url.query
    try:
        (rows, total), stale_cache = source.read_cached(
            query_key, fetch, force_read=source_status.status == "busy"
        )
    except sqlite3.OperationalError as exc:
        if source_status.status != "busy" or not any(
            word in str(exc).lower() for word in ("locked", "busy")
        ):
            raise
        response = _render(
            request,
            "trakt/error.html",
            "Trakt",
            reason="Source busy, retrying shortly.",
            status="busy",
            retry_url=request.url.path + (f"?{request.url.query}" if request.url.query else ""),
            status_code=503,
        )
        response.headers["Retry-After"] = "2"
        return response
    notices = list(options["notices"])
    if stale_cache:
        notices.append(source.reader.last_degraded_reason or "Showing a possibly stale result.")
    if not options["sale_cap"]:
        notices.append(
            "Sale status is approximated from recent alerts and the configured price threshold."
        )
    if "notifications" not in source_status.capabilities:
        notices.append("Sale-state columns are unavailable; recent alert data is not available.")
    notice = " ".join(notices)
    root_path = request.app.state.settings.root_path.rstrip("/")
    previous_query = [
        (key, value) for key, value in request.query_params.multi_items() if key != "page"
    ]
    return _render(
        request,
        "trakt/items.html",
        "Trakt watchlist",
        rows=rows,
        notice=notice,
        notices=notices,
        retry_url=(
            request.url.path + (f"?{request.url.query}" if request.url.query else "")
            if source_status.status == "busy" or stale_cache
            else None
        ),
        options=options,
        filter_state=options["filter_state"],
        total=total,
        page=options["page"],
        per_page=options["per_page"],
        previous_url=(
            root_path
            + "/trakt?"
            + urlencode(
                [
                    *previous_query,
                    ("page", options["page"] - 1),
                ]
            )
            if options["page"] > 1
            else None
        ),
        next_url=(
            root_path
            + "/trakt?"
            + urlencode(
                [
                    *previous_query,
                    ("page", options["page"] + 1),
                ]
            )
            if options["page"] * options["per_page"] < total
            else None
        ),
        sort_urls=build_sort_urls(
            request,
            "/trakt",
            (
                "title",
                "year",
                "type",
                "quality",
                "price",
                "reference",
                "discount",
                "age",
                "last_seen",
                "monitor_sale",
                "last_alert",
            ),
            "discount" if options["discount_min"] is not None else "age",
            "trakt",
        ),
        sort_key=options["sort"],
        sort_direction=options["direction"],
        presets=load_presets(
            request.app.state.settings.saved_views_path,
            "trakt",
            root_path=request.app.state.settings.root_path,
            adult_slug=request.app.state.settings.adult_tab_slug,
        ),
    )


@router.get("/trakt/alerts", response_class=HTMLResponse)
def alerts(request: Request) -> HTMLResponse:
    """Render notification history, including first-observation alerts."""
    # Parse and bind the independent alert-feed filters within the request scope.
    # pylint: disable=too-many-locals,too-many-statements
    source = _source(request)
    source_status = source.status()
    if source_status.status == "incompatible":
        return _render(
            request,
            "trakt/error.html",
            "Trakt alerts",
            reason="Requires the watchlist_items table.",
            status="incompatible",
            status_code=503,
        )
    if "notifications" not in source_status.capabilities:
        raise HTTPException(status_code=404)

    clauses: list[str] = []
    params: list[object] = []
    notices: list[str] = []
    search = request.query_params.get("q", "").strip()
    if search:
        escaped = search.replace("\\", "\\\\").replace("%", "\\%").replace("_", "\\_")
        clauses.append("w.title LIKE ? ESCAPE '\\'")
        params.append(f"%{escaped}%")
    for key, column, allowed in (
        ("type", "w.media_type", {"movie", "show"}),
        ("quality", "a.quality", {"UHD", "HD", "SD"}),
    ):
        requested = list(dict.fromkeys(request.query_params.getlist(key)))
        values = [value for value in requested if value in allowed]
        if len(values) != len(requested):
            notices.append(f"Invalid {key} value was ignored.")
        if values:
            clauses.append(f"{column} IN ({', '.join('?' for _ in values)})")
            params.extend(values)
    for key, operator in (("date_after", ">="), ("date_before", "<=")):
        value = request.query_params.get(key, "")
        if value:
            try:
                start, end = date_range_bounds(value, request.app.state.settings.display_timezone)
            except ValueError:
                notices.append(f"Invalid {key} date was ignored.")
            else:
                bound = start if operator == ">=" else end
                comparison = ">=" if operator == ">=" else "<"
                clauses.append(f"julianday(a.notified_at) {comparison} julianday(?)")
                params.append(bound)
    price_below = request.query_params.get("price_below", "")
    invalid_price_below = False
    if price_below:
        try:
            price_limit = Decimal(price_below)
            if price_limit.is_finite() and 0 < price_limit <= Decimal("1000000000"):
                clauses.append("a.price < ?")
                params.append(float(price_limit))
            else:
                invalid_price_below = True
        except (InvalidOperation, ValueError):
            invalid_price_below = True
    if invalid_price_below:
        notices.append("Invalid price_below value was ignored.")
    minimum, invalid_discount = parse_discount_min(request.query_params.get("discount_min"))
    if invalid_discount:
        notices.append("Invalid discount_min value was ignored.")
    if minimum is not None:
        relation = ">" if minimum == 0 else ">="
        clauses.append(f"a.original_price>0 AND 100.0*(1-a.price/a.original_price) {relation} ?")
        params.append(minimum)
    alert_sort_columns = {
        "notified_at": "julianday(a.notified_at)",
        "title": "w.title COLLATE NOCASE",
        "type": "w.media_type COLLATE NOCASE",
        "quality": "a.quality COLLATE NOCASE",
        "price": "a.price",
        "original_price": "a.original_price",
        "discount": "CASE WHEN a.original_price>0 THEN 100.0*(1-a.price/a.original_price) END",
    }
    sort_key = request.query_params.get("sort", "notified_at")
    if sort_key not in alert_sort_columns:
        sort_key = "notified_at"
        notices.append("Invalid sort value was ignored.")
    sort_direction = request.query_params.get("dir", "desc")
    if sort_direction not in {"asc", "desc"}:
        sort_direction = "desc"
        notices.append("Invalid dir value was ignored.")
    where = " WHERE " + " AND ".join(clauses) if clauses else ""
    page, per_page = 1, request.app.state.settings.default_page_size
    try:
        page_value = int(request.query_params.get("page", "1"))
        if 1 <= page_value <= 1_000_000:
            page = page_value
        elif request.query_params.get("page"):
            notices.append("Invalid page value was ignored.")
    except ValueError:
        notices.append("Invalid page value was ignored.")
    try:
        per_page_value = int(request.query_params.get("per_page", str(per_page)))
        export_limit = getattr(request.state, "export_limit", None)
        if isinstance(export_limit, int):
            per_page = export_limit
        elif (
            per_page_value in {25, 50, 100, 250}
            and per_page_value <= request.app.state.settings.max_page_size
        ):
            per_page = per_page_value
        elif request.query_params.get("per_page"):
            notices.append("Invalid per_page value was ignored.")
    except ValueError:
        notices.append("Invalid per_page value was ignored.")

    def fetch(database: Any) -> tuple[list[dict[str, Any]], int]:
        total = int(
            database.execute(
                "SELECT COUNT(*) FROM notification_log a JOIN watchlist_items w "
                "ON w.trakt_id=a.trakt_id AND w.media_type=a.media_type" + where,
                params,
            ).fetchone()[0]
        )
        rows = [
            dict(row)
            for row in database.execute(
                "SELECT a.notified_at, w.title, a.quality, a.price, a.original_price, "
                "w.media_type, w.trakt_id FROM notification_log a JOIN watchlist_items w "
                "ON w.trakt_id=a.trakt_id AND w.media_type=a.media_type "
                + where
                + f" ORDER BY ({alert_sort_columns[sort_key]}) IS NULL, "
                + f"{alert_sort_columns[sort_key]} {sort_direction.upper()}, a.id DESC "
                + "LIMIT ? OFFSET ?",
                [*params, per_page, (page - 1) * per_page],
            ).fetchall()
        ]
        return rows, total

    cache_key = "trakt-alerts:" + urlencode(sorted(request.query_params.multi_items()))
    (rows, total), _ = source.read_cached(cache_key, fetch)
    for row in rows:
        original = row["original_price"]
        row["discount_pct"] = (
            round(100 * (1 - row["price"] / original), 2) if original and original > 0 else None
        )
        row["special"] = original == 0
    root = request.app.state.settings.root_path.rstrip("/")
    query_params = list(request.query_params.multi_items())
    sort_urls = {}
    for key in alert_sort_columns:
        sort_params: list[tuple[str, str]] = [
            (name, value) for name, value in query_params if name not in {"sort", "dir", "page"}
        ]
        default_dirs = {
            "notified_at": "desc",
            "title": "asc",
            "type": "asc",
            "quality": "asc",
            "price": "desc",
            "original_price": "desc",
            "discount": "desc",
        }
        next_direction = (
            ("desc" if sort_direction == "asc" else "asc") if sort_key == key else default_dirs[key]
        )
        sort_params.extend((("sort", key), ("dir", next_direction)))
        sort_urls[key] = f"{root}/trakt/alerts?{urlencode(sort_params)}"
    page_query = [(key, value) for key, value in query_params if key != "page"]
    previous_url = (
        f"{root}/trakt/alerts?{urlencode([*page_query, ('page', str(page - 1))])}"
        if page > 1
        else None
    )
    next_url = (
        f"{root}/trakt/alerts?{urlencode([*page_query, ('page', str(page + 1))])}"
        if page * per_page < total
        else None
    )
    return _render(
        request,
        "trakt/alerts.html",
        "Trakt alerts",
        rows=rows,
        total=total,
        page=page,
        per_page=per_page,
        sort_key=sort_key,
        sort_direction=sort_direction,
        sort_urls=sort_urls,
        previous_url=previous_url,
        next_url=next_url,
        invalid_price_below=invalid_price_below,
        notices=list(dict.fromkeys(notices)),
        presets=load_presets(
            request.app.state.settings.saved_views_path,
            "trakt",
            root_path=request.app.state.settings.root_path,
            adult_slug=request.app.state.settings.adult_tab_slug,
        ),
    )
