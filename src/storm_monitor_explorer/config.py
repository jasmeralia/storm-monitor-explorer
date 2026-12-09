"""Validated application settings loaded from the process environment and optional dotenv."""

from __future__ import annotations

import base64
import ipaddress
import json
import os
import re
from pathlib import Path
from string import Formatter
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from argon2 import extract_parameters
from argon2.exceptions import InvalidHashError
from pydantic import Field, field_validator, model_validator
from pydantic_settings import BaseSettings, SettingsConfigDict

from storm_monitor_explorer.security.password_state import load_password_state

DEFAULT_SLOW_QUERY_MS = 500
DEFAULT_WISHLIST_URL_TEMPLATES = {
    "amazon": "https://www.amazon.com/hz/wishlist/ls/{identifier}",
    "throne": "https://throne.com/{identifier}",
}


class Settings(BaseSettings):
    """Runtime configuration. Environment variables always override dotenv values."""

    model_config = SettingsConfigDict(
        env_prefix="",
        case_sensitive=False,
        extra="ignore",
        validate_default=True,
    )

    env_file: Path | None = Field(
        default_factory=lambda: Path(os.environ.get("ENV_FILE", "./.env"))
    )
    app_version: str = ""
    host: str = "0.0.0.0"
    port: int = Field(default=8080, ge=1, le=65535)
    root_path: str = ""
    forwarded_allow_ips: str = "127.0.0.1"
    web_workers: int = Field(default=1, ge=1, le=16)
    log_level: str = "INFO"
    log_format: str = "text"
    display_timezone: str = "UTC"
    default_page_size: int = 50
    max_page_size: int = 250
    export_max_rows: int = Field(default=10000, ge=1)
    saved_views_path: Path | None = None
    show_thumbnails: bool = True
    long_standing_days: int = Field(default=180, ge=1)
    db_busy_timeout_ms: int = Field(default=1000, ge=0)
    query_timeout_ms: int = Field(default=2000, ge=1, lt=5000)
    slow_query_ms: int = Field(default=DEFAULT_SLOW_QUERY_MS, ge=0)
    cache_ttl_seconds: int = Field(default=60, ge=1)
    cache_max_entries: int = Field(default=256, ge=1)
    mountinfo_path: Path = Field(
        default=Path("/proc/self/mountinfo"),
        description="Path to the mount table used to validate database mounts.",
    )
    wishlist_db_path: Path | None = None
    wishlist_config_path: Path | None = None
    wishlist_name_overrides: dict[str, str] = Field(default_factory=dict)
    wishlist_url_templates: dict[str, str] = Field(
        default_factory=lambda: dict(DEFAULT_WISHLIST_URL_TEMPLATES)
    )
    wishlist_stale_after_hours: int = Field(default=48, ge=1)
    wishlist_sale_lookback_days: int = Field(default=90, ge=1)
    trakt_db_path: Path | None = None
    trakt_sale_price_threshold: float = Field(default=5.0, ge=0)
    trakt_stale_after_hours: int = Field(default=48, ge=1)
    adult_db_path: Path | None = None
    adult_tab_label: str = "Videos"
    adult_tab_slug: str = "videos"
    adult_show_thumbnails: bool = False
    adult_sale_lookback_days: int = Field(default=90, ge=1)
    adult_price_stale_after_hours: int = Field(default=168, ge=1)
    auth_mode: str = "password"
    auth_username: str = "admin"
    auth_password_hash: str | None = None
    auth_password_state_path: Path | None = None
    auth_session_version: int = Field(default=1, ge=1, exclude=True)
    session_secret: str | None = None
    session_max_age_hours: int = Field(default=168, ge=1)
    cookie_secure: bool = True
    login_rate_limit: str = "5/minute"
    login_global_rate_limit: int = Field(default=30, ge=1)
    auth_proxy_header: str = "Remote-User"
    auth_proxy_trusted_ips: str | None = None
    allow_unauthenticated: bool = False
    allow_unauthenticated_remote: bool = False
    health_detail_public: bool = False

    @field_validator("wishlist_name_overrides", "wishlist_url_templates", mode="before")
    @classmethod
    def parse_json_maps(cls, value: Any) -> Any:
        if isinstance(value, str):
            try:
                value = json.loads(value)
            except json.JSONDecodeError as exc:
                raise ValueError("must be a valid JSON object") from exc
        if not isinstance(value, dict) or not all(
            isinstance(key, str) and isinstance(item, str) for key, item in value.items()
        ):
            raise ValueError("must be a JSON object mapping strings to strings")
        return value

    @field_validator("wishlist_url_templates")
    @classmethod
    def valid_wishlist_url_templates(cls, value: dict[str, str]) -> dict[str, str]:
        for template in value.values():
            try:
                fields = [field for _, field, _, _ in Formatter().parse(template) if field]
            except ValueError as exc:
                message = "WISHLIST_URL_TEMPLATES contains an invalid format string"
                raise ValueError(message) from exc
            if any(field != "identifier" for field in fields):
                raise ValueError("WISHLIST_URL_TEMPLATES contains an unknown placeholder")
        return value

    @field_validator("default_page_size")
    @classmethod
    def valid_default_page_size(cls, value: int) -> int:
        if value not in {25, 50, 100, 250}:
            raise ValueError("must be one of 25, 50, 100, or 250")
        return value

    @field_validator("log_level")
    @classmethod
    def valid_log_level(cls, value: str) -> str:
        if value.upper() not in {"CRITICAL", "ERROR", "WARNING", "INFO", "DEBUG"}:
            raise ValueError("must be CRITICAL, ERROR, WARNING, INFO, or DEBUG")
        return value.upper()

    @field_validator("log_format")
    @classmethod
    def valid_log_format(cls, value: str) -> str:
        if value not in {"text", "json"}:
            raise ValueError("must be text or json")
        return value

    @field_validator("forwarded_allow_ips")
    @classmethod
    def valid_forwarded_allow_ips(cls, value: str) -> str:
        """Accept an explicit proxy CIDR list, wildcard, or empty trust set."""
        if value.strip() in {"", "*"}:
            return value.strip()
        try:
            for entry in value.split(","):
                ipaddress.ip_network(entry.strip(), strict=False)
        except ValueError as exc:
            raise ValueError("FORWARDED_ALLOW_IPS must be a comma-separated IP/CIDR list") from exc
        return value

    @field_validator("login_rate_limit")
    @classmethod
    def valid_login_rate_limit(cls, value: str) -> str:
        if re.fullmatch(r"[1-9][0-9]*/(?:minute|hour)", value) is None:
            raise ValueError("must use a positive count followed by /minute or /hour")
        return value

    @field_validator("display_timezone")
    @classmethod
    def valid_timezone(cls, value: str) -> str:
        try:
            ZoneInfo(value)
        except ZoneInfoNotFoundError as exc:
            raise ValueError("must be an IANA timezone") from exc
        return value

    @field_validator("adult_tab_slug")
    @classmethod
    def valid_adult_tab_slug(cls, value: str) -> str:
        if re.fullmatch(r"[a-z][a-z0-9-]{0,39}", value) is None or value in {
            "account",
            "api",
            "healthz",
            "status",
            "login",
            "logout",
            "robots",
            "trakt",
            "wishlists",
            "static",
        }:
            raise ValueError("ADULT_TAB_SLUG must be a safe, non-reserved path segment")
        return value

    @field_validator("adult_tab_label")
    @classmethod
    def valid_adult_tab_label(cls, value: str) -> str:
        if not 1 <= len(value) <= 80:
            raise ValueError("ADULT_TAB_LABEL must be 1 to 80 characters")
        if re.search(r"[\x00-\x1f\x7f-\x9f]", value):
            raise ValueError("ADULT_TAB_LABEL must not contain control characters")
        return value

    @model_validator(mode="after")
    def validate_security_and_sources(self) -> Settings:
        _validate_pages_and_sources(self)
        _validate_authentication(self)
        return self

    def __init__(self, **values: Any) -> None:
        env_file = values.pop("_env_file", os.environ.get("ENV_FILE", "./.env"))
        super().__init__(_env_file=env_file, **values)

    @property
    def login_rate_limit_count(self) -> int:
        """Maximum failed attempts per configured login window."""
        return int(self.login_rate_limit.split("/", maxsplit=1)[0])

    @property
    def login_rate_limit_window_seconds(self) -> int:
        """Duration of the configured failed-login window."""
        return 3600 if self.login_rate_limit.endswith("/hour") else 60


