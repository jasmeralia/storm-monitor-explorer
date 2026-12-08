# pylint: disable=duplicate-code
"""Authenticated JSON API and exports for wishlist items."""

from __future__ import annotations

import json
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal, InvalidOperation
from typing import Any
from urllib.parse import urlencode

from fastapi import APIRouter, Request
from fastapi.responses import JSONResponse, Response
from starlette.requests import Request as StarletteRequest

from storm_monitor_explorer.web.exports import rows_to_csv
from storm_monitor_explorer.web.params import (
    encode_adult_state,
    encode_state,
    parse_adult_state,
    parse_discount_min,
    parse_wishlist_state,
)
from storm_monitor_explorer.web.presets import encode_trakt_state, parse_trakt_state
from storm_monitor_explorer.web.routes_adult import adult_view
from storm_monitor_explorer.web.routes_trakt import alerts as trakt_alerts_view
from storm_monitor_explorer.web.routes_trakt import watchlist
from storm_monitor_explorer.web.routes_wishlist_extra import changes as wishlist_changes_view
from storm_monitor_explorer.web.routes_wishlist_extra import lists as wishlist_lists_view
from storm_monitor_explorer.web.routes_wishlists import wishlist_items as wishlist_items_view

_VIEW_HANDLERS = {
    ("wishlists", "items"): ("/wishlists", wishlist_items_view),
    ("wishlists", "changes"): ("/wishlists/changes", wishlist_changes_view),
    ("wishlists", "lists"): ("/wishlists/lists", wishlist_lists_view),
    ("trakt", "items"): ("/trakt", watchlist),
    ("trakt", "alerts"): ("/trakt/alerts", trakt_alerts_view),
    ("adult", "items"): ("/" + "{adult_slug}", adult_view),
}


@dataclass(frozen=True)
class _ContextResponse:
    """Minimal response shape consumed by the normalized export adapter."""

    context: dict[str, Any]
    status_code: int
    headers: dict[str, str] = field(default_factory=dict)


class _ContextOnlyTemplates:  # pylint: disable=too-few-public-methods
    """Capture a route context without rendering HTML during export collection."""

    @staticmethod
    # pylint: disable=invalid-name
    def TemplateResponse(
        _request: Request,
        _template: str,
        context: dict[str, Any],
        status_code: int = 200,
    ) -> _ContextResponse:
        return _ContextResponse(context, status_code)


@dataclass(frozen=True)
class QueryResult:
    """Normalized query output shared by JSON and export adapters."""

    rows: list[dict[str, Any]]
    total: int
    page: int
    per_page: int
    notices: list[str]
    stale: bool = False


class SourceQueryError(Exception):
    """A retryable source failure translated consistently by API and export routes."""

    def __init__(self, status: str, reason: str, retryable: bool = False) -> None:
        super().__init__(reason)
        self.status = status
        self.reason = reason
        self.retryable = retryable


def _query_error_response(error: SourceQueryError) -> JSONResponse:
    response = JSONResponse(
        {
            "error": {
                "status": error.status,
                "reason": error.reason,
                "retryable": error.retryable,
            }
        },
        status_code=503,
    )
    if error.retryable:
        response.headers["Retry-After"] = "2"
    return response


def _view_context(  # pylint: disable=too-many-locals
    request: Request,
    tab: str,
    view: str,
    page: int | None = None,
    export_limit: int | None = None,
) -> dict[str, Any]:
    """Execute the HTML view's validated query path and return its template context."""
    path, handler = _VIEW_HANDLERS[(tab, view)]
    settings = request.app.state.settings
    if tab == "adult":
        path = "/" + settings.adult_tab_slug
    values = list(request.query_params.multi_items())
    if page is not None:
        values = [(key, value) for key, value in values if key != "page"]
        values.append(("page", str(page)))
    if export_limit is not None:
        values = [(key, value) for key, value in values if key not in {"page", "per_page"}]
        values.append(("page", "1"))
    child_scope = dict(request.scope)
    if export_limit is not None:
        child_state = dict(child_scope.get("state", {}))
        child_state["export_limit"] = export_limit
        child_scope["state"] = child_state
    export_state = dict(vars(request.app.state)["_state"])
    export_state["templates"] = _ContextOnlyTemplates()
    child_scope["app"] = type("ExportApp", (), {"state": type("ExportState", (), export_state)()})()
    child_scope["path"] = path
    child_scope["raw_path"] = path.encode()
    child_scope["query_string"] = urlencode(values, doseq=True).encode()
    child_request = StarletteRequest(child_scope, request.receive)
    response = handler(child_request)
    context = getattr(response, "context", None)
    if not isinstance(context, dict):
        raise SourceQueryError("unavailable", "The source view could not be rendered")
    if response.status_code == 503:
        source_status = context.get("source_status", {})
        state = source_status.get("state", "busy") if isinstance(source_status, dict) else "busy"
        notices = context.get("notices", [])
        reason = str(notices[-1]) if notices else "Source busy, retrying shortly."
        raise SourceQueryError(str(state), reason, retryable=state == "busy")
    return context


