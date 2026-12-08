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
PAGE_OPTIONS = {"viewport": {"width": 1290, "height": 690}, "color_scheme": "dark"}


def build_mountinfo_text(wishlist: Path, trakt: Path, adult_directory: Path) -> str:
    """Build read-only synthetic mounts for each screenshot database fixture."""

    def escape(path: Path) -> str:
        return (
            str(path.resolve())
            .replace("\\", "\\134")
            .replace(" ", "\\040")
            .replace("\t", "\\011")
            .replace("\n", "\\012")
        )

    mounts = (
        (101, "/fixture-wishlists", wishlist, "fixture-wishlists"),
        (102, "/fixture-trakt", trakt, "fixture-trakt"),
        (103, "/fixture-adult", adult_directory, "fixture-adult"),
    )
    return "".join(
        f"{mount_id} 1 0:{mount_id} {root} {escape(path)} ro,relatime - ext4 {device} ro\n"
        for mount_id, root, path, device in mounts
    )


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
    mountinfo_path = work / "mountinfo"
    mountinfo_path.write_text(build_mountinfo_text(wishlist, trakt, adult.parent), encoding="utf-8")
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
            "MOUNTINFO_PATH": str(mountinfo_path),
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
            page = browser.new_page(**PAGE_OPTIONS)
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
        mountinfo_path.unlink(missing_ok=True)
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
