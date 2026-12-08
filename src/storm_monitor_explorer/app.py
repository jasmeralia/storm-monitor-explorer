"""FastAPI application factory and public routes."""

from __future__ import annotations

import logging
import secrets
import sqlite3
import time
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime
from pathlib import Path
from zoneinfo import ZoneInfo

from argon2 import PasswordHasher
from fastapi import Depends, FastAPI, HTTPException, Request
from fastapi.responses import HTMLResponse, JSONResponse, PlainTextResponse
from fastapi.staticfiles import StaticFiles
from starlette.middleware.sessions import SessionMiddleware
from starlette.responses import Response
from starlette.templating import Jinja2Templates

from storm_monitor_explorer.config import Settings
from storm_monitor_explorer.db.mounts import has_hot_rollback_journal
from storm_monitor_explorer.logging import RequestLoggingMiddleware, configure_logging
from storm_monitor_explorer.security.auth import (
    AuthenticationMiddleware,
    get_account,
    get_login,
    post_change_password,
    post_login,
    post_logout,
)
from storm_monitor_explorer.security.csrf import csrf_token
from storm_monitor_explorer.security.headers import SecurityHeadersMiddleware
from storm_monitor_explorer.security.ratelimit import LoginRateLimiter
from storm_monitor_explorer.sources.registry import build_registry
from storm_monitor_explorer.sources.wishlists import (
    WishlistNameResolver,
    wishlist_age_map,
    wishlist_reference_map,
    wishlist_sale_anchor,
    wishlist_sale_map,
)
from storm_monitor_explorer.web.context import template_context
from storm_monitor_explorer.web.routes_adult import adult_detail, adult_view
from storm_monitor_explorer.web.routes_api import _export_response, adult_items_api
from storm_monitor_explorer.web.routes_api import router as api_router
from storm_monitor_explorer.web.routes_trakt import router as trakt_router
from storm_monitor_explorer.web.routes_wishlist_extra import router as wishlist_extra_router
from storm_monitor_explorer.web.routes_wishlists import router as wishlist_router

ROOT = Path(__file__).parent


class SourceStatusError(Exception):
    """Raised when a route's configured source cannot serve requests."""

    def __init__(self, key: str, status: str, reason: str) -> None:
        self.key = key
        self.status = status
        self.reason = reason


def _wishlist_hue(value: object) -> str:
    """Map a wishlist name to one of 24 stable palette classes."""
    hashed = 5381
    for character in str(value):
        hashed = (((hashed << 5) + hashed) ^ ord(character)) & 0xFFFFFFFF
    return f"hue-{hashed % 24}"


def require_usable_source(request: Request) -> None:
    """Gate source-backed routes centrally before they query a missing or bad DB."""
    path = request.scope.get("path", request.url.path)
    root = (request.scope.get("root_path", "") or request.app.state.settings.root_path).rstrip("/")
    if root and (path == root or path.startswith(root + "/")):
        path = path[len(root) :] or "/"
    adult_path = request.app.state.settings.adult_tab_slug
    segments = [part for part in path.split("/") if part]
    if segments[:3] == ["api", "v1", "wishlists"] or segments[:1] == ["wishlists"]:
        source_key = "wishlists"
    elif segments[:3] == ["api", "v1", "trakt"] or segments[:1] == ["trakt"]:
        source_key = "trakt"
    elif segments[:1] == [adult_path] or (
        segments[:2] == ["api", "v1"] and segments[2:3] == [adult_path]
    ):
        source_key = "adult"
    else:
        return
    source = request.app.state.sources.get(source_key)
    if source is None:
        raise HTTPException(status_code=404)
    status = source.status()
    if status.status in {"unavailable", "incompatible"}:
        raise SourceStatusError(source_key, status.status, status.reason)