def _view_data(context: dict[str, Any], tab: str, view: str) -> QueryResult:
    """Normalize the existing HTML view context into the common API contract."""
    if tab == "wishlists" and view == "items":
        result = context["results"]
        rows, total, page, per_page = (
            result["items"],
            result["total"],
            result["page"],
            result["per_page"],
        )
    elif tab == "adult":
        result = context["results"]
        rows, total, page, per_page = (
            result["rows"],
            result["total"],
            result["page"],
            result["per_page"],
        )
    elif tab == "trakt" and view == "items":
        rows, total = context["rows"], context["total"]
        options = context["options"]
        page, per_page = options["page"], options["per_page"]
    else:
        rows, total = context["rows"], context["total"]
        page = int(context.get("page", 1))
        per_page = int(context.get("per_page", 50))
    notices = (
        result.get("notices", context.get("notices", []))
        if (tab == "wishlists" and view == "items") or tab == "adult"
        else context.get("notices", [])
    )
    if tab == "trakt" and view == "items":
        notices = list(context.get("notices", []))
    normalized_notices = list(notices)
    return QueryResult(
        [dict(row) for row in rows],
        int(total),
        int(page),
        int(per_page),
        normalized_notices,
        stale=any("stale" in notice.lower() for notice in normalized_notices),
    )


def _applied(request: Request, tab: str, view: str) -> dict[str, Any]:
    """Expose request query parameters in stable, multi-value preserving form."""
    # pylint: disable=too-many-branches,too-many-statements
    settings = request.app.state.settings
    raw = {key: request.query_params.getlist(key) for key in request.query_params}
    if (tab, view) == ("wishlists", "items"):
        wishlist_state = parse_wishlist_state(
            raw, settings.default_page_size, settings.max_page_size, settings.long_standing_days
        )
        return encode_state(wishlist_state, settings.default_page_size)
    if tab == "adult":
        adult_state = parse_adult_state(raw, settings.default_page_size, settings.max_page_size)
        return encode_adult_state(adult_state, settings.default_page_size)
    if tab == "trakt" and view == "items":
        trakt_state = parse_trakt_state(raw, settings.default_page_size, settings.max_page_size)
        return encode_trakt_state(trakt_state, settings.default_page_size)
    allowed: set[str]
    if (tab, view) == ("wishlists", "changes"):
        allowed = {
            "q",
            "type",
            "platform",
            "direction",
            "date_after",
            "date_before",
            "change_min",
            "change_max",
            "sort",
            "dir",
            "page",
            "per_page",
        }
    elif (tab, view) == ("wishlists", "lists"):
        allowed = {"q", "sort", "dir", "page", "per_page"}
    elif (tab, view) == ("trakt", "alerts"):
        allowed = {
            "q",
            "type",
            "quality",
            "date_after",
            "date_before",
            "price_below",
            "discount_min",
            "sort",
            "dir",
            "page",
            "per_page",
        }
    else:
        allowed = set()
    values: dict[str, Any] = {}
    for key, value in request.query_params.multi_items():
        if key not in allowed:
            continue
        if key == "direction" and value not in {"", "up", "down"}:
            continue
        if key == "dir" and value not in {"asc", "desc"}:
            continue
        if (
            key == "sort"
            and (tab, view) == ("wishlists", "lists")
            and value
            not in {
                "name",
                "platform",
                "items",
                "available",
                "on_sale",
                "unknown_price",
                "last_seen",
                "status",
            }
        ):
            continue
        if (
            key == "sort"
            and (tab, view) == ("wishlists", "changes")
            and value not in {"date", "platform", "name", "event", "change"}
        ):
            continue
        if (
            key == "sort"
            and (tab, view) == ("trakt", "alerts")
            and value not in {"notified_at", "title", "type", "quality", "price", "discount"}
        ):
            continue
        if key in {"date_after", "date_before"}:
            try:
                date.fromisoformat(value)
            except ValueError:
                continue
        if key in {"change_min", "change_max", "price_below"} and value:
            try:
                number = Decimal(value)
                if not number.is_finite() or (number <= 0 and key == "price_below"):
                    continue
            except (InvalidOperation, ValueError):
                continue
        if key == "discount_min" and value and parse_discount_min(value)[1]:
            continue
        if key == "page" and (not value.isdecimal() or int(value) < 1):
            continue
        if key == "per_page" and (not value.isdecimal() or int(value) not in {25, 50, 100, 250}):
            continue
        if key in values:
            if not isinstance(values[key], list):
                values[key] = [values[key]]
            values[key].append(value)
        else:
            values[key] = value
    return values


