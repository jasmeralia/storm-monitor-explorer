"""Read-only adult-sub-monitor video browser."""

from __future__ import annotations

import copy
import json
import re
from datetime import UTC, datetime, timedelta
from decimal import Decimal, InvalidOperation
from typing import Any, cast
from urllib.parse import urlencode

from fastapi import HTTPException, Request
from fastapi.responses import HTMLResponse
from starlette.templating import Jinja2Templates

from storm_monitor_explorer.db.query import QueryBuilder, SortSpec
from storm_monitor_explorer.sources.adult import ADULT_PRICING_COLUMNS, parse_duration, parse_price
from storm_monitor_explorer.sources.base import SQLiteSource
from storm_monitor_explorer.sources.wishlists import safe_external_url
from storm_monitor_explorer.web.context import template_context, unambiguous_cache_key
from storm_monitor_explorer.web.dates import date_range_bounds
from storm_monitor_explorer.web.params import (
    ADULT_SORT_DEFAULTS,
    AGE_OPTIONS,
    canonical_query,
    encode_adult_state,
    parse_adult_state,
)
from storm_monitor_explorer.web.presets import load_presets
from storm_monitor_explorer.web.svg import PriceChart, compute_price_chart

_NUMERIC_PRICE_SQL = (
    "(trim(price)<>'' AND trim(price) NOT GLOB '*[^0-9.]*' "
    "AND trim(price) NOT GLOB '*.*.*' AND trim(price) NOT GLOB '.*' "
    "AND trim(price) NOT GLOB '*.' AND (instr(trim(price),'.')=0 OR "
    "length(trim(price))-instr(trim(price),'.') IN (1,2)))"
)
_DURATION_SQL = (
    "CASE WHEN duration NOT GLOB '*[^0-9:]*' AND duration NOT GLOB '*:*:*:*' "
    "AND duration GLOB '[0-9]*:[0-5][0-9]:[0-5][0-9]' THEN "
    "CAST(substr(duration,1,instr(duration,':')-1) AS INTEGER)*3600+"
    "CAST(substr(duration,instr(duration,':')+1,2) AS INTEGER)*60+"
    "CAST(substr(duration,-2) AS INTEGER) "
    "WHEN duration NOT GLOB '*[^0-9:]*' AND duration NOT GLOB '*:*:*' "
    "AND duration GLOB '[0-9]*:[0-5][0-9]' THEN "
    "CAST(substr(duration,1,instr(duration,':')-1) AS INTEGER)*60+"
    "CAST(substr(duration,instr(duration,':')+1) AS INTEGER) END"
)
_DUPLICATE_SQL = (
    "(seen_items.site_name, seen_items.video_id) IN (SELECT site_name, video_id "
    "FROM seen_items WHERE video_id IS NOT NULL GROUP BY site_name, video_id "
    "HAVING COUNT(*) > 1)"
)
DETAIL_OBSERVATION_LIMIT = 500


def _source(request: Request) -> SQLiteSource:
    source: SQLiteSource | None = request.app.state.sources.get("adult")
    if source is None:
        raise HTTPException(status_code=404)
    return source


def _json_list(value: str | None) -> list[str]:
    """Treat malformed or non-list JSON as an empty facet."""
    if not value:
        return []
    try:
        parsed = json.loads(value)
    except (json.JSONDecodeError, TypeError):
        return []
    return (
        [str(item) for item in parsed if isinstance(item, str | int | float)]
        if isinstance(parsed, list)
        else []
    )


def _field_list(value: str) -> list[str]:
    return [value] if value else []


def _make_row(row: dict[str, Any], has_pricing: bool) -> dict[str, Any]:
    result = dict(row)
    result["performer_values"] = _json_list(row.get("performers"))
    result["tag_values"] = _json_list(row.get("tags"))
    result["duration_seconds"] = parse_duration(row.get("duration"))
    first_price = parse_price(row.get("price"))
    result["first_price_cents"] = row.get("first_price_cents") if has_pricing else first_price
    result["current_price_cents"] = row.get("current_price_cents") if has_pricing else first_price
    model = (
        row.get("pricing_model")
        if has_pricing
        else ("per_video" if first_price is not None else "subscription")
    )
    result["pricing_model"] = model
    result["url_safe"] = safe_external_url(row.get("url"))
    result["thumbnail_safe"] = safe_external_url(row.get("thumbnail_url"))
    try:
        stamp = datetime.fromisoformat(str(row["first_seen_at"]).replace("Z", "+00:00"))
        stamp = stamp.replace(tzinfo=UTC) if stamp.tzinfo is None else stamp.astimezone(UTC)
        result["age_days"] = max(0, (datetime.now(UTC) - stamp).days)
        # first_seen_at describes video age, not source or price freshness.
        result["stale"] = False
    except (TypeError, ValueError):
        result["age_days"], result["stale"] = 0, True
    return result


