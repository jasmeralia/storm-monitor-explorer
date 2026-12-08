-- Source: see docs/FIXTURES.md
-- Long-lived migrations append description, pricing columns, then create price_observations.
CREATE TABLE schema_version(version INTEGER PRIMARY KEY);
CREATE TABLE seen_items (
  site_name TEXT NOT NULL, item_id TEXT NOT NULL, title TEXT NOT NULL, url TEXT NOT NULL,
  thumbnail_url TEXT, performers TEXT, tags TEXT,
  first_seen_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP, notified_at TIMESTAMP,
  PRIMARY KEY(site_name,item_id)
);
ALTER TABLE seen_items ADD COLUMN duration TEXT;
ALTER TABLE seen_items ADD COLUMN price TEXT;
ALTER TABLE seen_items ADD COLUMN video_type TEXT;
ALTER TABLE seen_items ADD COLUMN creator TEXT;
ALTER TABLE seen_items ADD COLUMN description TEXT;
ALTER TABLE seen_items ADD COLUMN video_id TEXT;
ALTER TABLE seen_items ADD COLUMN pricing_model TEXT;
ALTER TABLE seen_items ADD COLUMN first_price_cents INTEGER;
ALTER TABLE seen_items ADD COLUMN current_price_cents INTEGER;
ALTER TABLE seen_items ADD COLUMN list_price_cents INTEGER;
ALTER TABLE seen_items ADD COLUMN price_checked_at TIMESTAMP;
CREATE TABLE failed_notifications (
  id INTEGER PRIMARY KEY AUTOINCREMENT, site_name TEXT NOT NULL, item_id TEXT NOT NULL,
  attempt_count INTEGER NOT NULL DEFAULT 1, last_error TEXT,
  last_attempted_at TIMESTAMP NOT NULL DEFAULT CURRENT_TIMESTAMP,
  FOREIGN KEY(site_name,item_id) REFERENCES seen_items(site_name,item_id)
);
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
PRAGMA user_version = 2;
