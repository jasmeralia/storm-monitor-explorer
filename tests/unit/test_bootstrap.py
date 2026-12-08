"""Phase 0 tests written before the bootstrap implementation."""

from __future__ import annotations

import re
import shutil
import subprocess
from pathlib import Path

import pytest
from fastapi.testclient import TestClient

from storm_monitor_explorer.app import create_app
from storm_monitor_explorer.config import Settings


def valid_auth_env(monkeypatch: pytest.MonkeyPatch) -> None:
    from argon2 import PasswordHasher

    monkeypatch.setenv(
        "AUTH_PASSWORD_HASH",
        PasswordHasher(time_cost=1, memory_cost=8, parallelism=1).hash("synthetic-password"),
    )
    monkeypatch.setenv("SESSION_SECRET", "A" * 44)
    monkeypatch.setenv("WISHLIST_DB_PATH", "/tmp/synthetic.db")


def test_settings_reads_env_over_dotenv_and_allows_missing_file(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    env_path = tmp_path / "absent.env"
    valid_auth_env(monkeypatch)
    monkeypatch.setenv("ENV_FILE", str(env_path))
    monkeypatch.setenv("APP_VERSION", "environment")
    assert Settings().app_version == "environment"

    env_path.write_text("APP_VERSION=dotenv\n", encoding="utf-8")
    monkeypatch.delenv("APP_VERSION")
    assert Settings().app_version == "dotenv"


def test_mountinfo_path_defaults_and_reads_environment_override(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    wishlist = tmp_path / "wishlist.db"
    monkeypatch.setenv("WISHLIST_DB_PATH", str(wishlist))
    monkeypatch.delenv("MOUNTINFO_PATH", raising=False)
    settings = Settings(
        _env_file=None,
        auth_mode="none",
        allow_unauthenticated=True,
        host="127.0.0.1",
        wishlist_db_path=wishlist,
    )
    assert settings.mountinfo_path == Path("/proc/self/mountinfo")

    override = tmp_path / "synthetic-mountinfo"
    monkeypatch.setenv("MOUNTINFO_PATH", str(override))
    assert (
        Settings(
            _env_file=None,
            auth_mode="none",
            allow_unauthenticated=True,
            host="127.0.0.1",
            wishlist_db_path=wishlist,
        ).mountinfo_path
        == override
    )


@pytest.mark.parametrize(
    "overrides",
    [
        {"AUTH_PASSWORD_HASH": None},
        {"SESSION_SECRET": None},
        {"WISHLIST_DB_PATH": None},
    ],
)
def test_settings_fails_fast_for_missing_required_values(
    monkeypatch: pytest.MonkeyPatch, overrides: dict[str, None]
) -> None:
    valid_auth_env(monkeypatch)
    for name, value in overrides.items():
        if value is None:
            monkeypatch.delenv(name, raising=False)
    with pytest.raises(ValueError):
        Settings(_env_file=None)


def test_auth_mode_guard_rails(monkeypatch: pytest.MonkeyPatch) -> None:
    valid_auth_env(monkeypatch)
    monkeypatch.setenv("AUTH_MODE", "none")
    with pytest.raises(ValueError, match="ALLOW_UNAUTHENTICATED"):
        Settings(_env_file=None)

    monkeypatch.setenv("ALLOW_UNAUTHENTICATED", "true")
    with pytest.raises(ValueError, match="loopback"):
        Settings(_env_file=None)

    monkeypatch.setenv("ALLOW_UNAUTHENTICATED_REMOTE", "true")
    assert Settings(_env_file=None).auth_mode == "none"

    monkeypatch.setenv("HOST", "127.0.0.1")
    assert Settings(_env_file=None).auth_mode == "none"
    monkeypatch.setenv("AUTH_MODE", "proxy")
    with pytest.raises(ValueError, match="not supported"):
        Settings(_env_file=None)


def test_password_change_persists_hash_and_invalidates_other_sessions(tmp_path) -> None:
    import json

    from argon2 import PasswordHasher
    from tests.fixtures.builders import build_wishlist_db

    old_hash = PasswordHasher(time_cost=1, memory_cost=8, parallelism=1).hash("old-password")
    state_path = tmp_path / "auth" / "password.json"
    state_path.parent.mkdir()
    settings = Settings(
        _env_file=None,
        wishlist_db_path=build_wishlist_db(tmp_path / "wishlist.db"),
        auth_password_hash=old_hash,
        auth_password_state_path=state_path,
        session_secret="A" * 44,
        cookie_secure=False,
    )
    app = create_app(settings)
    current = TestClient(app, follow_redirects=False)
    other = TestClient(app, follow_redirects=False)

    def login(client: TestClient, password: str):
        page = client.get("/login")
        token = re.search(r'name="csrf_token" value="([^\"]+)"', page.text)
        assert token is not None
        return client.post(
            "/login",
            data={"username": "admin", "password": password, "csrf_token": token[1]},
        )

    assert login(current, "old-password").status_code == 303
    assert login(other, "old-password").status_code == 303
    account = current.get("/account")
    assert account.status_code == 200
    assert "Change password" in account.text
    token = re.search(r'name="csrf_token" value="([^\"]+)"', account.text)
    assert token is not None

    wrong_current_password = current.post(
        "/account/password",
        data={
            "csrf_token": token[1],
            "current_password": "incorrect-password",
            "new_password": "new-strong-password",
            "confirm_password": "new-strong-password",
        },
    )
    assert wrong_current_password.status_code == 400
    assert not state_path.exists()
    token = re.search(r'name="csrf_token" value="([^\"]+)"', wrong_current_password.text)
    assert token is not None

    changed = current.post(
        "/account/password",
        data={
            "csrf_token": token[1],
            "current_password": "old-password",
            "new_password": "new-strong-password",
            "confirm_password": "new-strong-password",
        },
    )
    assert changed.status_code == 303
    assert current.get("/status").status_code == 200
    assert other.get("/status").status_code == 303
    state = json.loads(state_path.read_text())
    assert "new-strong-password" not in settings.auth_password_state_path.read_text()
    assert state["session_version"] == 2
    assert PasswordHasher().verify(state["password_hash"], "new-strong-password")
    assert state_path.stat().st_mode & 0o077 == 0

    reloaded = Settings(
        _env_file=None,
        wishlist_db_path=tmp_path / "wishlist.db",
        auth_password_hash=old_hash,
        auth_password_state_path=state_path,
        session_secret="A" * 44,
        cookie_secure=False,
    )
    assert reloaded.auth_password_hash == state["password_hash"]
    current.cookies.clear()
    assert "Invalid username or password." in login(current, "old-password").text
    assert login(current, "new-strong-password").status_code == 303


def test_password_change_rejects_csrf_short_mismatch_and_save_errors(tmp_path, monkeypatch) -> None:
    from argon2 import PasswordHasher
    from tests.fixtures.builders import build_wishlist_db

    from storm_monitor_explorer.security import auth

    state_path = tmp_path / "auth" / "password.json"
    settings = Settings(
        _env_file=None,
        wishlist_db_path=build_wishlist_db(tmp_path / "wishlist.db"),
        auth_password_hash=PasswordHasher(time_cost=1, memory_cost=8, parallelism=1).hash(
            "synthetic-current-password"
        ),
        auth_password_state_path=state_path,
        session_secret="A" * 44,
        cookie_secure=False,
    )
    client = TestClient(create_app(settings), follow_redirects=False)
    login_page = client.get("/login")
    login_token = re.search(r'name="csrf_token" value="([^\"]+)"', login_page.text)
    assert login_token is not None
    assert (
        client.post(
            "/login",
            data={
                "username": "admin",
                "password": "synthetic-current-password",
                "csrf_token": "bad",
            },
        ).status_code
        == 403
    )
    assert (
        client.post(
            "/login",
            data={
                "username": "admin",
                "password": "synthetic-current-password",
                "csrf_token": login_token[1],
            },
        ).status_code
        == 303
    )
    account = client.get("/account")
    token = re.search(r'name="csrf_token" value="([^\"]+)"', account.text)
    assert token is not None
    password_form = {
        "csrf_token": token[1],
        "current_password": "synthetic-current-password",
        "new_password": "valid-new-password",
        "confirm_password": "valid-new-password",
    }

    bad_password_csrf = client.post(
        "/account/password", data={**password_form, "csrf_token": "bad"}
    )
    assert bad_password_csrf.status_code == 403
    assert (
        client.post(
            "/account/password", data={**password_form, "new_password": "short"}
        ).status_code
        == 400
    )
    assert (
        client.post(
            "/account/password", data={**password_form, "confirm_password": "different-password"}
        ).status_code
        == 400
    )

    def fail_save(*_args) -> None:
        raise OSError("synthetic storage failure")

    monkeypatch.setattr(auth, "save_password_state", fail_save)
    assert client.post("/account/password", data=password_form).status_code == 503


def test_password_change_is_disabled_without_persistent_state_path(tmp_path) -> None:
    from argon2 import PasswordHasher
    from tests.fixtures.builders import build_wishlist_db

    settings = Settings(
        _env_file=None,
        wishlist_db_path=build_wishlist_db(tmp_path / "wishlist.db"),
        auth_password_hash=PasswordHasher(time_cost=1, memory_cost=8, parallelism=1).hash(
            "synthetic-current-password"
        ),
        session_secret="A" * 44,
        cookie_secure=False,
    )
    client = TestClient(create_app(settings), follow_redirects=False)
    login_page = client.get("/login")
    login_token = re.search(r'name="csrf_token" value="([^\"]+)"', login_page.text)
    assert login_token is not None
    assert (
        client.post(
            "/login",
            data={
                "username": "admin",
                "password": "synthetic-current-password",
                "csrf_token": login_token[1],
            },
        ).status_code
        == 303
    )
    account = client.get("/account")
    token = re.search(r'name="csrf_token" value="([^\"]+)"', account.text)
    assert token is not None

    response = client.post(
        "/account/password",
        data={
            "csrf_token": token[1],
            "current_password": "synthetic-current-password",
            "new_password": "valid-new-password",
            "confirm_password": "valid-new-password",
        },
    )

    assert response.status_code == 503
    assert "Password changes are not enabled" in response.text


def test_unauthenticated_remote_requires_explicit_opt_in(tmp_path) -> None:
    common = {
        "_env_file": None,
        "auth_mode": "none",
        "allow_unauthenticated": True,
        "host": "0.0.0.0",
        "wishlist_db_path": tmp_path / "synthetic.db",
    }
    with pytest.raises(ValueError, match="ALLOW_UNAUTHENTICATED_REMOTE"):
        Settings(**common)
    settings = Settings(**common, allow_unauthenticated_remote=True)
    assert settings.auth_mode == "none"
    from tests.fixtures.builders import build_wishlist_db

    settings.wishlist_db_path = build_wishlist_db(tmp_path / "wishlist.db")
    client = TestClient(create_app(settings), follow_redirects=False)
    assert client.get("/").status_code == 200
    assert client.get("/account").status_code == 404
    assert client.post("/account/password").status_code == 404


def test_session_secret_is_validated_when_authentication_is_disabled() -> None:
    with pytest.raises(ValueError, match="SESSION_SECRET must be base64"):
        Settings(
            _env_file=None,
            auth_mode="none",
            allow_unauthenticated=True,
            host="127.0.0.1",
            wishlist_db_path="/tmp/synthetic.db",
            session_secret="malformed!",
        )


def test_global_login_limit_is_configurable_and_expired_clients_are_pruned() -> None:
    from storm_monitor_explorer.security.ratelimit import LoginRateLimiter

    configured = Settings(
        _env_file=None,
        auth_mode="none",
        allow_unauthenticated=True,
        host="127.0.0.1",
        wishlist_db_path="/tmp/synthetic.db",
        login_global_rate_limit=2,
    )
    limiter = LoginRateLimiter(
        limit=configured.login_rate_limit_count,
        window_seconds=configured.login_rate_limit_window_seconds,
        global_limit=configured.login_global_rate_limit,
    )
    assert limiter.global_limit == 2
    limiter.record_failure("first", now=0)
    limiter.record_failure("second", now=0)
    assert not limiter.allowed("third", now=1)
    for _ in range(64):
        limiter.allowed("third", now=61)
    assert len(limiter._clients) == 0


def test_recently_resigned_session_past_absolute_issue_lifetime_is_rejected() -> None:
    import asyncio
    import time

    from argon2 import PasswordHasher
    from starlette.requests import Request
    from starlette.responses import Response

    from storm_monitor_explorer.security.auth import AuthenticationMiddleware

    settings = Settings(
        _env_file=None,
        auth_mode="password",
        host="127.0.0.1",
        wishlist_db_path="/tmp/synthetic.db",
        auth_password_hash=PasswordHasher(time_cost=1, memory_cost=8, parallelism=1).hash(
            "synthetic-password"
        ),
        session_secret="A" * 44,
        session_max_age_hours=1,
    )
    app = create_app(settings)
    scope = {
        "type": "http",
        "asgi": {"version": "3.0"},
        "method": "GET",
        "path": "/status",
        "raw_path": b"/status",
        "query_string": b"",
        "headers": [],
        "server": ("test", 80),
        "client": ("127.0.0.1", 1234),
        "scheme": "http",
        "app": app,
        "session": {"authenticated": True, "issued_at": time.time() - 3601},
    }
    request = Request(scope)

    async def next_response(_request):
        return Response("served", status_code=200)

    response = asyncio.run(AuthenticationMiddleware(app).dispatch(request, next_response))
    assert response.status_code == 303


def test_uvicorn_access_log_is_disabled(monkeypatch: pytest.MonkeyPatch, tmp_path) -> None:
    from storm_monitor_explorer import __main__ as entrypoint

    settings = Settings(
        _env_file=None,
        auth_mode="none",
        allow_unauthenticated=True,
        host="127.0.0.1",
        wishlist_db_path=tmp_path / "synthetic.db",
    )
    run_arguments = {}
    monkeypatch.setattr(entrypoint, "Settings", lambda: settings)
    monkeypatch.setattr(entrypoint, "configure_logging", lambda *_args: None)
    monkeypatch.setattr(
        entrypoint.uvicorn,
        "run",
        lambda *_args, **kwargs: run_arguments.update(kwargs),
    )
    monkeypatch.setattr("sys.argv", ["storm-monitor-explorer"])
    entrypoint.main()
    assert run_arguments["access_log"] is False
    assert run_arguments["log_config"] is None


def test_app_factory_configures_logging_once_and_is_idempotent(tmp_path) -> None:
    import logging

    from tests.fixtures.builders import build_wishlist_db
    from tests.unit.test_api_exports import _settings

    settings = _settings(build_wishlist_db(tmp_path / "wishlist.db"))
    root_logger = logging.getLogger()
    create_app(settings)
    from storm_monitor_explorer.logging import AppStreamHandler

    first = [handler for handler in root_logger.handlers if isinstance(handler, AppStreamHandler)]
    create_app(settings)
    second = [handler for handler in root_logger.handlers if isinstance(handler, AppStreamHandler)]
    assert len(first) == len(second) == 1


def test_login_rate_limit_setting_is_parsed(monkeypatch: pytest.MonkeyPatch) -> None:
    valid_auth_env(monkeypatch)
    monkeypatch.setenv("LOGIN_RATE_LIMIT", "2/hour")
    settings = Settings(_env_file=None)
    assert settings.login_rate_limit_count == 2
    assert settings.login_rate_limit_window_seconds == 3600
    monkeypatch.setenv("LOGIN_RATE_LIMIT", "0/minute")
    with pytest.raises(ValueError, match="positive count"):
        Settings(_env_file=None)


def test_health_is_public_minimal_and_every_response_has_security_headers(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    valid_auth_env(monkeypatch)
    client = TestClient(
        create_app(Settings(_env_file=None)), follow_redirects=False, base_url="https://testserver"
    )
    response = client.get("/healthz")
    assert response.status_code == 200
    assert response.json() == {"status": "ok"}
    assert response.headers["content-security-policy"].startswith("default-src 'self'")
    assert response.headers["x-robots-tag"] == "noindex, nofollow, noarchive"
    assert response.headers["x-content-type-options"] == "nosniff"


def test_permissions_policy_disables_all_configured_browser_features(tmp_path) -> None:
    from tests.fixtures.builders import build_wishlist_db
    from tests.unit.test_api_exports import _settings

    app = create_app(_settings(build_wishlist_db(tmp_path / "wishlist.db")))
    policy = TestClient(app).get("/healthz").headers["permissions-policy"]
    directives = dict(part.strip().split("=", 1) for part in policy.split(","))
    assert {
        "accelerometer",
        "ambient-light-sensor",
        "autoplay",
        "bluetooth",
        "browsing-topics",
        "camera",
        "display-capture",
        "fullscreen",
        "geolocation",
        "gyroscope",
        "interest-cohort",
        "microphone",
        "payment",
        "serial",
        "usb",
    } <= directives.keys()
    assert set(directives.values()) == {"()"}


def test_auth_login_csrf_session_flags_logout_and_rate_limit(
    monkeypatch: pytest.MonkeyPatch,
) -> None:
    from argon2 import PasswordHasher

    valid_auth_env(monkeypatch)
    monkeypatch.setenv("AUTH_PASSWORD_HASH", PasswordHasher().hash("correct horse battery"))
    client = TestClient(
        create_app(Settings(_env_file=None)), follow_redirects=False, base_url="https://testserver"
    )

    assert client.get("/").status_code == 303
    assert client.get("/status").status_code == 303
    assert client.get("/api/v1/status").status_code == 401
    login = client.get("/login")
    token = re.search(r'name="csrf_token" value="([^"]+)"', login.text)
    assert token is not None
    assert (
        client.post(
            "/login", data={"username": "admin", "password": "wrong", "csrf_token": token[1]}
        ).status_code
        == 200
    )
    success = client.post(
        "/login",
        data={"username": "admin", "password": "correct horse battery", "csrf_token": token[1]},
    )
    assert success.status_code == 303
    cookie_header = success.headers["set-cookie"].lower()
    assert "session" in client.cookies
    assert (
        "httponly" in cookie_header
        and "secure" in cookie_header
        and "samesite=strict" in cookie_header
    )
    # No monitor database is configured here, so every source is unavailable and /status is 503.
    assert client.get("/status").status_code == 503

    logout_page = client.get("/")
    logout_token = re.search(r'name="csrf_token" value="([^"]+)"', logout_page.text)
    assert logout_token is not None
    assert client.post("/logout", data={}).status_code == 403
    logout = client.post("/logout", data={"csrf_token": logout_token[1]})
    assert logout.status_code == 200
    assert "/static/js/logout.js" in logout.text

    client.cookies.clear()
    second_login = client.get("/login")
    second_token = re.search(r'name="csrf_token" value="([^"]+)"', second_login.text)
    assert second_token is not None
    for _ in range(5):
        client.post(
            "/login", data={"username": "bad", "password": "bad", "csrf_token": second_token[1]}
        )
    limited = client.post(
        "/login", data={"username": "bad", "password": "bad", "csrf_token": second_token[1]}
    )
    assert limited.status_code == 429
    assert int(limited.headers["retry-after"]) >= 1


def test_every_authenticated_html_view_has_the_session_logout_token(tmp_path) -> None:
    from argon2 import PasswordHasher
    from tests.fixtures.builders import build_adult_db, build_trakt_db, build_wishlist_db

    wishlist = build_wishlist_db(tmp_path / "wishlist.db")
    trakt = build_trakt_db(tmp_path / "trakt.db")
    adult = build_adult_db(tmp_path / "adult" / "state.db")
    settings = Settings(
        _env_file=None,
        wishlist_db_path=wishlist,
        trakt_db_path=trakt,
        adult_db_path=adult,
        auth_password_hash=PasswordHasher(time_cost=1, memory_cost=8, parallelism=1).hash("pw"),
        session_secret="A" * 44,
        cookie_secure=False,
    )
    client = TestClient(create_app(settings), follow_redirects=False)
    login = client.get("/login")
    login_token = re.search(r'name="csrf_token" value="([^\"]+)"', login.text)
    assert login_token
    login_response = client.post(
        "/login",
        data={"username": "admin", "password": "pw", "csrf_token": login_token[1]},
    )
    assert login_response.status_code == 303
    paths = [
        "/wishlists",
        "/wishlists/changes",
        "/wishlists/lists",
        "/wishlists/item?platform=example_store&list=LIST0001&id=ITEM0001",
        "/trakt",
        "/trakt/alerts",
        "/videos",
        "/status",
    ]
    observed_tokens = []
    for path in paths:
        response = client.get(path, headers={"accept": "text/html"} if path == "/status" else None)
        assert response.status_code == 200, (path, response.text)
        token = re.search(r'<input type="hidden" name="csrf_token" value="([^\"]*)"', response.text)
        assert token and token[1], path
        observed_tokens.append(token[1])
    assert len(set(observed_tokens)) == 1
    assert client.post("/logout", data={"csrf_token": observed_tokens[0]}).status_code == 200


def test_private_pages_disable_htmx_history_and_logout_loads_history_clearer(
    tmp_path, monkeypatch: pytest.MonkeyPatch
) -> None:
    from argon2 import PasswordHasher

    client = TestClient(
        create_app(
            Settings(
                _env_file=None,
                auth_mode="none",
                allow_unauthenticated=True,
                host="127.0.0.1",
                wishlist_db_path=tmp_path / "missing.db",
            )
        )
    )
    page = client.get("/")
    assert '"historyCacheSize":0' in page.text

    valid_auth_env(monkeypatch)
    monkeypatch.setenv("AUTH_PASSWORD_HASH", PasswordHasher().hash("correct horse battery"))
    client = TestClient(
        create_app(Settings(_env_file=None)), follow_redirects=False, base_url="https://testserver"
    )
    login = client.get("/login")
    token = re.search(r'name="csrf_token" value="([^\"]+)"', login.text)
    assert token is not None
    success = client.post(
        "/login",
        data={
            "username": "admin",
            "password": "correct horse battery",
            "csrf_token": token[1],
        },
    )
    assert success.status_code == 303
    home = client.get("/")
    logout_token = re.search(r'name="csrf_token" value="([^\"]+)"', home.text)
    assert logout_token is not None
    logout = client.post("/logout", data={"csrf_token": logout_token[1]})
    assert logout.status_code == 200
    assert "/static/js/logout.js" in logout.text


def test_logout_script_is_valid_javascript_and_clears_history() -> None:
    script = Path(__file__).parents[2] / "src/storm_monitor_explorer/static/js/logout.js"
    content = script.read_text(encoding="utf-8")
    assert '"""' not in content
    assert "localStorage.removeItem(key)" in content
    assert "window.location.replace(redirect)" in content
    node = shutil.which("node")
    if node is not None:
        subprocess.run([node, "--check", str(script)], check=True, capture_output=True, text=True)


def test_json_formatter_preserves_exception_tracebacks() -> None:
    import json
    import logging

    from storm_monitor_explorer.logging import JsonFormatter

    try:
        raise ValueError("synthetic failure")
    except ValueError:
        record = logging.LogRecord("test", logging.ERROR, __file__, 1, "request failed", (), None)
        record.exc_info = __import__("sys").exc_info()
    payload = json.loads(JsonFormatter().format(record))
    assert "exc_info" in payload
    assert "ValueError: synthetic failure" in payload["exc_info"]


@pytest.mark.parametrize(
    "slug",
    [
        "account",
        "api",
        "static",
        "login",
        "logout",
        "status",
        "healthz",
        "wishlists",
        "trakt",
        "robots",
    ],
)
def test_adult_slug_rejects_reserved_root_routes(tmp_path, slug: str) -> None:
    with pytest.raises(ValueError, match="reserved"):
        Settings(
            _env_file=None,
            auth_mode="none",
            allow_unauthenticated=True,
            host="127.0.0.1",
            wishlist_db_path=tmp_path / "synthetic.db",
            adult_tab_slug=slug,
        )


def test_missing_session_secret_is_random_in_development_and_rejected_in_production(
    tmp_path,
) -> None:
    development = Settings(
        _env_file=None,
        auth_mode="none",
        allow_unauthenticated=True,
        host="127.0.0.1",
        wishlist_db_path=tmp_path / "synthetic.db",
    )
    app_a = create_app(development)
    app_b = create_app(development)
    assert (
        app_a.user_middleware[1].kwargs["secret_key"]
        != app_b.user_middleware[1].kwargs["secret_key"]
    )
    with pytest.raises(ValueError, match="SESSION_SECRET"):
        from argon2 import PasswordHasher

        Settings(
            _env_file=None,
            auth_mode="password",
            auth_password_hash=PasswordHasher(time_cost=1, memory_cost=8, parallelism=1).hash(
                "synthetic-password"
            ),
            wishlist_db_path=tmp_path / "synthetic.db",
        )


def test_unknown_username_uses_dummy_argon_verify_and_same_error(monkeypatch, tmp_path) -> None:
    from argon2 import PasswordHasher

    import storm_monitor_explorer.security.auth as auth

    config = Settings(
        _env_file=None,
        wishlist_db_path=tmp_path / "synthetic.db",
        auth_mode="password",
        auth_password_hash=PasswordHasher().hash("correct password"),
        session_secret="A" * 44,
    )
    app = create_app(config)
    calls: list[str] = []
    real_verify = auth.verify_password

    def observed(stored_hash: str, password: str) -> bool:
        calls.append(stored_hash)
        return real_verify(stored_hash, password)

    monkeypatch.setattr(auth, "verify_password", observed)
    client = TestClient(app, follow_redirects=False, base_url="https://testserver")
    token = re.search(r'name="csrf_token" value="([^"]+)"', client.get("/login").text)[1]
    unknown = client.post(
        "/login", data={"username": "missing", "password": "bad", "csrf_token": token}
    )
    assert len(calls) == 1 and calls[0] == app.state.dummy_password_hash
    token = re.search(r'name="csrf_token" value="([^"]+)"', unknown.text)[1]
    known = client.post(
        "/login", data={"username": "admin", "password": "bad", "csrf_token": token}
    )
    assert "Invalid username or password." in unknown.text
    assert "Invalid username or password." in known.text


def test_rate_limiter_expires_evicts_and_resets_successfully() -> None:
    from storm_monitor_explorer.security.ratelimit import LoginRateLimiter

    limiter = LoginRateLimiter(limit=2, window_seconds=10)
    limiter.max_clients = 2
    limiter.record_failure("one", now=0)
    limiter.record_failure("one", now=1)
    assert not limiter.allowed("one", now=2)
    assert limiter.retry_after("one", now=2) == 8
    limiter.reset("one")
    assert limiter.allowed("one", now=2)
    limiter.record_failure("old", now=0)
    assert limiter.allowed("old", now=11)
    limiter.record_failure("new", now=12)
    limiter.record_failure("another", now=13)
    assert len(limiter._clients) <= 2
    assert limiter.allowed("unrecorded", now=14)
    assert "unrecorded" not in limiter._clients


def test_date_boundaries_use_display_timezone_and_dst_calendar_days() -> None:
    from datetime import datetime

    from storm_monitor_explorer.web.dates import date_range_bounds

    start, end = date_range_bounds("2026-03-08", "America/Los_Angeles")
    assert datetime.fromisoformat(start).hour == 8
    assert (
        datetime.fromisoformat(end) - datetime.fromisoformat(start)
    ).total_seconds() == 23 * 3600
    start, end = date_range_bounds("2026-11-01", "America/Los_Angeles")
    assert (
        datetime.fromisoformat(end) - datetime.fromisoformat(start)
    ).total_seconds() == 25 * 3600
    with pytest.raises(ValueError):
        date_range_bounds("2026-02-30", "UTC")


def test_display_timezone_rejects_unknown_iana_zone() -> None:
    with pytest.raises(ValueError, match="IANA timezone"):
        Settings(
            _env_file=None,
            auth_mode="none",
            allow_unauthenticated=True,
            host="127.0.0.1",
            wishlist_db_path="/tmp/synthetic.db",
            display_timezone="Not/A_Timezone",
        )


def test_forwarded_for_never_overrides_server_resolved_client(tmp_path) -> None:
    from starlette.requests import Request

    from storm_monitor_explorer.security.auth import _client_address

    settings = Settings(
        _env_file=None,
        auth_mode="none",
        allow_unauthenticated=True,
        host="127.0.0.1",
        wishlist_db_path=tmp_path / "synthetic.db",
        forwarded_allow_ips="127.0.0.1/32",
    )
    app = create_app(settings)

    def request(peer: str) -> Request:
        return Request(
            {
                "type": "http",
                "method": "POST",
                "path": "/login",
                "headers": [(b"x-forwarded-for", b"203.0.113.77")],
                "client": (peer, 1234),
                "app": app,
            }
        )

    assert _client_address(request("198.51.100.22")) == "198.51.100.22"
    assert _client_address(request("127.0.0.1")) == "127.0.0.1"


def test_password_mode_rejects_wildcard_forwarded_proxy_trust(monkeypatch, tmp_path) -> None:
    valid_auth_env(monkeypatch)
    monkeypatch.setenv("FORWARDED_ALLOW_IPS", "*")
    with pytest.raises(ValueError, match="not allowed in password mode"):
        Settings(_env_file=None)


def test_forwarded_proxy_allowlist_is_validated_at_settings_load(tmp_path) -> None:
    with pytest.raises(ValueError, match="comma-separated IP/CIDR"):
        Settings(
            _env_file=None,
            auth_mode="none",
            allow_unauthenticated=True,
            host="127.0.0.1",
            wishlist_db_path=tmp_path / "synthetic.db",
            forwarded_allow_ips="not-an-ip",
        )


def test_password_mode_requires_valid_argon2id_phc_hash(monkeypatch: pytest.MonkeyPatch) -> None:
    from argon2 import PasswordHasher

    valid_auth_env(monkeypatch)
    monkeypatch.setenv("AUTH_PASSWORD_HASH", "placeholder")
    with pytest.raises(ValueError, match="valid Argon2id PHC"):
        Settings(_env_file=None)
    monkeypatch.setenv("AUTH_PASSWORD_HASH", PasswordHasher().hash("synthetic-password"))
    assert Settings(_env_file=None).auth_mode == "password"


def test_login_limiter_concurrent_failures_are_not_lost() -> None:
    from concurrent.futures import ThreadPoolExecutor

    from storm_monitor_explorer.security.ratelimit import LoginRateLimiter

    limiter = LoginRateLimiter(limit=200, window_seconds=2000, global_limit=2000)
    with ThreadPoolExecutor(max_workers=16) as pool:
        list(
            pool.map(
                lambda index: limiter.record_failure("synthetic-client", now=float(index)),
                range(1000),
            )
        )
    assert len(limiter._clients["synthetic-client"]) == 1000
    assert len(limiter._all) == 1000


def test_healthz_completes_while_readiness_waits_on_synthetic_writer_lock(tmp_path) -> None:
    import sqlite3
    import threading
    import time
    from concurrent.futures import ThreadPoolExecutor

    from tests.fixtures.builders import build_wishlist_db

    database_path = build_wishlist_db(tmp_path / "wishlists.db")
    settings = Settings(
        _env_file=None,
        auth_mode="none",
        allow_unauthenticated=True,
        host="127.0.0.1",
        wishlist_db_path=database_path,
        db_busy_timeout_ms=350,
    )
    client = TestClient(create_app(settings))
    source = client.app.state.sources["wishlists"]
    entered_status = threading.Event()
    original_status = source.status

    def blocked_status():
        entered_status.set()
        return original_status()

    source.status = blocked_status
    writer = sqlite3.connect(database_path, timeout=0.1)
    writer.execute("BEGIN EXCLUSIVE")
    writer.execute("UPDATE items SET name='pending synthetic write' WHERE item_id='ITEM0001'")
    try:
        with ThreadPoolExecutor(max_workers=1) as pool:
            readiness = pool.submit(client.get, "/status")
            assert entered_status.wait(timeout=1)
            started = time.monotonic()
            response = client.get("/healthz")
            elapsed = time.monotonic() - started
            assert response.status_code == 200
            assert elapsed < 0.1
            readiness.result(timeout=1)
    finally:
        writer.rollback()
        writer.close()
