"""Trakt watchlist monitor schema contract."""

from storm_monitor_explorer.db.schema import SchemaSpec

SCHEMA = SchemaSpec(
    required={
        "watchlist_items": {
            "trakt_id",
            "media_type",
            "title",
            "year",
            "trakt_slug",
            "tmdb_id",
            "imdb_id",
            "listed_at",
            "in_watchlist",
            "in_collection",
            "justwatch_url",
            "image_url",
            "first_seen_at",
            "last_seen_at",
        },
        "price_history": {
            "id",
            "trakt_id",
            "media_type",
            "quality",
            "price",
            "currency",
            "observed_at",
        },
    },
    optional={
        "notifications": {
            "notification_log": {
                "trakt_id",
                "media_type",
                "quality",
                "notified_at",
                "price",
                "original_price",
            }
        },
        "sale_state": {"watchlist_items": {"on_sale", "reference_price", "evaluated_at"}},
    },
    planned={"sale_state"},
    known_fingerprints={
        "f26cc1122242": "current watchlist schema",
        "5f341ef1ac8d": "legacy watchlist schema",
    },
)