def _api_view(request: Request, tab: str, view: str) -> JSONResponse:
    try:
        context = _view_context(request, tab, view)
    except SourceQueryError as error:
        return _query_error_response(error)
    result = _view_data(context, tab, view)
    if tab == "wishlists" and view == "items":
        facets = {
            "platform": context["results"].get("platforms", []),
            "list": context["results"].get("lists", []),
            "format": context["results"].get("formats", []),
        }
        sort = {"key": context["state"].sort, "dir": context["state"].direction}
    elif tab == "adult":
        facets = {
            key: context["results"].get(key, [])
            for key in ("sites", "creators", "performers", "tags", "qualities", "types")
        }
        sort = {"key": context["sort_key"], "dir": context["sort_direction"]}
    elif tab == "trakt" and view == "items":
        options = context["options"]
        facets = {"type": ["movie", "show"], "quality": ["UHD", "HD", "SD"]}
        sort = {"key": options.get("sort", "age"), "dir": options.get("direction", "desc")}
    elif tab == "wishlists" and view == "changes":
        facets = {"platform": context.get("platforms", []), "list": context.get("lists", [])}
        sort = {"key": context["sort_key"], "dir": context["sort_direction"]}
    elif tab == "wishlists" and view == "lists":
        facets = context.get("facets", {})
        sort = {"key": context["sort_key"], "dir": context["sort_direction"]}
    elif tab == "trakt" and view == "alerts":
        facets = {"type": ["movie", "show"], "quality": ["UHD", "HD", "SD"]}
        sort = {
            "key": context.get("sort_key", "notified_at"),
            "dir": context.get("sort_direction", "desc"),
        }
    else:
        facets = {}
        sort = {
            "key": context.get("sort_key", "date"),
            "dir": context.get("sort_direction", "desc"),
        }
    source_status = context.get("source_status")
    if source_status is None:
        source_status = request.app.state.sources[tab].status().as_dict()
    response = JSONResponse(
        {
            "items": result.rows,
            "total": result.total,
            "page": result.page,
            "per_page": result.per_page,
            "sort": sort,
            "facets": facets,
            "source_status": source_status,
        },
        headers={
            "X-Notices": json.dumps(result.notices, separators=(",", ":")),
            "X-Result-Stale": str(result.stale).lower(),
        },
    )
    return response


