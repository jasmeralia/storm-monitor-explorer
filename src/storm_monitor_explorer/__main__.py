"""Command-line entry point for serving and password hash generation."""

from __future__ import annotations

import argparse
import getpass

import uvicorn
from argon2 import PasswordHasher

from storm_monitor_explorer.config import Settings
from storm_monitor_explorer.logging import configure_logging


def main() -> None:
    """Run the configured web server or the interactive password helper."""
    parser = argparse.ArgumentParser(prog="storm-monitor-explorer")
    parser.add_argument("command", nargs="?", choices=("serve", "hash-password"), default="serve")
    parser.add_argument("--reload", action="store_true")
    args = parser.parse_args()
    if args.command == "hash-password":
        password = getpass.getpass("Password: ")
        confirmation = getpass.getpass("Confirm password: ")
        if not password or password != confirmation:
            parser.error("passwords must be non-empty and match")
        print(PasswordHasher().hash(password))
        return
    settings = Settings()
    configure_logging(settings.log_level, settings.log_format)
    uvicorn.run(
        "storm_monitor_explorer.app:create_app",
        factory=True,
        host=settings.host,
        port=settings.port,
        root_path=settings.root_path,
        workers=settings.web_workers,
        forwarded_allow_ips=settings.forwarded_allow_ips,
        log_level=settings.log_level.lower(),
        access_log=False,
        log_config=None,
        reload=args.reload,
    )


if __name__ == "__main__":
    main()