def _validate_pages_and_sources(settings: Settings) -> None:
    if settings.max_page_size not in {25, 50, 100, 250}:
        raise ValueError("MAX_PAGE_SIZE must be one of 25, 50, 100, or 250")
    if settings.default_page_size > settings.max_page_size:
        raise ValueError("DEFAULT_PAGE_SIZE cannot exceed MAX_PAGE_SIZE")
    if not any((settings.wishlist_db_path, settings.trakt_db_path, settings.adult_db_path)):
        raise ValueError("at least one source DB path must be configured")


def _validate_authentication(settings: Settings) -> None:
    if settings.auth_mode == "proxy":
        raise ValueError("AUTH_MODE=proxy is not supported in v1")
    if settings.auth_mode not in {"password", "none"}:
        raise ValueError("AUTH_MODE must be password or none")
    if settings.auth_mode == "password":
        if settings.forwarded_allow_ips == "*":
            raise ValueError("FORWARDED_ALLOW_IPS='*' is not allowed in password mode")
        if settings.auth_password_state_path is not None:
            password_state = load_password_state(settings.auth_password_state_path)
            if password_state is not None:
                settings.auth_password_hash = password_state.password_hash
                settings.auth_session_version = password_state.session_version
        _validate_password_auth(settings)
    if settings.auth_mode == "none":
        if not settings.allow_unauthenticated:
            raise ValueError("AUTH_MODE=none requires ALLOW_UNAUTHENTICATED=true")
        try:
            address = ipaddress.ip_address(settings.host)
        except ValueError:
            address = None
        remote_bind = address is None or not address.is_loopback
        if remote_bind and not settings.allow_unauthenticated_remote:
            raise ValueError(
                "non-loopback AUTH_MODE=none requires ALLOW_UNAUTHENTICATED_REMOTE=true"
            )
    if settings.session_secret:
        _validate_session_secret(settings.session_secret)


def _validate_password_auth(settings: Settings) -> None:
    if not settings.auth_password_hash:
        raise ValueError("AUTH_PASSWORD_HASH is required in password mode")
    try:
        parameters = extract_parameters(settings.auth_password_hash)
    except (InvalidHashError, ValueError) as exc:
        raise ValueError("AUTH_PASSWORD_HASH must be a valid Argon2id PHC string") from exc
    if not settings.auth_password_hash.startswith("$argon2id$") or parameters.type.name != "ID":
        raise ValueError("AUTH_PASSWORD_HASH must be a valid Argon2id PHC string")
    if not settings.session_secret:
        raise ValueError("SESSION_SECRET is required in password mode")
    _validate_session_secret(settings.session_secret)


def _validate_session_secret(value: str) -> None:
    try:
        secret = base64.b64decode(value, validate=True)
    except (ValueError, TypeError) as exc:
        raise ValueError("SESSION_SECRET must be base64") from exc
    if len(secret) < 32:
        raise ValueError("SESSION_SECRET must contain at least 32 random bytes")
