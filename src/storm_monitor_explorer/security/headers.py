"""Strict default response headers."""

# pylint: disable=too-few-public-methods

from __future__ import annotations

from starlette.middleware.base import BaseHTTPMiddleware, RequestResponseEndpoint
from starlette.requests import Request
from starlette.responses import Response


class SecurityHeadersMiddleware(BaseHTTPMiddleware):
    """Apply browser security policy to every response."""

    async def dispatch(self, request: Request, call_next: RequestResponseEndpoint) -> Response:
        response = await call_next(request)
        thumbnails = (
            request.app.state.settings.show_thumbnails
            or request.app.state.settings.adult_show_thumbnails
        )
        image_policy = " https:" if thumbnails else ""
        response.headers.update(
            {
                "Content-Security-Policy": (
                    "default-src 'self'; script-src 'self'; style-src 'self';"
                    f" img-src 'self'{image_policy}; connect-src 'self';"
                    " frame-ancestors 'none'; form-action 'self'; base-uri 'none';"
                    " object-src 'none'"
                ),
                "X-Content-Type-Options": "nosniff",
                "Referrer-Policy": "no-referrer",
                "X-Frame-Options": "DENY",
                "Permissions-Policy": ", ".join(
                    f"{feature}=()"
                    for feature in (
                        "accelerometer",
                        "ambient-light-sensor",
                        "autoplay",
                        "bluetooth",
                        "browsing-topics",
                        "camera",
                        "compute-pressure",
                        "display-capture",
                        "document-domain",
                        "encrypted-media",
                        "fullscreen",
                        "geolocation",
                        "gyroscope",
                        "hid",
                        "identity-credentials-get",
                        "idle-detection",
                        "interest-cohort",
                        "local-fonts",
                        "magnetometer",
                        "microphone",
                        "midi",
                        "otp-credentials",
                        "payment",
                        "picture-in-picture",
                        "publickey-credentials-create",
                        "publickey-credentials-get",
                        "screen-wake-lock",
                        "serial",
                        "speaker-selection",
                        "storage-access",
                        "usb",
                        "web-share",
                        "window-management",
                        "xr-spatial-tracking",
                    )
                ),
                "X-Robots-Tag": "noindex, nofollow, noarchive",
                "Cross-Origin-Opener-Policy": "same-origin",
                "Cross-Origin-Resource-Policy": "same-origin",
            }
        )
        if request.url.path not in {"/healthz", "/robots.txt"} and not request.url.path.startswith(
            "/static/"
        ):
            response.headers["Cache-Control"] = "no-store"
        return response
