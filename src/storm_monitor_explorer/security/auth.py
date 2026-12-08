"""Single-user password authentication and signed session middleware."""

# pylint: disable=too-few-public-methods

from __future__ import annotations

import hmac
import time
from html import escape
from typing import cast
from urllib.parse import quote

from argon2 import PasswordHasher
from argon2.exceptions import InvalidHashError, VerificationError, VerifyMismatchError
from fastapi import Request
from starlette.concurrency import run_in_threadpool
from starlette.middleware.base import BaseHTTPMiddleware, RequestResponseEndpoint
from starlette.responses import HTMLResponse, JSONResponse, RedirectResponse, Response

from storm_monitor_explorer.security.csrf import csrf_token
from storm_monitor_explorer.security.password_state import load_password_state, save_password_state
from storm_monitor_explorer.security.ratelimit import LoginRateLimiter


class AuthenticationMiddleware(BaseHTTPMiddleware):
    """Require a successful session on every route except the explicit public set."""

    async def dispatch(self, request: Request, call_next: RequestResponseEndpoint) -> Response:
        settings = request.app.state.settings
        if settings.auth_mode == "password" and settings.auth_password_state_path is not None:
            password_state = load_password_state(settings.auth_password_state_path)
            if password_state is not None:
                settings.auth_password_hash = password_state.password_hash
                settings.auth_session_version = password_state.session_version
        path = request.url.path
        root = (request.scope.get("root_path", "") or settings.root_path).rstrip("/")
        route_path = path[len(root) :] if root and path.startswith(root + "/") else path
        issued_at = request.session.get("issued_at")
        max_age_seconds = settings.session_max_age_hours * 3600
        if request.session.get("authenticated") and (
            request.session.get("auth_version") != settings.auth_session_version
            or not isinstance(issued_at, int | float)
            or time.time() - issued_at >= max_age_seconds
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
    """Render a small escaped login form using the shared stylesheet."""
    escaped_error = '<p role="alert">Invalid username or password.</p>' if error else ""
    root = escape(root_path.rstrip("/"), quote=True)
    stylesheet = escape(f"{root_path.rstrip('/')}/static/css/app.css", quote=True)
    return HTMLResponse(
        '<!doctype html><html lang="en"><head><meta charset="utf-8">'
        '<meta name="viewport" content="width=device-width, initial-scale=1">'
        '<meta name="htmx-config" content=\'{"allowEval":false,"includeIndicatorStyles":false,'
        '"historyCacheSize":0}\'>'
        "<title>Sign in · Storm Monitor Explorer</title>"
        f'<link rel="stylesheet" href="{stylesheet}"></head>'
        '<body class="login-page"><main class="login-card"><h1>Sign in</h1>'
        f'{escaped_error}<form class="login-form" method="post" action="{root}/login">'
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


def account_page(
    request: Request, *, error: str = "", changed: bool = False, status_code: int = 200
) -> HTMLResponse | Response:
    """Render the account password form, or hide it when password auth is disabled."""
    settings = request.app.state.settings
    if settings.auth_mode != "password":
        return Response(status_code=404)
    return cast(
        HTMLResponse,
        request.app.state.templates.TemplateResponse(
            request,
            "account.html",
            {
                "request": request,
                "title": "Account",
                "root_path": settings.root_path.rstrip("/"),
                "settings": settings,
                "sources": request.app.state.sources,
                "csrf_token": csrf_token(request),
                "error": error,
                "changed": changed,
                "password_change_enabled": settings.auth_password_state_path is not None,
            },
            status_code=status_code,
        ),
    )


async def get_account(request: Request) -> Response:
    """Show password settings for authenticated password-mode users."""
    return account_page(request, changed=request.query_params.get("changed") == "1")


# pylint: disable=too-many-return-statements
async def post_change_password(request: Request) -> Response:
    """Verify and replace the password, then invalidate every earlier session."""
    settings = request.app.state.settings
    if settings.auth_mode != "password":
        return Response(status_code=404)
    form = await request.form()
    if not csrf_valid(request, str(form.get("csrf_token", ""))):
        return HTMLResponse("CSRF validation failed", status_code=403)
    if settings.auth_password_state_path is None:
        return account_page(
            request,
            error="Password changes are not enabled on this deployment.",
            status_code=503,
        )
    if not settings.auth_password_hash or not await run_in_threadpool(
        verify_password, settings.auth_password_hash, str(form.get("current_password", ""))
    ):
        return account_page(request, error="Current password is incorrect.", status_code=400)
    new_password = str(form.get("new_password", ""))
    if len(new_password) < 12:
        return account_page(
            request, error="Choose a password with at least 12 characters.", status_code=400
        )
    if new_password != str(form.get("confirm_password", "")):
        return account_page(request, error="The new passwords do not match.", status_code=400)

    new_hash = await run_in_threadpool(PasswordHasher().hash, new_password)
    session_version = settings.auth_session_version + 1
    try:
        await run_in_threadpool(
            save_password_state,
            settings.auth_password_state_path,
            new_hash,
            session_version,
        )
    except OSError:
        return account_page(
            request,
            error="Could not save the new password. Contact the administrator.",
            status_code=503,
        )

    settings.auth_password_hash = new_hash
    settings.auth_session_version = session_version
    request.session.clear()
    request.session["authenticated"] = True
    request.session["username"] = settings.auth_username
    request.session["issued_at"] = time.time()
    request.session["auth_version"] = session_version
    return RedirectResponse(f"{settings.root_path.rstrip('/')}/account?changed=1", status_code=303)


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
    request.session["auth_version"] = settings.auth_session_version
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