def create_app(settings: Settings | None = None) -> FastAPI:
    """Build the ASGI app with its validated settings and middleware."""
    # pylint: disable=too-many-locals,too-many-statements
    app_settings = settings or Settings()
    configure_logging(app_settings.log_level, app_settings.log_format)

    @asynccontextmanager
    async def lifespan(_app: FastAPI) -> AsyncIterator[None]:
        """Warm wishlist maps before the first request is served."""
        warm_wishlist_maps()
        yield

    app = FastAPI(
        title="Storm Monitor Explorer",
        docs_url=None,
        redoc_url=None,
        dependencies=[Depends(require_usable_source)],
        lifespan=lifespan,
    )
    app.state.settings = app_settings
    app.state.started_at = time.time()
    app.state.dummy_password_hash = PasswordHasher().hash(secrets.token_urlsafe(32))
    app.state.login_limiter = LoginRateLimiter(
        limit=app_settings.login_rate_limit_count,
        window_seconds=app_settings.login_rate_limit_window_seconds,
        global_limit=app_settings.login_global_rate_limit,
    )
    app.state.sources = build_registry(app_settings)
    templates = Jinja2Templates(directory=str(ROOT / "templates"))
    templates.env.filters["money"] = lambda cents: (
        f"${int(cents) / 100:,.2f}" if cents is not None else "—"
    )
    templates.env.filters["local_dt"] = lambda value: _local_datetime(
        value, app_settings.display_timezone
    )
    templates.env.filters["wishlist_hue"] = _wishlist_hue
    app.state.templates = templates
    app.state.wishlist_resolver = WishlistNameResolver(
        overrides=app_settings.wishlist_name_overrides,
        config_path=app_settings.wishlist_config_path,
        url_templates=app_settings.wishlist_url_templates,
    )

    def warm_wishlist_maps() -> None:
        """Warm expensive wishlist maps when the configured source can be read."""
        source = app.state.sources.get("wishlists")
        if source is None:
            return
        try:
            if source.status().status not in {"ok", "ok_unrecognized", "degraded"}:
                return
        except Exception:  # pylint: disable=broad-except
            logging.getLogger(__name__).exception("Wishlist cache warm-up status check failed")
            return
        warmups = (
            (
                "reference map",
                "wishlist-reference-map",
                lambda database: wishlist_reference_map(database, app.state.wishlist_resolver),
            ),
            ("age map", "wishlist-age-map", wishlist_age_map),
            (
                "sale map",
                f"wishlist-sale-map:{app_settings.wishlist_sale_lookback_days}",
                lambda database: wishlist_sale_map(
                    database,
                    wishlist_sale_anchor(database, datetime.now(UTC)),
                    app_settings.wishlist_sale_lookback_days,
                ),
            ),
        )
        for label, key, operation in warmups:
            try:
                source.read_cached(key, operation)
            except Exception:  # pylint: disable=broad-except
                logging.getLogger(__name__).exception("Wishlist %s warm-up failed", label)

    @app.exception_handler(SourceStatusError)
    async def source_status_error(request: Request, error: SourceStatusError) -> Response:
        """Render the established source panel or a structured API error."""
        path = request.scope.get("path", request.url.path)
        root = (request.scope.get("root_path", "") or app_settings.root_path).rstrip("/")
        if root and (path == root or path.startswith(root + "/")):
            path = path[len(root) :] or "/"
        if path.startswith("/api/v1/") or path.endswith((".json", ".csv")):
            return JSONResponse(
                {"error": {"status": error.status, "reason": error.reason}}, status_code=503
            )
        if error.key == "trakt":
            return templates.TemplateResponse(
                request,
                "trakt/error.html",
                template_context(request, "Trakt", reason=error.reason, status=error.status),
                status_code=503,
            )
        source_status = app.state.sources[error.key].status().as_dict()
        error_template = "adult/error.html" if error.key == "adult" else "wishlists/error.html"
        return templates.TemplateResponse(
            request,
            error_template,
            {
                "request": request,
                "title": app_settings.adult_tab_label if error.key == "adult" else "Wishlists",
                "root_path": app_settings.root_path.rstrip("/"),
                "source_status": source_status,
                "sources": app.state.sources,
                "settings": app_settings,
                "notices": [error.reason],
            },
            status_code=503,
        )

    @app.exception_handler(sqlite3.OperationalError)
    async def database_operational_error(
        request: Request, error: sqlite3.OperationalError
    ) -> Response:
        """Turn SQLite query failures into the standard source error response."""
        message = str(error).lower()
        path = request.scope.get("path", request.url.path)
        root = (request.scope.get("root_path", "") or app_settings.root_path).rstrip("/")
        if root and (path == root or path.startswith(root + "/")):
            path = path[len(root) :] or "/"
        segments = [part for part in path.split("/") if part]
        if segments[:3] == ["api", "v1", "trakt"] or segments[:1] == ["trakt"]:
            source_key = "trakt"
        elif segments[:1] == [app_settings.adult_tab_slug] or (
            segments[:2] == ["api", "v1"] and segments[2:3] == [app_settings.adult_tab_slug]
        ):
            source_key = "adult"
        else:
            source_key = "wishlists"
        source = app.state.sources.get(source_key)
        is_hot_journal = (
            "readonly" in message
            and source is not None
            and has_hot_rollback_journal(source.definition.path)
        )
        is_timeout = "interrupted" in message
        is_busy = "busy" in message or "locked" in message
        if not is_timeout and not is_busy and not is_hot_journal:
            logging.getLogger(__name__).error(
                "SQLite source query failed",
                exc_info=(type(error), error, error.__traceback__),
            )
            reason = "Source unavailable."
            if path.startswith("/api/") or path.endswith((".json", ".csv")):
                return JSONResponse(
                    {
                        "error": {
                            "status": "unavailable",
                            "reason": reason,
                            "retryable": False,
                        }
                    },
                    status_code=503,
                )
            title = app_settings.adult_tab_label if source_key == "adult" else source_key.title()
            return templates.TemplateResponse(
                request,
                "wishlists/error.html",
                {
                    "request": request,
                    "title": title,
                    "root_path": app_settings.root_path.rstrip("/"),
                    "settings": app_settings,
                    "sources": app.state.sources,
                    "csrf_token": csrf_token(request),
                    "source_status": {"status": "unavailable", "reason": reason},
                    "notices": [reason],
                },
                status_code=503,
            )
        degraded = is_hot_journal
        reason = (
            "Recovery pending; the monitor must reopen the database."
            if degraded
            else "Query timed out, retry shortly."
            if is_timeout
            else "Source busy, retrying shortly."
        )
        status = "degraded" if degraded else "timeout" if is_timeout else "busy"
        if path.startswith("/api/") or path.endswith((".json", ".csv")):
            response = JSONResponse(
                {
                    "error": {
                        "status": status,
                        "reason": reason,
                        "retryable": True,
                    }
                },
                status_code=503,
            )
            response.headers["Retry-After"] = "2"
            return response
        title = app_settings.adult_tab_label if source_key == "adult" else source_key.title()
        html_response = templates.TemplateResponse(
            request,
            "wishlists/error.html",
            template_context(
                request,
                title,
                source_status={"status": status, "reason": reason},
                notices=[reason],
                retry_url=str(request.url),
            ),
            status_code=503,
        )
        html_response.headers["Retry-After"] = "2"
        return html_response

    secret = app_settings.session_secret
    if not secret:
        logging.getLogger(__name__).warning(
            "SESSION_SECRET is not configured; generated a per-process key. "
            "Sessions will not survive restarts."
        )
    session_secret = secret if secret else secrets.token_urlsafe(32)
    app.add_middleware(AuthenticationMiddleware)
    app.add_middleware(RequestLoggingMiddleware)
    app.add_middleware(
        SessionMiddleware,
        secret_key=session_secret,
        max_age=app_settings.session_max_age_hours * 60 * 60,
        same_site="strict",
        https_only=app_settings.cookie_secure,
        session_cookie="session",
        path=app_settings.root_path or "/",
    )
    app.add_middleware(SecurityHeadersMiddleware)

    @app.get("/healthz")
    async def health() -> JSONResponse:
        """Public liveness check that does not inspect configured sources."""
        return JSONResponse({"status": "ok"})

    @app.get("/robots.txt")
    async def robots() -> PlainTextResponse:
        """Disallow indexing of the private application."""
        return PlainTextResponse("User-agent: *\nDisallow: /\n")

    @app.get("/login", response_class=HTMLResponse)
    async def login(request: Request) -> HTMLResponse:
        return await get_login(request)

    @app.post("/login")
    async def login_submit(request: Request) -> Response:
        return await post_login(request)

    @app.post("/logout")
    async def logout(request: Request) -> Response:
        return await post_logout(request)

    @app.get("/account", response_class=HTMLResponse)
    async def account(request: Request) -> Response:
        return await get_account(request)

    @app.post("/account/password")
    async def change_account_password(request: Request) -> Response:
        return await post_change_password(request)

    @app.get("/")
    async def index(request: Request) -> HTMLResponse:
        return templates.TemplateResponse(
            request,
            "home.html",
            {
                "request": request,
                "title": "Home",
                "root_path": app_settings.root_path.rstrip("/"),
                "sources": app.state.sources,
                "settings": app_settings,
                "csrf_token": "" if app_settings.auth_mode == "none" else csrf_token(request),
            },
        )

    @app.get("/status")
    @app.get("/api/v1/status")
    def readiness(request: Request) -> Response:
        """Authenticated readiness details for all configured sources."""
        source_statuses = {
            key: source.status().as_dict() for key, source in app.state.sources.items()
        }
        failed_statuses = {"incompatible", "unavailable"}
        source_states = [item["status"] for item in source_statuses.values()]
        http_status = (
            503
            if "busy" in source_states or all(state in failed_statuses for state in source_states)
            else 200
        )
        payload = {
            "app_version": app_settings.app_version,
            "uptime_seconds": int(time.time() - app.state.started_at),
            "auth_mode": app_settings.auth_mode,
            "sources": source_statuses,
        }
        if "text/html" in request.headers.get("accept", ""):
            html_source_statuses = {}
            for key, source_status in source_statuses.items():
                html_status = {**source_status, "schema": dict(source_status["schema"])}
                html_status["schema"]["missing_features_display"] = [
                    f"{feature}: {', '.join(columns)}"
                    for feature, columns in html_status["schema"]["missing_features"].items()
                ]
                stale_display = []
                for collection, count in html_status["stale_collections"].items():
                    if key == "wishlists" and "/" in collection:
                        platform, identifier = collection.split("/", maxsplit=1)
                        name = app.state.wishlist_resolver.resolve(platform, identifier)
                        label = f"{key} · {name}"
                    else:
                        label = f"{key} · {collection}"
                    stale_display.append(f"{label}: {count}")
                html_status["stale_collections_display"] = stale_display
                html_source_statuses[key] = html_status
            return templates.TemplateResponse(
                request,
                "status.html",
                {
                    "request": request,
                    "title": "Status",
                    "root_path": app_settings.root_path.rstrip("/"),
                    "settings": app_settings,
                    "sources": app.state.sources,
                    "source_statuses": html_source_statuses,
                    "app_version": app_settings.app_version,
                    "uptime_seconds": payload["uptime_seconds"],
                    "auth_mode": app_settings.auth_mode,
                    "csrf_token": csrf_token(request),
                },
                status_code=http_status,
            )
        return JSONResponse(payload, status_code=http_status)

    app.include_router(wishlist_router)
    app.include_router(wishlist_extra_router)
    app.include_router(trakt_router)
    app.include_router(api_router)

    app.add_api_route(
        f"/api/v1/{app_settings.adult_tab_slug}/items", adult_items_api, methods=["GET"]
    )

    def adult_export_csv(request: Request) -> Response:
        return _export_response(request, "adult", "items", "csv")

    def adult_export_json(request: Request) -> Response:
        return _export_response(request, "adult", "items", "json")

    app.add_api_route(f"/{app_settings.adult_tab_slug}", adult_view, methods=["GET"])
    app.add_api_route(f"/{app_settings.adult_tab_slug}/detail", adult_detail, methods=["GET"])
    app.add_api_route(
        f"/{app_settings.adult_tab_slug}/items.csv",
        adult_export_csv,
        methods=["GET"],
    )
    app.add_api_route(
        f"/{app_settings.adult_tab_slug}/items.json",
        adult_export_json,
        methods=["GET"],
    )
    app.mount("/static", StaticFiles(directory=str(ROOT / "static")), name="static")
    return app


def _local_datetime(value: object, timezone_name: str) -> str:
    """Format a stored UTC timestamp in the configured display zone, safely."""
    if not value:
        return "—"
    try:
        parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
        if parsed.tzinfo is None:
            parsed = parsed.replace(tzinfo=UTC)
        return parsed.astimezone(ZoneInfo(timezone_name)).strftime("%Y-%m-%d %H:%M %Z")
    except (ValueError, OverflowError):
        return "—"