def adult_view(request: Request) -> HTMLResponse:
    """Filter and display stored videos using optional columns when present."""
    # This view coordinates the adult schema's feature-dependent filter set.
    # pylint: disable=too-many-locals,too-many-statements,too-many-branches
    source = _source(request)
    source_status = source.status()
    if source_status.status == "incompatible":
        return _render_error(request, source_status.reason)
    columns, _ = source.read_cached(
        "adult-columns",
        lambda database: {
            str(row[1]) for row in database.execute('PRAGMA table_info("seen_items")')
        },
    )
    optional_fields = {
        "thumbnail_url",
        "performers",
        "tags",
        "duration",
        "price",
        "video_type",
        "creator",
        "description",
    }
    optional_fields |= ADULT_PRICING_COLUMNS
    selected = ["site_name", "item_id", "title", "url", "first_seen_at", "notified_at"]
    selected.extend(sorted(columns & optional_fields))
    has_pricing = "pricing" in source_status.capabilities
    history_cap = "price_history" in source_status.capabilities
    delivery_cap = "delivery" in source_status.capabilities
    settings = request.app.state.settings
    state = parse_adult_state(
        {key: request.query_params.getlist(key) for key in request.query_params},
        settings.default_page_size,
        settings.max_page_size,
        settings.long_standing_days,
    )
    export_limit = getattr(request.state, "export_limit", None)
    if isinstance(export_limit, int):
        state.per_page = export_limit
    notices = list(state.notices)
    discount_min = state.discount_min
    if discount_min is not None and not has_pricing:
        discount_min = None
        state.discount_min = None
        if state.sort == "discount":
            state.sort = "first_seen"
            state.direction = ADULT_SORT_DEFAULTS["first_seen"]
        notices.append(
            "Unavailable: this database has no price tracking yet; discount_min was ignored."
        )
    query = request.query_params
    sale_lookback = request.app.state.settings.adult_sale_lookback_days
    now = datetime.now(UTC)
    price_stale_before = now - timedelta(
        hours=request.app.state.settings.adult_price_stale_after_hours
    )

    def fetch(database: Any) -> dict[str, Any]:
        # Build the item projection in SQL so the progress-handler cap includes derivation,
        # filtering, sorting, counting and paging rather than Python work inside the transaction.
        base_cols = [
            f'"{name}"' if name in columns else f"NULL AS {name}"
            for name in (
                "site_name",
                "item_id",
                "title",
                "url",
                "first_seen_at",
                "notified_at",
                "last_scanned_at",
                "thumbnail_url",
                "performers",
                "tags",
                "duration",
                "price",
                "video_type",
                "creator",
                "description",
                *(sorted(ADULT_PRICING_COLUMNS - {"current_price_cents"})),
            )
        ]
        numeric_price = _NUMERIC_PRICE_SQL
        price_expr = (
            "current_price_cents"
            if has_pricing
            else (
                f"CASE WHEN {numeric_price} THEN "
                "CAST(ROUND(CAST(price AS REAL)*100) AS INTEGER) END"
                if "price" in columns
                else "NULL"
            )
        )
        model_expr = (
            "pricing_model"
            if has_pricing
            else (
                f"CASE WHEN {numeric_price} THEN 'per_video' ELSE 'subscription' END"
                if "price" in columns
                else "'subscription'"
            )
        )
        duration_expr = _DURATION_SQL if "duration" in columns else "NULL"
        hist_expr = (
            "(SELECT MAX(po.price_cents) FROM price_observations po "
            "WHERE po.site_name=seen_items.site_name AND po.video_id=seen_items.video_id "
            "AND julianday(po.observed_at)>=julianday(?) - ?)"
            if has_pricing and history_cap
            else "NULL"
        )
        reference_expr = (
            "CASE WHEN list_price_cents>current_price_cents AND current_price_cents>0 "
            f"THEN list_price_cents WHEN list_price_cents IS NULL AND {hist_expr} "
            "> current_price_cents "
            f"THEN {hist_expr} WHEN first_price_cents>current_price_cents "
            "THEN first_price_cents END"
            if has_pricing
            else "NULL"
        )
        basis_expr = (
            "CASE WHEN list_price_cents>current_price_cents AND current_price_cents>0 "
            f"THEN 'list_price' WHEN list_price_cents IS NULL AND {hist_expr} "
            "> current_price_cents "
            "THEN 'price_drop' WHEN first_price_cents>current_price_cents "
            "THEN 'below_first' END"
            if has_pricing
            else "NULL"
        )
        ref_params = (now.isoformat(), sale_lookback) * (3 if has_pricing and history_cap else 0)
        projection = ", ".join(base_cols)
        duplicate_expr = _DUPLICATE_SQL if has_pricing else "0"
        delivery_expr = (
            "EXISTS (SELECT 1 FROM failed_notifications f "
            "WHERE f.site_name=seen_items.site_name AND f.item_id=seen_items.item_id)"
            if delivery_cap
            else "0"
        )
        derived = (
            "SELECT "
            + projection
            + f", {price_expr} AS current_price_cents, {model_expr} AS pricing_model, "
            + f"{duration_expr} AS duration_seconds, {reference_expr} AS reference_cents, "
            + f"{basis_expr} AS sale_basis, {duplicate_expr} AS duplicate, "
            + f"{delivery_expr} AS delivery_failing FROM seen_items"
        )
        from_sql = f"({derived}) AS a"
        builder = QueryBuilder(from_sql, ("site_name", "item_id"))
        if state.q:
            builder.add_text_search(
                ("a.title", "a.description") if state.q_in == "desc" else ("a.title",), state.q
            )
        builder.add_in("a.site_name", state.site)
        builder.add_in("a.creator", state.creator)
        if "(none)" in state.type:
            typed = [value for value in state.type if value != "(none)"]
            if typed:
                builder.add_clause(
                    "(a.video_type IS NULL OR a.video_type IN ("
                    + ",".join("?" for _ in typed)
                    + "))",
                    typed,
                )
            else:
                builder.add_clause("a.video_type IS NULL")
        else:
            builder.add_in("a.video_type", state.type)
        if state.pricing != "all":
            builder.add_clause("a.pricing_model=?", (state.pricing,))
        if state.performer:
            marks = ",".join("?" for _ in state.performer)
            builder.add_clause(
                "EXISTS (SELECT 1 FROM json_each(CASE WHEN json_valid(a.performers) "
                f"THEN a.performers ELSE '[]' END) p WHERE p.value IN ({marks}))",
                state.performer,
            )
        if state.tag:
            marks = ",".join("?" for _ in state.tag)
            operator, threshold = (">=", len(state.tag)) if state.tag_mode == "all" else (">", 0)
            builder.add_clause(
                "(SELECT COUNT(DISTINCT t.value) FROM json_each(CASE WHEN json_valid(a.tags) "
                f"THEN a.tags ELSE '[]' END) t WHERE t.value IN ({marks})) {operator} ?",
                (*state.tag, threshold),
            )
        if state.notified == "yes":
            builder.add_clause("a.notified_at IS NOT NULL")
        if state.notified == "no":
            builder.add_clause("a.notified_at IS NULL")
        if state.dur_min is not None:
            builder.add_clause("a.duration_seconds>=?", (state.dur_min * 60,))
        if state.dur_max is not None:
            builder.add_clause("a.duration_seconds<=?", (state.dur_max * 60,))
        if state.age_min is not None:
            builder.add_clause("julianday('now')-julianday(a.first_seen_at)>=?", (state.age_min,))
        if state.age_max is not None:
            builder.add_clause(
                "julianday('now')-julianday(a.first_seen_at)<?", (state.age_max + 1,)
            )
        if state.seen_after:
            start, _ = date_range_bounds(state.seen_after, settings.display_timezone)
            builder.add_clause("julianday(a.first_seen_at)>=julianday(?)", (start,))
        if state.seen_before:
            _, end = date_range_bounds(state.seen_before, settings.display_timezone)
            builder.add_clause("julianday(a.first_seen_at)<julianday(?)", (end,))
        if state.price_min:
            builder.add_clause("a.current_price_cents>=?", (float(Decimal(state.price_min) * 100),))
        if state.price_below:
            builder.add_clause(
                "a.current_price_cents < ?", (float(Decimal(state.price_below) * 100),)
            )
        if state.delivery_failing and delivery_cap:
            builder.add_clause(
                "EXISTS (SELECT 1 FROM failed_notifications f WHERE f.site_name=a.site_name "
                "AND f.item_id=a.item_id)"
            )
        subscription_builder = copy.deepcopy(builder)
        if discount_min is not None and has_pricing:
            builder.add_clause(
                "a.pricing_model='per_video' AND a.reference_cents IS NOT NULL "
                "AND (100.0*(1.0-a.current_price_cents*1.0/a.reference_cents))>=? "
                "AND (?<>0 OR a.current_price_cents<a.reference_cents)",
                (discount_min, discount_min),
            )
            if state.sale_basis:
                builder.add_in("a.sale_basis", state.sale_basis)
        sorts = {
            key: SortSpec(expr, ADULT_SORT_DEFAULTS[key])
            for key, expr in {
                "title": "a.title COLLATE NOCASE",
                "site": "a.site_name COLLATE NOCASE",
                "people": "COALESCE(a.creator,(SELECT value FROM json_each("
                "CASE WHEN json_valid(a.performers) THEN a.performers ELSE '[]' END) "
                "LIMIT 1)) COLLATE NOCASE",
                "type": "a.video_type COLLATE NOCASE",
                "duration": "a.duration_seconds",
                "price": "a.current_price_cents",
                "reference": "a.reference_cents",
                "discount": "CASE WHEN a.pricing_model='subscription' THEN NULL "
                "WHEN a.reference_cents IS NOT NULL THEN "
                "100.0*(1.0-a.current_price_cents*1.0/a.reference_cents) END",
                "first_seen": "a.first_seen_at",
                "notified": "a.notified_at",
            }.items()
        }
        # The history expression parameters occur in the derived SELECT, before WHERE values.
        count_sql, count_params = builder.count_sql()
        count = int(database.execute(count_sql, (*ref_params, *count_params)).fetchone()[0])
        selected_sql, selected_params = builder.select_sql(
            ("a.*",),
            state.sort,
            state.direction,
            sorts,
            state.per_page,
            (state.page - 1) * state.per_page,
            ref_params,
        )
        page_rows = [
            _make_row(dict(row), has_pricing)
            for row in database.execute(selected_sql, selected_params).fetchall()
        ]
        for row in page_rows:
            row["duplicate"] = bool(row.get("duplicate"))
            row["reference_cents"] = row.get("reference_cents")
            row["sale_basis"] = row.get("sale_basis")
            checked = row.get("price_checked_at")
            try:
                checked_at = (
                    datetime.fromisoformat(str(checked).replace("Z", "+00:00")) if checked else None
                )
                if checked_at is None:
                    row["price_stale"] = (
                        row.get("pricing_model") == "per_video"
                        and row.get("current_price_cents") is not None
                    )
                else:
                    checked_at = (
                        checked_at.replace(tzinfo=UTC)
                        if checked_at.tzinfo is None
                        else checked_at.astimezone(UTC)
                    )
                    row["price_stale"] = checked_at < price_stale_before
            except ValueError:
                row["price_stale"] = True
            row["discount_pct"] = (
                (100 * (1 - row["current_price_cents"] / row["reference_cents"]))
                if row.get("reference_cents") is not None
                and row.get("reference_cents") != 0
                and row.get("current_price_cents") is not None
                else None
            )
            row["delivery_failing"] = bool(row.get("delivery_failing"))
        facet_data = facets
        subscription_count = 0
        if discount_min is not None and has_pricing:
            subscription_builder.add_clause("a.pricing_model='subscription'")
            subscription_sql, subscription_params = subscription_builder.count_sql()
            subscription_count = int(
                database.execute(subscription_sql, (*ref_params, *subscription_params)).fetchone()[
                    0
                ]
            )
        if subscription_count:
            notices.append(
                "Discount filters apply to per-video purchase sites only. "
                f"{subscription_count} subscription-site videos are not shown."
            )
        return {
            "rows": page_rows,
            "total": count,
            "sites": facet_data["sites"],
            "creators": facet_data["creators"],
            "performer_values": facet_data["performer_values"],
            "tag_values": facet_data["tag_values"],
            "types": facet_data["types"],
            "subscription_count": subscription_count,
            "notices": notices,
            "page": state.page,
            "per_page": state.per_page,
            "page_count": max(1, (count + state.per_page - 1) // state.per_page),
            "history_cap": history_cap,
            "pricing_cap": has_pricing,
            "delivery_cap": delivery_cap,
        }

    def get_facets(database: Any) -> dict[str, list[str]]:
        def distinct(sql: str) -> list[str]:
            return sorted(
                str(row[0]) for row in database.execute(sql).fetchall() if row[0] is not None
            )

        return {
            "sites": distinct("SELECT DISTINCT site_name FROM seen_items"),
            "creators": distinct("SELECT DISTINCT creator FROM seen_items")
            if "creator" in columns
            else [],
            "types": (
                distinct("SELECT DISTINCT video_type FROM seen_items")
                + (
                    ["(none)"]
                    if database.execute(
                        "SELECT 1 FROM seen_items WHERE video_type IS NULL LIMIT 1"
                    ).fetchone()
                    else []
                )
                if "video_type" in columns
                else []
            ),
            "performer_values": distinct(
                "SELECT DISTINCT p.value FROM seen_items s, json_each("
                "CASE WHEN json_valid(s.performers) THEN s.performers ELSE '[]' END) p"
            )
            if "performers" in columns
            else [],
            "tag_values": distinct(
                "SELECT DISTINCT t.value FROM seen_items s, json_each("
                "CASE WHEN json_valid(s.tags) THEN s.tags ELSE '[]' END) t"
            )
            if "tags" in columns
            else [],
        }

    facets, _ = source.read_cached("adult-facets", get_facets)
    for field, facet_name in (
        ("site", "sites"),
        ("creator", "creators"),
        ("performer", "performer_values"),
        ("tag", "tag_values"),
        ("type", "types"),
    ):
        allowed = set(facets[facet_name])
        values = getattr(state, field)
        dropped = [value for value in values if value not in allowed]
        if dropped:
            setattr(state, field, [value for value in values if value in allowed])
            notices.append(f"Invalid {field} value was ignored.")
    if not history_cap and "price_drop" in state.sale_basis:
        state.sale_basis.remove("price_drop")
        notices.append("Unavailable: price history is not available; sale_basis was ignored.")
    if state.delivery_failing and not delivery_cap:
        state.delivery_failing = False
        notices.append(
            "Unavailable: delivery status is not available; delivery_failing was ignored."
        )
    results, stale = source.read_cached("adult:" + urlencode(query.multi_items()), fetch)
    results = dict(results)
    results["notices"] = list(dict.fromkeys(results.get("notices", [])))
    if stale:
        results["notices"] = list(
            dict.fromkeys([*results["notices"], "Showing a possibly stale result."])
        )
    templates = cast(Jinja2Templates, request.app.state.templates)

    def query_url(**updates: str) -> str:
        values: dict[str, str | list[str]] = encode_adult_state(state, settings.default_page_size)
        values.update(updates)
        if values.get("page") == "1":
            values.pop("page", None)
        selected_sort = str(values.get("sort", state.sort))
        if selected_sort == "first_seen":
            values.pop("sort", None)
        if values.get("dir") == ADULT_SORT_DEFAULTS.get(selected_sort):
            values.pop("dir", None)
        return (
            f"{settings.root_path.rstrip('/')}/{settings.adult_tab_slug}?{canonical_query(values)}"
        )

    sort_links = {}
    for sort_name, natural in ADULT_SORT_DEFAULTS.items():
        direction = (
            ("asc" if state.direction == "desc" else "desc") if state.sort == sort_name else natural
        )
        sort_links[sort_name] = query_url(sort=sort_name, dir=direction, page="1")
    page_links = {
        "previous": query_url(page=str(max(1, state.page - 1))),
        "next": query_url(
            page=str(
                min(
                    max(1, (results["total"] + state.per_page - 1) // state.per_page),
                    state.page + 1,
                )
            )
        ),
    }
    tag_links: dict[str, str] = {}
    for tag_value in {tag for row in results["rows"] for tag in row["tag_values"]}:
        tag_values = list(query.getlist("tag"))
        if tag_value not in tag_values:
            tag_values.append(tag_value)
        params: dict[str, str | list[str]] = encode_adult_state(state, settings.default_page_size)
        params["tag"] = tag_values
        params.pop("page", None)
        params = dict(sorted(params.items()))
        tag_links[tag_value] = (
            f"{settings.root_path.rstrip('/')}/{settings.adult_tab_slug}?{canonical_query(params)}"
        )
    return templates.TemplateResponse(
        request,
        "adult/items.html",
        template_context(
            request,
            request.app.state.settings.adult_tab_label,
            results=results,
            settings=settings,
            state=state,
            age_options=sorted(AGE_OPTIONS | {settings.long_standing_days}),
            sort_links=sort_links,
            page_links=page_links,
            tag_links=tag_links,
            source_status=source_status.as_dict(),
            sort_key=state.sort,
            sort_direction=state.direction,
            presets=load_presets(
                settings.saved_views_path,
                "adult",
                root_path=settings.root_path,
                adult_slug=settings.adult_tab_slug,
            ),
            query_string=request.url.query,
        ),
    )


def adult_detail(request: Request) -> HTMLResponse:
    """Load one video description, tags, and grouped price history fragment."""
    # This fragment combines optional metadata and optional price history.
    # pylint: disable=too-many-locals,too-many-statements
    source = _source(request)
    site_name = request.query_params.get("site", "")
    item_id = request.query_params.get("item_id", "")
    if not site_name or not item_id:
        raise HTTPException(status_code=400)
    detail_state = parse_adult_state({"page": request.query_params.get("page", "1")})
    detail_page = detail_state.page
    detail_notices = detail_state.notices
    capabilities = source.status().capabilities
    detail_columns, _ = source.read_cached(
        "adult-columns",
        lambda database: {
            str(row[1]) for row in database.execute('PRAGMA table_info("seen_items")')
        },
    )
    optional_details = ("notified_at", "video_type", "duration", "creator", "performers")
    detail_projection = ", ".join(
        f'"{name}"' if name in detail_columns else f"NULL AS {name}" for name in optional_details
    )
    description_sql = "description" if "description" in capabilities else "'' AS description"
    tags_sql = "tags" if "tags" in capabilities else "'[]' AS tags"
    video_id_sql = "video_id" if "pricing" in capabilities else "NULL AS video_id"
    pricing_model_sql = "pricing_model" if "pricing" in capabilities else "NULL AS pricing_model"
    checked_sql = "price_checked_at" if "pricing" in capabilities else "NULL AS price_checked_at"
    scanned_sql = (
        "last_scanned_at" if "scan_timestamps" in capabilities else "NULL AS last_scanned_at"
    )

    def fetch(database: Any) -> dict[str, Any] | None:
        item = database.execute(
            f"SELECT site_name, first_seen_at, {detail_projection}, title, {description_sql}, "
            f"{tags_sql}, {video_id_sql}, {scanned_sql}, "
            f"{pricing_model_sql}, {checked_sql} "
            "FROM seen_items "
            "WHERE site_name=? AND item_id=?",
            (site_name, item_id),
        ).fetchone()
        if item is None:
            return None
        prices: list[dict[str, Any]] = []
        chart_prices: list[dict[str, Any]] = []
        total_prices = 0
        if "pricing" in capabilities and "price_history" in capabilities and item["video_id"]:
            total_prices = int(
                database.execute(
                    "SELECT COUNT(*) FROM price_observations WHERE site_name=? AND video_id=?",
                    (site_name, item["video_id"]),
                ).fetchone()[0]
            )
            observed_prices = [
                dict(row)
                for row in database.execute(
                    "SELECT observed_at, price_cents, list_price_cents, currency "
                    "FROM price_observations WHERE site_name=? AND video_id=? "
                    "ORDER BY observed_at DESC, id DESC LIMIT ? OFFSET ?",
                    (
                        site_name,
                        item["video_id"],
                        DETAIL_OBSERVATION_LIMIT,
                        (detail_page - 1) * DETAIL_OBSERVATION_LIMIT,
                    ),
                ).fetchall()
            ]
            prices = observed_prices
            chart_prices = [
                dict(row)
                for row in database.execute(
                    "SELECT observed_at, price_cents, list_price_cents, currency, id "
                    "FROM price_observations WHERE site_name=? AND video_id=? "
                    "ORDER BY observed_at ASC, id ASC",
                    (site_name, item["video_id"]),
                ).fetchall()
            ]
            prices_truncated = total_prices > DETAIL_OBSERVATION_LIMIT
        else:
            prices_truncated = False
        item_data = dict(item)
        item_data["tag_values"] = _json_list(item_data.get("tags"))
        item_data["performer_values"] = _json_list(item_data.get("performers"))
        return {
            "item": item_data,
            "prices": prices,
            "chart_prices": chart_prices,
            "prices_truncated": prices_truncated,
            "total_prices": total_prices,
        }

    result, _ = source.read_cached(
        unambiguous_cache_key("adult-detail", site_name, item_id, str(detail_page)), fetch
    )
    if result is None:
        raise HTTPException(status_code=404)
    prices = result["prices"]
    chart_prices = result.get("chart_prices", [])
    currencies = {str(row.get("currency") or "USD") for row in chart_prices}
    chart_currency = str(chart_prices[-1].get("currency") or "USD") if chart_prices else "USD"
    mixed_note = (
        f"Values are shown as {chart_currency}; this video's retained history includes "
        "multiple currencies."
        if len(currencies) > 1
        else ""
    )
    if result["item"].get("pricing_model") == "subscription":
        chart = PriceChart("subscription", chart_currency)
    elif "price_history" not in capabilities:
        chart = PriceChart("unavailable", chart_currency)
    else:
        chart = compute_price_chart(
            chart_prices,
            currency=chart_currency,
            display_timezone=request.app.state.settings.display_timezone,
            source="video",
            price_checked_at=result["item"].get("price_checked_at"),
            note=mixed_note,
        )
    templates = cast(Jinja2Templates, request.app.state.templates)
    total_prices = result["total_prices"]
    page_count = max(1, (total_prices + DETAIL_OBSERVATION_LIMIT - 1) // DETAIL_OBSERVATION_LIMIT)

    def detail_url(page: int) -> str:
        query_string = urlencode({"site": site_name, "item_id": item_id, "page": page})
        return f"{request.url.path}?{query_string}"

    context = template_context(
        request,
        result["item"]["title"],
        item=result["item"],
        prices=prices,
        prices_truncated=result["prices_truncated"],
        total_prices=total_prices,
        page=detail_page,
        page_count=page_count,
        page_size=DETAIL_OBSERVATION_LIMIT,
        page_links={
            "previous": detail_url(max(1, detail_page - 1)),
            "next": detail_url(min(page_count, detail_page + 1)),
        },
        notices=detail_notices,
        chart=chart,
        detail_dom_id=(
            request.headers.get("HX-Target", "")
            if re.fullmatch(r"adult-detail-\d+", request.headers.get("HX-Target", ""))
            else ""
        ),
        detail_colspan=(11 if "pricing" in capabilities else 9)
        + (1 if request.app.state.settings.adult_show_thumbnails else 0),
    )
    template_name = (
        "adult/detail.html"
        if request.headers.get("HX-Request", "").lower() == "true"
        else "adult/detail_page.html"
    )
    return templates.TemplateResponse(
        request,
        template_name,
        context,
    )


def _render_error(request: Request, reason: str) -> HTMLResponse:
    templates = cast(Jinja2Templates, request.app.state.templates)
    return templates.TemplateResponse(
        request,
        "adult/error.html",
        template_context(
            request,
            request.app.state.settings.adult_tab_label,
            source_status={"status": "incompatible", "reason": reason},
            notices=[reason],
        ),
        status_code=503,
    )


def _positive_int(value: str | None) -> int | None:
    try:
        number = int(value or "")
    except ValueError:
        return None
    return number if number >= 0 else None


def _positive_decimal(value: str | None) -> Decimal | None:
    try:
        number = Decimal(value or "")
    except InvalidOperation:
        return None
    return number if number >= 0 else None
