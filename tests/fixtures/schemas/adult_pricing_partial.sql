-- Source: see docs/FIXTURES.md
-- Deliberately partial migration fixture: only three of the six pricing columns exist.
CREATE TABLE seen_items (
  site_name TEXT NOT NULL, item_id TEXT NOT NULL, title TEXT NOT NULL, url TEXT NOT NULL,
  thumbnail_url TEXT, performers TEXT, tags TEXT, duration TEXT, price TEXT, video_type TEXT,
  creator TEXT, first_seen_at TIMESTAMP NOT NULL, notified_at TIMESTAMP, description TEXT,
  video_id TEXT, pricing_model TEXT,
  current_price_cents INTEGER, PRIMARY KEY(site_name,item_id)
);
CREATE TABLE failed_notifications (
  id INTEGER PRIMARY KEY AUTOINCREMENT, site_name TEXT NOT NULL, item_id TEXT NOT NULL,
  attempt_count INTEGER NOT NULL DEFAULT 1, last_error TEXT,
  last_attempted_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP
);
PRAGMA user_version = 1;