def _export_view(request: Request, tab: str, view: str) -> tuple[dict[str, Any], bool]:
    """Collect the shared sorted HTML result in bounded pages up to the export cap."""
    # pylint: disable=too-many-locals
    cap = request.app.state.settings.export_max_rows
    source = request.app.state.sources.get(tab)
    if source is None:
        raise SourceQueryError("unavailable", "The configured source is unavailable")
    export_cache_key = (
        "full-export:"
        + tab
        + ":"
        + view
        + ":"
        + urlencode(
            sorted(
                (key, value)
                for key, value in request.query_params.multi_items()
                if key not in {"page", "per_page"}
            )
        )
    )
    if source.status().status == "busy":
        cached_export = source.reader.stale_result(export_cache_key)
        if not isinstance(cached_export, tuple):
            raise SourceQueryError("busy", "Source busy, retrying shortly.", retryable=True)
        cached_payload, cached_truncated = cached_export
        if not isinstance(cached_payload, dict):
            raise SourceQueryError("busy", "Source busy, retrying shortly.", retryable=True)
        stale_payload = dict(cached_payload)
        stale_payload["stale"] = True
        stale_payload["notices"] = [
            *stale_payload.get("notices", []),
            "Source busy, serving possibly stale cached export.",
        ]
        return stale_payload, bool(cached_truncated)
    with source.export_snapshot():
        first_context = _view_context(request, tab, view, export_limit=cap)
        first_result = _view_data(first_context, tab, view)
        rows = first_result.rows[:cap]
    columns = _EXPORT_COLUMNS[(tab, view)]
    safe_rows = []
    for row in rows:
        cooked = {column: row.get(column) for column in columns}
        if (tab, view) == ("wishlists", "items"):
            cooked["price_cents"] = row.get("known_price_cents")
        if tab == "adult":
            for field_name, json_name in (
                ("performer_values", "performers"),
                ("tag_values", "tags"),
            ):
                cooked[field_name] = row.get(field_name)
                if cooked[field_name] is None:
                    cooked[field_name] = _json_values(row.get(json_name))
        safe_rows.append(cooked)
    payload = {
        "items": safe_rows,
        "total": first_result.total,
        "exported": len(safe_rows),
        "notices": first_result.notices,
        "stale": first_result.stale,
        "page": 1,
        "per_page": len(safe_rows),
        "sort": {
            "key": request.query_params.get("sort", "default"),
            "dir": request.query_params.get("dir", "default"),
        },
        "facets": {},
        "source_status": source.status().as_dict(),
    }
    truncated = first_result.total > len(safe_rows)
    source.reader._cache_result(  # pylint: disable=protected-access
        export_cache_key, (payload, truncated)
    )
    return payload, truncated


def _json_values(value: Any) -> list[str]:
    """Decode a JSON list field for a safe, normalized export projection."""
    if not isinstance(value, str):
        return []
    try:
        parsed = json.loads(value)
    except json.JSONDecodeError:
        return []
    return (
        [str(item) for item in parsed if isinstance(item, str | int | float)]
        if isinstance(parsed, list)
        else []
    )


_EXPORT_COLUMNS = {
    ("wishlists", "items"): [
        "name",
        "platform",
        "wishlist_name",
        "wishlist_id",
        "item_id",
        "price_cents",
        "currency",
        "available",
        "age_days",
        "reference_cents",
        "discount_pct",
        "sale_basis",
        "last_seen",
        "product_url_safe",
    ],
    ("wishlists", "changes"): [
        "ts",
        "platform",
        "wishlist_id",
        "event_type",
        "item_id",
        "name",
        "from_price_cents",
        "to_price_cents",
        "change_pct",
    ],
    ("wishlists", "lists"): [
        "platform",
        "identifier",
        "name",
        "items",
        "available",
        "unknown_price",
        "on_sale",
        "last_seen",
        "stale",
        "status",
    ],
    ("trakt", "items"): [
        "trakt_id",
        "media_type",
        "title",
        "year",
        "quality",
        "price",
        "currency",
        "reference_price",
        "observed_at",
        "first_seen_at",
        "last_seen_at",
        "age_days",
        "discount_pct",
        "status_label",
        "monitor_sale",
    ],
    ("trakt", "alerts"): [
        "notified_at",
        "title",
        "quality",
        "price",
        "original_price",
        "media_type",
        "trakt_id",
        "discount_pct",
        "special",
    ],
    ("adult", "items"): [
        "site_name",
        "item_id",
        "title",
        "url_safe",
        "first_seen_at",
        "notified_at",
        "duration",
        "current_price_cents",
        "video_type",
        "creator",
        "performer_values",
        "tag_values",
        "age_days",
        "discount_pct",
        "pricing_model",
    ],
}


