-- Source: see docs/FIXTURES.md
-- Current schema after the scan timestamp migration (user_version 5).
PRAGMA user_version = 5;
CREATE TABLE schema_version(version INTEGER PRIMARY KEY);
CREATE TABLE seen_items (
  site_name TEXT NOT NULL, item_id TEXT NOT NULL, title TEXT NOT NULL, url TEXT NOT NULL,
  thumbnail_url TEXT, performers TEXT, tags TEXT, duration TEXT, price TEXT, video_type TEXT,
  creator TEXT, first_seen_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP, notified_at TIMESTAMP,
  description TEXT, video_id TEXT, pricing_model TEXT, first_price_cents INTEGER,
  current_price_cents INTEGER, list_price_cents INTEGER, price_checked_at TIMESTAMP,
  last_scanned_at TIMESTAMP,
  PRIMARY KEY(site_name,item_id)
);
CREATE TABLE site_scan_state (
  site_name TEXT PRIMARY KEY, last_success_at TIMESTAMP NOT NULL
);
CREATE INDEX idx_seen_items_first_seen ON seen_items(first_seen_at DESC);
CREATE TABLE failed_notifications (
  id INTEGER PRIMARY KEY AUTOINCREMENT, site_name TEXT NOT NULL, item_id TEXT NOT NULL,
  attempt_count INTEGER NOT NULL DEFAULT 1, last_error TEXT,
  last_attempted_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
  FOREIGN KEY(site_name,item_id) REFERENCES seen_items(site_name,item_id)
);
CREATE INDEX idx_failed_last_attempted ON failed_notifications(last_attempted_at);
CREATE TABLE price_observations (
  id INTEGER PRIMARY KEY AUTOINCREMENT, site_name TEXT NOT NULL, video_id TEXT NOT NULL,
  observed_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP, price_cents INTEGER NOT NULL,
  list_price_cents INTEGER, currency TEXT NOT NULL DEFAULT 'USD'
);
CREATE INDEX idx_price_obs_item_time ON price_observations(site_name,video_id,observed_at);
CREATE TABLE price_refresh_state (
  site_name TEXT NOT NULL, creator_id TEXT NOT NULL, last_success_at TIMESTAMP,
  last_attempt_at TIMESTAMP, last_error TEXT, PRIMARY KEY(site_name,creator_id)
);
CREATE TABLE seen_items_merged_duplicates (
  site_name TEXT NOT NULL, item_id TEXT NOT NULL, title TEXT NOT NULL, url TEXT NOT NULL,
  thumbnail_url TEXT, performers TEXT, tags TEXT, duration TEXT, price TEXT, video_type TEXT,
  creator TEXT, description TEXT, first_seen_at TIMESTAMP, notified_at TIMESTAMP,
  video_id TEXT NOT NULL, merged_into_item_id TEXT NOT NULL,
  merged_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP, PRIMARY KEY(site_name,item_id)
);
CREATE UNIQUE INDEX idx_seen_items_site_video ON seen_items(site_name,video_id)
  WHERE video_id IS NOT NULL;
