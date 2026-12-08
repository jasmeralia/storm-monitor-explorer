"""Adult video monitor schema contract and safe value parsers."""

from __future__ import annotations

import re
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation

from storm_monitor_explorer.db.schema import SchemaSpec

ADULT_PRICING_COLUMNS = frozenset(
    {
        "video_id",
        "pricing_model",
        "first_price_cents",
        "current_price_cents",
        "list_price_cents",
        "price_checked_at",
    }
)


def parse_duration(value: str | None) -> int | None:
    """Parse monitor duration values in MM:SS or H:MM:SS form."""
    if not value:
        return None
    parts = value.split(":")
    if len(parts) not in {2, 3} or any(not part.isdecimal() for part in parts):
        return None
    values = [int(part) for part in parts]
    if values[-1] >= 60 or (len(values) == 3 and values[-2] >= 60):
        return None
    return (
        values[0] * 60 + values[1]
        if len(values) == 2
        else values[0] * 3600 + values[1] * 60 + values[2]
    )


def parse_price(value: str | None) -> int | None:
    """Parse a decimal dollar value into integer cents, rejecting malformed input."""
    if not value or re.fullmatch(r"\d+(?:\.\d{1,2})?", value.strip()) is None:
        return None
    try:
        return int(Decimal(value).quantize(Decimal("0.01"), rounding=ROUND_HALF_UP) * 100)
    except InvalidOperation:
        return None


SCHEMA = SchemaSpec(
    required={
        "seen_items": {"site_name", "item_id", "title", "url", "first_seen_at", "notified_at"}
    },
    optional={
        "thumbnail": {"seen_items": {"thumbnail_url"}},
        "performers": {"seen_items": {"performers"}},
        "tags": {"seen_items": {"tags"}},
        "duration": {"seen_items": {"duration"}},
        "price": {"seen_items": {"price"}},
        "video_type": {"seen_items": {"video_type"}},
        "creator": {"seen_items": {"creator"}},
        "description": {"seen_items": {"description"}},
        "pricing": {"seen_items": set(ADULT_PRICING_COLUMNS)},
        "price_history": {
            "price_observations": {
                "site_name",
                "video_id",
                "observed_at",
                "price_cents",
                "list_price_cents",
                "currency",
            }
        },
        "delivery": {
            "failed_notifications": {
                "site_name",
                "item_id",
                "attempt_count",
                "last_error",
                "last_attempted_at",
            }
        },
        # Schema v4: per-site heartbeat of the last successful subscription scan.
        "site_scan": {"site_scan_state": {"site_name", "last_success_at"}},
        # Schema v5: per-video time of the last successful subscription scan.
        "scan_timestamps": {"seen_items": {"last_scanned_at"}},
    },
    # Older monitor versions legitimately lack the scan capabilities, so their absence is not
    # degraded; the explorer falls back to the notification timestamp for those databases.
    planned={"pricing", "price_history", "site_scan", "scan_timestamps"},
    known_fingerprints={
        "ae424b1e769c": "current v5 schema",
        "b0ea6da10432": "v4 schema",
        "1c9d91ef24be": "v3 schema",
        "08ff0b669e20": "metadata schema",
        "b923b85e1142": "legacy core schema",
    },
)
