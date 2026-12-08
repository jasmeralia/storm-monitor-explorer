"""Common server-rendered template context."""

from __future__ import annotations

from typing import Any

from fastapi import Request

from storm_monitor_explorer.security.csrf import csrf_token
from storm_monitor_explorer.web.params import SORT_DEFAULTS_BY_TAB, canonical_query


def unambiguous_cache_key(namespace: str, *parts: str) -> str:
    """Encode string components with lengths so separators inside values cannot collide."""
    return namespace + ":" + "".join(f"{len(part)}:{part}" for part in parts)


def template_context(request: Request, title: str, **values: Any) -> dict[str, Any]:
    """Build the shared context without exposing source paths in templates."""
    return {
        "request": request,
        "title": title,
        "sources": request.app.state.sources,
        "settings": request.app.state.settings,
        "root_path": request.app.state.settings.root_path.rstrip("/"),
        "csrf_token": "" if request.app.state.settings.auth_mode == "none" else csrf_token(request),
        **values,
    }


def sort_urls(
    request: Request, path: str, keys: tuple[str, ...], default: str, tab: str
) -> dict[str, str]:
    """Build keyboard-accessible sort links while preserving active filters."""
    params = [
        (key, value)
        for key, value in request.query_params.multi_items()
        if key not in {"sort", "dir", "page"}
    ]
    selected = request.query_params.get("sort", default)
    defaults = SORT_DEFAULTS_BY_TAB[tab]
    direction = request.query_params.get("dir", defaults.get(selected, "asc"))
    urls: dict[str, str] = {}
    for key in keys:
        next_direction = (
            defaults.get(key, "asc")
            if selected != key
            else "asc"
            if direction == "desc"
            else "desc"
        )
        grouped: dict[str, str | list[str]] = _group_pairs(params)
        grouped.update({"sort": key, "dir": next_direction})
        if key == default:
            grouped.pop("sort", None)
        query = canonical_query(grouped)
        urls[key] = f"{request.app.state.settings.root_path.rstrip('/')}{path}?{query}"
    return urls


def _group_pairs(pairs: list[tuple[str, str]]) -> dict[str, str | list[str]]:
    grouped: dict[str, str | list[str]] = {}
    for key, value in pairs:
        current = grouped.get(key)
        if current is None:
            grouped[key] = [value]
        elif isinstance(current, list):
            current.append(value)
    return grouped
