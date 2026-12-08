-- Source: see docs/FIXTURES.md
CREATE TABLE price_history (
  id INTEGER PRIMARY KEY, trakt_id INTEGER NOT NULL, media_type TEXT NOT NULL,
  quality TEXT NOT NULL, price REAL NOT NULL, currency TEXT NOT NULL, observed_at TEXT NOT NULL
);
CREATE TABLE watchlist_items (
  trakt_id INTEGER NOT NULL, media_type TEXT NOT NULL, title TEXT NOT NULL, year INTEGER,
  trakt_slug TEXT, tmdb_id INTEGER, imdb_id TEXT, listed_at TEXT,
  in_watchlist INTEGER NOT NULL, in_collection INTEGER NOT NULL, justwatch_url TEXT,
  image_url TEXT, first_seen_at TEXT NOT NULL, last_seen_at TEXT NOT NULL,
  PRIMARY KEY(trakt_id,media_type)
);
PRAGMA user_version = 0;
