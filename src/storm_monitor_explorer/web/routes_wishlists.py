"""Wishlists Items HTML route and HTMX table responses."""

from __future__ import annotations

import sqlite3
from datetime import UTC, datetime

from fastapi import APIRouter, Request
from fastapi.responses import HTMLResponse
from starlette.templating import Jinja2Templates

from storm_monitor_explorer.config import Settings
from storm_monitor_explorer.security.csrf import csrf_token
from storm_monitor_explorer.sources.base import SQLiteSource
from storm_monitor_explorer.sources.wishlists import (
    wishlist_age_map,
    wishlist_items_page,
    wishlist_reference_map,
    wishlist_sale_anchor,
    wishlist_sale_map,
)
from storm_monitor_explorer.web.params import (
    SORT_DEFAULTS_BY_TAB,
    WishlistFilterState,
    canonical_query,
    encode_state,
    parse_wishlist_state,
)
from storm_monitor_explorer.web.presets import load_presets

router = APIRouter()


def _params(request: Request) -> dict[str, list[str]]:
    values: dict[str, list[str]] = {}
    for key, value in request.query_params.multi_items():
        values.setdefault(key, []).append(value)
    return values


def _query_url(state: WishlistFilterState, settings: Settings) -> str:
    query = encode_state(state, settings.default_page_size)
    if state.per_page != settings.default_page_size:
        query["per_page"] = str(state.per_page)
    else:
        query.pop("per_page", None)
    root = settings.root_path.rstrip("/")
    encoded = canonical_query(query)
    return root + "/wishlists" + (f"?{encoded}" if encoded else "")


def _sort_urls(state: WishlistFilterState, settings: Settings) -> dict[str, str]:
    urls: dict[str, str] = {}
    for key, natural_direction in SORT_DEFAULTS_BY_TAB["wishlists"].items():
        next_state = WishlistFilterState(**{**state.__dict__, "notices": list(state.notices)})
        if state.sort == key:
            next_state.direction = "asc" if state.direction == "desc" else "desc"
        else:
            next_state.sort = key
            next_state.direction = natural_direction
        next_state.page = 1
        urls[key] = _query_url(next_state, settings)
    return urls


def _page_url(state: WishlistFilterState, settings: Settings, page: int) -> str:
    next_state = WishlistFilterState(**{**state.__dict__, "notices": list(state.notices)})
    next_state.page = page
    return _query_url(next_state, settings)


@router.get("/wishlists", response_class=HTMLResponse)
def wishlist_items(request: Request) -> HTMLResponse:
    """Render filtered wishlist items, or just the HTMX table fragment."""
    # The route coordinates status, cache and response branches in one request scope.
    # pylint: disable=too-many-locals
    source: SQLiteSource | None = request.app.state.sources.get("wishlists")
    assert source is not None  # `require_usable_source` gates this route before dispatch.
    settings: Settings = request.app.state.settings
    state = parse_wishlist_state(
        _params(request),
        default_page_size=settings.default_page_size,
        max_page_size=settings.max_page_size,
        long_standing_days=settings.long_standing_days,
    )
    export_limit = getattr(request.state, "export_limit", None)
    if isinstance(export_limit, int):
        state.per_page = export_limit
    templates: Jinja2Templates = request.app.state.templates
    source_status = source.status()
    if state.changed_within is not None and "events" not in source_status.capabilities:
        state.changed_within = None
        state.notices.append("changed_within requires event history and was ignored.")
    if source_status.status == "incompatible":
        context = {
            "request": request,
            "root_path": settings.root_path.rstrip("/"),
            "title": "Wishlists",
            "source_status": source_status.as_dict(),
            "sources": request.app.state.sources,
            "settings": settings,
            "notices": state.notices,
            "csrf_token": csrf_token(request),
        }
        return templates.TemplateResponse(request, "wishlists/error.html", context, status_code=503)
    if source_status.status == "unavailable":
        context = {
            "request": request,
            "root_path": settings.root_path.rstrip("/"),
            "title": "Wishlists",
            "source_status": source_status.as_dict(),
            "sources": request.app.state.sources,
            "settings": settings,
            "notices": [*state.notices, source_status.reason],
            "csrf_token": csrf_token(request),
        }
        return templates.TemplateResponse(request, "wishlists/error.html", context, status_code=503)

    resolver = request.app.state.wishlist_resolver
    now = datetime.now(UTC)
    query_key = _query_url(state, settings)

    def fetch(database: sqlite3.Connection) -> dict[str, object]:
        reference_map, _ = source.read_cached(
            "wishlist-reference-map",
            lambda connection: wishlist_reference_map(connection, resolver),
        )
        age_map, _ = source.read_cached("wishlist-age-map", wishlist_age_map)
        sale_map_key = f"wishlist-sale-map:{settings.wishlist_sale_lookback_days}"
        sale_map, _ = source.read_cached(
            sale_map_key,
            lambda connection: wishlist_sale_map(
                connection,
                wishlist_sale_anchor(connection, now),
                settings.wishlist_sale_lookback_days,
            ),
        )
        return wishlist_items_page(
            database, state, resolver, settings, now, reference_map, age_map, sale_map
        )

    try:
        results, stale_cache = source.read_cached(
            query_key, fetch, force_read=source_status.status == "busy"
        )
    except sqlite3.OperationalError as exc:
        if "locked" not in str(exc).lower() and "busy" not in str(exc).lower():
            raise
        context = {
            "request": request,
            "root_path": settings.root_path.rstrip("/"),
            "title": "Wishlists",
            "source_status": source_status.as_dict(),
            "sources": request.app.state.sources,
            "settings": settings,
            "notices": [*state.notices, "Source busy, retrying shortly."],
            "retry_url": query_key,
            "csrf_token": csrf_token(request),
        }
        response = templates.TemplateResponse(
            request, "wishlists/error.html", context, status_code=503
        )
        response.headers["Retry-After"] = "2"
        return response
    results = dict(results)
    current_notices = list(state.notices)
    if source_status.status == "degraded":
        degraded_notice = source_status.reason or "Some optional wishlist features are unavailable."
        if source_status.missing_features:
            degraded_notice += (
                " Missing capabilities: " + ", ".join(source_status.missing_features) + "."
            )
        current_notices.append(degraded_notice)
    if stale_cache:
        current_notices.append(
            source.reader.last_degraded_reason or "Showing a possibly stale result."
        )
    results["notices"] = list(dict.fromkeys(current_notices))
    context = {
        "request": request,
        "root_path": settings.root_path.rstrip("/"),
        "title": "Wishlists",
        "state": state,
        "results": results,
        "history_available": "history" in source_status.capabilities,
        "source_status": source_status.as_dict(),
        "sources": request.app.state.sources,
        "settings": settings,
        "sort_urls": _sort_urls(state, settings),
        "current_url": query_key,
        "query_string": request.url.query,
        "csrf_token": csrf_token(request),
        "previous_url": _page_url(state, settings, state.page - 1),
        "next_url": _page_url(state, settings, state.page + 1),
        "presets": load_presets(
            settings.saved_views_path,
            "wishlists",
            root_path=settings.root_path,
            adult_slug=settings.adult_tab_slug,
        ),
    }
    template = (
        "partials/wishlist_items.html"
        if request.headers.get("HX-Request") == "true"
        else "wishlists/items.html"
    )
    return templates.TemplateResponse(request, template, context)
