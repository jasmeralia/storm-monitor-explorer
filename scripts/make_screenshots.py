"""Capture application screenshots using only generated fixture databases."""

from __future__ import annotations

import os
import socket
import subprocess
import sys
import time
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
OUTPUTS = {
    "wishlists": "/wishlists",
    "trakt": "/trakt",
    "adult": "/videos",
    "status": "/status",
}


def _port() -> int:
    with socket.socket() as server:
        server.bind(("127.0.0.1", 0))
        return int(server.getsockname()[1])


def _wait_for_server(url: str, process: subprocess.Popen[bytes]) -> None:
    import urllib.error
    import urllib.request

    for _ in range(100):
        if process.poll() is not None:
            raise RuntimeError("fixture app exited before becoming ready")
        try:
            with urllib.request.urlopen(url + "/healthz", timeout=1):
                return
        except (urllib.error.URLError, TimeoutError):
            time.sleep(0.1)
    raise RuntimeError("fixture app did not become ready in time")


def capture(output_dir: Path) -> None:
    """Build neutral fixtures, start the local app, and capture four pages."""
    try:
        from playwright.sync_api import sync_playwright
    except ImportError as exc:
        raise RuntimeError(
            "Playwright is missing. Install the optional group with "
            "`uv sync --group dev --group screenshots` and run "
            "`uv run playwright install chromium`."
        ) from exc

    sys.path.insert(0, str(ROOT))
    from tests.fixtures.builders import build_adult_db, build_trakt_db, build_wishlist_db

    work = ROOT / ".screenshot-fixtures"
    work.mkdir(exist_ok=True)
    wishlist = build_wishlist_db(work / "wishlists.sqlite3")
    trakt = build_trakt_db(work / "trakt.sqlite3")
    adult = build_adult_db(work / "adult" / "state.sqlite3")
    port = _port()
    environment = os.environ.copy()
    environment.update(
        {
            "AUTH_MODE": "none",
            "ALLOW_UNAUTHENTICATED": "true",
            "HOST": "127.0.0.1",
            "PORT": str(port),
            "WISHLIST_DB_PATH": str(wishlist),
            "TRAKT_DB_PATH": str(trakt),
            "ADULT_DB_PATH": str(adult),
            "SESSION_SECRET": "MDEyMzQ1Njc4OWFiY2RlZjAxMjM0NTY3ODlhYmNkZWY=",
            "COOKIE_SECURE": "false",
            "ENV_FILE": str(ROOT / ".screenshot-no-env"),
        }
    )
    process = subprocess.Popen(
        [sys.executable, "-m", "storm_monitor_explorer", "serve"],
        cwd=ROOT,
        env=environment,
        stdout=subprocess.DEVNULL,
        stderr=subprocess.DEVNULL,
    )
    base = f"http://127.0.0.1:{port}"
    output_dir.mkdir(parents=True, exist_ok=True)
    try:
        _wait_for_server(base, process)
        with sync_playwright() as playwright:
            try:
                browser = playwright.chromium.launch()
            except Exception as exc:
                raise RuntimeError(
                    "A Playwright Chromium browser is missing. Run "
                    "`uv run playwright install chromium`."
                ) from exc
            page = browser.new_page(viewport={"width": 1440, "height": 1000}, color_scheme="light")
            for name, path in OUTPUTS.items():
                page.goto(base + path, wait_until="networkidle")
                page.screenshot(path=output_dir / f"{name}.png", full_page=True)
            browser.close()
    finally:
        process.terminate()
        try:
            process.wait(timeout=5)
        except subprocess.TimeoutExpired:
            process.kill()
            process.wait()
        for item in sorted(work.glob("**/*"), reverse=True):
            if item.is_file():
                item.unlink()
            elif item.is_dir():
                item.rmdir()
        work.rmdir()


def main() -> int:
    """Run screenshot generation with an actionable optional-dependency error."""
    try:
        capture(ROOT / "docs" / "screenshots")
    except RuntimeError as exc:
        print(str(exc), file=sys.stderr)
        return 2
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
