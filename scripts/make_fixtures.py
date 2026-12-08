"""Create ignored synthetic databases for local development and smoke tests."""

from __future__ import annotations

import argparse
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))

from tests.fixtures.builders import build_adult_db, build_trakt_db, build_wishlist_db


def main() -> None:
    parser = argparse.ArgumentParser()
    parser.add_argument("--scale", choices=("1x", "10x"), default="1x")
    args = parser.parse_args()
    target = Path("dev-data")
    target.mkdir(exist_ok=True)
    # Rebuild only the files this script writes; the builders create tables from scratch.
    for name in ("wishlists.sqlite3", "trakt.sqlite3", "adult.sqlite3"):
        (target / name).unlink(missing_ok=True)
    if args.scale == "1x":
        build_wishlist_db(target / "wishlists.sqlite3")
    else:
        rows = [
            {
                "platform": "amazon",
                "wishlist_id": f"LIST{index % 10:04d}",
                "item_id": f"ITEM{index:06d}",
                "name": f"Item {index:06d}",
                "price_cents": 1000 + index % 10000,
                "currency": "USD",
                "product_url": f"https://example.test/item/{index:06d}",
                "available": 1,
                "first_seen": "2025-01-01T00:00:00+00:00",
                "last_seen": "2026-12-02T00:00:00+00:00",
                "binding": "Synthetic",
                "compare_at_price_cents": 2000,
            }
            for index in range(10000)
        ]
        build_wishlist_db(target / "wishlists.sqlite3", items=rows)
    build_trakt_db(target / "trakt.sqlite3")
    build_adult_db(target / "adult.sqlite3")
    print(f"Synthetic fixture databases created under {target}.")


if __name__ == "__main__":
    main()
