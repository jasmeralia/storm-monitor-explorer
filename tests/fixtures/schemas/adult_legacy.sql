-- Source: see docs/FIXTURES.md
CREATE TABLE seen_items (
  site_name TEXT NOT NULL, item_id TEXT NOT NULL, title TEXT NOT NULL, url TEXT NOT NULL,
  first_seen_at TIMESTAMP NOT NULL, notified_at TIMESTAMP, PRIMARY KEY(site_name,item_id)
);
PRAGMA user_version = 0;