def _export_response(request: Request, tab: str, view: str, fmt: str) -> Response:
    try:
        payload, truncated = _export_view(request, tab, view)
    except SourceQueryError as error:
        return _query_error_response(error)
    filename = {
        ("wishlists", "items"): "wishlist-items",
        ("wishlists", "changes"): "wishlist-changes",
        ("wishlists", "lists"): "wishlist-lists",
        ("trakt", "items"): "trakt-items",
        ("trakt", "alerts"): "trakt-alerts",
        ("adult", "items"): request.app.state.settings.adult_tab_slug + "-items",
    }[(tab, view)]
    headers = {
        "X-Export-Truncated": str(truncated).lower(),
        "X-Result-Stale": str(bool(payload.get("stale"))).lower(),
        "X-Notices": json.dumps(payload.get("notices", []), separators=(",", ":")),
        "Content-Disposition": f'attachment; filename="{filename}.{fmt}"',
        "Cache-Control": "no-store",
    }
    if fmt == "json":
        public_payload = {key: value for key, value in payload.items() if key != "notices"}
        return JSONResponse({**public_payload, "truncated": truncated}, headers=headers)
    rows = []
    for row in payload["items"]:
        cooked = dict(row)
        for key in ("performer_values", "tag_values"):
            if isinstance(cooked.get(key), list):
                cooked[key] = "; ".join(str(value) for value in cooked[key])
        rows.append(cooked)
    return Response(
        rows_to_csv(rows, _EXPORT_COLUMNS[(tab, view)]),
        media_type="text/csv; charset=utf-8",
        headers=headers,
    )


router = APIRouter()


@router.get("/api/v1/trakt/items")
def trakt_items_api(request: Request) -> JSONResponse:
    """Return the HTML watchlist view data with its shared filters and sort."""
    return _api_view(request, "trakt", "items")


@router.get("/trakt/items.json")
def trakt_export_json(request: Request) -> Response:
    return _export_response(request, "trakt", "items", "json")


@router.get("/trakt/items.csv")
def trakt_export_csv(request: Request) -> Response:
    return _export_response(request, "trakt", "items", "csv")


def adult_items_api(request: Request) -> JSONResponse:
    """Return rows generated by the complete adult HTML filter pipeline."""
    return _api_view(request, "adult", "items")


@router.get("/api/v1/trakt/alerts")
def trakt_alerts_api(request: Request) -> JSONResponse:
    """Return notification rows generated by the HTML feed's full filters."""
    return _api_view(request, "trakt", "alerts")


@router.get("/api/v1/wishlists/items")
def wishlist_items_api(request: Request) -> JSONResponse:
    """Return the same filtered, sorted and paged rows as the HTML view."""
    return _api_view(request, "wishlists", "items")


@router.get("/wishlists/items.json")
def wishlist_export_json(request: Request) -> Response:
    """Export all matching items up to EXPORT_MAX_ROWS as JSON."""
    return _export_response(request, "wishlists", "items", "json")


@router.get("/wishlists/items.csv")
def wishlist_export_csv(request: Request) -> Response:
    """Export all matching items as formula-safe CSV."""
    return _export_response(request, "wishlists", "items", "csv")


@router.get("/api/v1/wishlists/changes")
def wishlist_changes_api(request: Request) -> JSONResponse:
    return _api_view(request, "wishlists", "changes")


@router.get("/api/v1/wishlists/lists")
def wishlist_lists_api(request: Request) -> JSONResponse:
    return _api_view(request, "wishlists", "lists")


@router.get("/wishlists/changes.json")
def wishlist_changes_export_json(request: Request) -> Response:
    return _export_response(request, "wishlists", "changes", "json")


@router.get("/wishlists/changes.csv")
def wishlist_changes_export_csv(request: Request) -> Response:
    return _export_response(request, "wishlists", "changes", "csv")


@router.get("/wishlists/lists.json")
def wishlist_lists_export_json(request: Request) -> Response:
    return _export_response(request, "wishlists", "lists", "json")


@router.get("/wishlists/lists.csv")
def wishlist_lists_export_csv(request: Request) -> Response:
    return _export_response(request, "wishlists", "lists", "csv")


@router.get("/trakt/alerts.json")
def trakt_alerts_export_json(request: Request) -> Response:
    return _export_response(request, "trakt", "alerts", "json")


@router.get("/trakt/alerts.csv")
def trakt_alerts_export_csv(request: Request) -> Response:
    return _export_response(request, "trakt", "alerts", "csv")
