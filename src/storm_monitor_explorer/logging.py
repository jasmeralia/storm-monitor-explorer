"""Query-safe request logging and text/JSON log formatting."""

from __future__ import annotations

import json
import logging
import logging.config
import time
import traceback
from dataclasses import dataclass
from typing import Any

from starlette.middleware.base import BaseHTTPMiddleware, RequestResponseEndpoint
from starlette.requests import Request
from starlette.responses import Response


# pylint: disable=too-few-public-methods
class AppStreamHandler(logging.StreamHandler[Any]):
    """The one stream handler installed by the application factory."""


@dataclass
class _LoggingState:
    handler: AppStreamHandler | None = None


_LOGGING_STATE = _LoggingState()


class JsonFormatter(logging.Formatter):
    """Serialize standard log records and explicitly supplied event fields."""

    def format(self, record: logging.LogRecord) -> str:
        payload: dict[str, Any] = {
            "level": record.levelname.lower(),
            "logger": record.name,
            "message": record.getMessage(),
        }
        for key in ("method", "path", "status", "duration_ms", "source", "q_length"):
            if hasattr(record, key):
                payload[key] = getattr(record, key)
        if record.exc_info:
            payload["exc_info"] = "".join(traceback.format_exception(*record.exc_info))
        return json.dumps(payload, separators=(",", ":"))


def configure_logging(level: str, log_format: str) -> None:
    """Configure application and server logs without URL query data."""
    formatter: logging.Formatter = (
        JsonFormatter()
        if log_format == "json"
        else logging.Formatter(
            "%(levelname)s %(name)s %(message)s"
            " method=%(method)s path=%(path)s status=%(status)s"
            " duration_ms=%(duration_ms)s source=%(source)s q_length=%(q_length)s",
            defaults={
                "method": "-",
                "path": "-",
                "status": "-",
                "duration_ms": "-",
                "source": "-",
                "q_length": "-",
            },
        )
    )
    if _LOGGING_STATE.handler is None:
        _LOGGING_STATE.handler = AppStreamHandler()
        logging.getLogger().addHandler(_LOGGING_STATE.handler)
    _LOGGING_STATE.handler.setFormatter(formatter)
    logging.getLogger().setLevel(level)
    logging.getLogger("httpx").setLevel(logging.WARNING)


# pylint: disable=too-few-public-methods
class RequestLoggingMiddleware(BaseHTTPMiddleware):
    """Log route, status, duration, source and search length without query strings."""

    async def dispatch(self, request: Request, call_next: RequestResponseEndpoint) -> Response:
        started = time.perf_counter()
        status_code = 500
        try:
            response = await call_next(request)
            status_code = response.status_code
            return response
        finally:
            query_length = len(request.query_params.get("q", ""))
            path = request.url.path
            source = (
                "trakt"
                if path.startswith("/trakt")
                else "wishlists"
                if path.startswith("/wishlists") or path.startswith("/api/v1/wishlists")
                else "adult"
                if path.startswith(f"/{request.app.state.settings.adult_tab_slug}")
                else "app"
            )
            logging.getLogger("storm_monitor_explorer.requests").info(
                "request completed",
                extra={
                    "method": request.method,
                    "path": path,
                    "status": status_code,
                    "duration_ms": round((time.perf_counter() - started) * 1000, 2),
                    "source": source,
                    "q_length": query_length,
                },
            )
