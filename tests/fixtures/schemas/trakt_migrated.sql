-- Source: see docs/FIXTURES.md
-- Current table order reflects CREATE TABLE migrations on long-lived databases.
CREATE TABLE price_history (
  id INTEGER PRIMARY KEY AUTOINCREMENT, trakt_id INTEGER NOT NULL, media_type TEXT NOT NULL,
  quality TEXT NOT NULL, price REAL NOT NULL, currency TEXT NOT NULL DEFAULT 'USD',
  observed_at TEXT NOT NULL, UNIQUE(trakt_id,media_type,quality) ON CONFLICT REPLACE
);
CREATE TABLE notification_log (
  id INTEGER PRIMARY KEY AUTOINCREMENT, trakt_id INTEGER NOT NULL, media_type TEXT NOT NULL,
  quality TEXT NOT NULL, notified_at TEXT NOT NULL, price REAL NOT NULL, original_price REAL NOT NULL
);
CREATE TABLE watchlist_items (
  trakt_id INTEGER NOT NULL, media_type TEXT NOT NULL, title TEXT NOT NULL, year INTEGER,
  trakt_slug TEXT, tmdb_id INTEGER, imdb_id TEXT, listed_at TEXT, in_watchlist INTEGER NOT NULL DEFAULT 1,
  in_collection INTEGER NOT NULL DEFAULT 0, justwatch_url TEXT, image_url TEXT,
  first_seen_at TEXT NOT NULL, last_seen_at TEXT NOT NULL, PRIMARY KEY(trakt_id,media_type)
);
PRAGMA user_version = 1;
