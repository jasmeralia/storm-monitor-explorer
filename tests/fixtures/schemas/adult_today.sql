-- Source: see docs/FIXTURES.md
-- The currently deployed pre-price-tracking schema after metadata migrations.
CREATE TABLE schema_version(version INTEGER PRIMARY KEY);
CREATE TABLE seen_items (
  site_name TEXT NOT NULL, item_id TEXT NOT NULL, title TEXT NOT NULL, url TEXT NOT NULL,
  thumbnail_url TEXT, performers TEXT, tags TEXT, duration TEXT, price TEXT, video_type TEXT,
  creator TEXT, first_seen_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP, notified_at TIMESTAMP,
  description TEXT, PRIMARY KEY(site_name,item_id)
);
CREATE TABLE failed_notifications (
  id INTEGER PRIMARY KEY AUTOINCREMENT, site_name TEXT NOT NULL, item_id TEXT NOT NULL,
  attempt_count INTEGER NOT NULL DEFAULT 1, last_error TEXT,
  last_attempted_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
  FOREIGN KEY(site_name,item_id) REFERENCES seen_items(site_name,item_id)
);
PRAGMA user_version = 1;
