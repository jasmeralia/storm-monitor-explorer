"""Single-user password authentication and signed session middleware."""

# pylint: disable=too-few-public-methods

from __future__ import annotations

import hmac
import time
from html import escape
from urllib.parse import quote

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError
from fastapi import Request
from starlette.concurrency import run_in_threadpool
from starlette.middleware.base import BaseHTTPMiddleware, RequestResponseEndpoint
from starlette.responses import HTMLResponse, JSONResponse, RedirectResponse, Response

from storm_monitor_explorer.security.csrf import csrf_token
from storm_monitor_explorer.security.ratelimit import LoginRateLimiter


class AuthenticationMiddleware(BaseHTTPMiddleware):
    """Require a successful session on every route except the explicit public set."""

    async def dispatch(self, request: Request, call_next: RequestResponseEndpoint) -> Response:
        settings = request.app.state.settings
        path = request.url.path
        root = (request.scope.get("root_path", "") or settings.root_path).rstrip("/")
        route_path = path[len(root) :] if root and path.startswith(root + "/") else path
        issued_at = request.session.get("issued_at")
        max_age_seconds = settings.session_max_age_hours * 3600
        if request.session.get("authenticated") and (
            not isinstance(issued_at, int | float) or time.time() - issued_at >= max_age_seconds
        ):
            request.session.clear()
        public = (
            route_path in {"/login", "/healthz", "/robots.txt"}
            or route_path.startswith("/static/")
            or (settings.health_detail_public and route_path in {"/status", "/api/v1/status"})
        )
        if (
            settings.auth_mode == "password"
            and not public
            and not request.session.get("authenticated")
        ):
            if (
                route_path.startswith("/api/")
                or route_path.endswith((".json", ".csv"))
                or "application/json" in request.headers.get("accept", "")
            ):
                return JSONResponse({"detail": "authentication required"}, status_code=401)
            destination = f"{root}/login?next={quote(root + route_path, safe='')}"
            return RedirectResponse(destination, status_code=303)
        return await call_next(request)


def login_page(
    token: str, error: str = "", root_path: str = "", next_path: str = ""
) -> HTMLResponse:
    """Render a small escaped login form."""
    escaped_error = '<p role="alert">Invalid username or password.</p>' if error else ""
    return HTMLResponse(
        '<!doctype html><html lang="en"><meta charset="utf-8"><title>Sign in</title>'
        "<body><main><h1>Sign in</h1>"
        f'{escaped_error}<form method="post" action="{root_path.rstrip("/")}/login">'
        f'<input type="hidden" name="csrf_token" value="{token}">'
        f'<input type="hidden" name="next" value="{escape(next_path, quote=True)}">'
        '<label>Username <input name="username" autocomplete="username" required></label>'
        '<label>Password <input type="password" name="password" '
        'autocomplete="current-password" required></label>'
        '<button type="submit">Sign in</button></form></main></body></html>'
    )


def csrf_valid(request: Request, submitted: str) -> bool:
    """Compare a submitted CSRF value against the session token in constant time."""
    expected = request.session.get("csrf_token", "")
    return isinstance(expected, str) and bool(expected) and hmac.compare_digest(expected, submitted)


def verify_password(stored_hash: str, password: str) -> bool:
    """Verify a password against an Argon2 PHC hash without exposing hash errors."""
    try:
        return PasswordHasher().verify(stored_hash, password)
    except (VerifyMismatchError, VerificationError, InvalidHashError):
        return False


async def get_login(request: Request) -> HTMLResponse:
    """Serve the login form and establish a session-bound CSRF token."""
    candidate = request.query_params.get("next", "")
    if not candidate.startswith("/") or candidate.startswith("//") or "\\" in candidate:
        candidate = ""
    return login_page(
        csrf_token(request), root_path=request.app.state.settings.root_path, next_path=candidate
    )


async def post_login(request: Request) -> Response:
    """Validate CSRF, enforce limits, and establish an authenticated session."""
    form = await request.form()
    submitted = str(form.get("csrf_token", ""))
    if not csrf_valid(request, submitted):
        return HTMLResponse("CSRF validation failed", status_code=403)
    client_ip = _client_address(request)
    limiter: LoginRateLimiter = request.app.state.login_limiter
    if not limiter.allowed(client_ip):
        retry_after = limiter.retry_after(client_ip)
        return HTMLResponse(
            "Too many login attempts. Try again later.",
            status_code=429,
            headers={"Retry-After": str(retry_after)},
        )
    settings = request.app.state.settings
    username = str(form.get("username", ""))
    password = str(form.get("password", ""))
    password_hash = (
        settings.auth_password_hash
        if username == settings.auth_username and settings.auth_password_hash
        else request.app.state.dummy_password_hash
    )
    limiter.record_failure(client_ip)
    valid_password = await run_in_threadpool(verify_password, password_hash, password)
    if username != settings.auth_username or not valid_password:
        return login_page(
            csrf_token(request),
            error="invalid",
            root_path=settings.root_path,
            next_path=str(form.get("next", "")),
        )
    request.session.clear()
    request.session["authenticated"] = True
    request.session["username"] = settings.auth_username
    request.session["issued_at"] = time.time()
    limiter.reset(client_ip)
    root = (request.scope.get("root_path", "") or settings.root_path).rstrip("/")
    next_path = str(form.get("next", ""))
    if not next_path.startswith("/") or next_path.startswith("//") or "\\" in next_path:
        next_path = root + "/"
    elif root and not next_path.startswith(root + "/") and next_path != root:
        next_path = root + next_path
    return RedirectResponse(next_path, status_code=303)


async def post_logout(request: Request) -> Response:
    """Clear a session after validating its CSRF token."""
    form = await request.form()
    if not csrf_valid(request, str(form.get("csrf_token", ""))):
        return HTMLResponse("CSRF validation failed", status_code=403)
    request.session.clear()
    root = (request.scope.get("root_path", "") or request.app.state.settings.root_path).rstrip("/")
    login_path = escape(root + "/login", quote=True)
    script_path = escape(root + "/static/js/logout.js", quote=True)
    return HTMLResponse(
        '<!doctype html><html lang="en"><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        "<title>Signing out</title><body><p>Signing out…</p>"
        f'<script src="{script_path}" data-redirect="{login_path}" defer></script>'
        "</body></html>"
    )


def _client_address(request: Request) -> str:
    """Use the address already resolved by the ASGI server's proxy middleware."""
    peer = request.client.host if request.client else "unknown"
    return peer
