-- Source: see docs/FIXTURES.md
-- Long-lived ALTER TABLE order: initial items, binding, compare-at; initial events, run and cycle;
-- initial observations, URL/image/binding/run/cycle, compare-at.
CREATE TABLE items (
  platform TEXT, wishlist_id TEXT, item_id TEXT, name TEXT, price_cents INTEGER,
  currency TEXT, product_url TEXT, image_url TEXT, available INTEGER, first_seen TEXT,
  last_seen TEXT,
  PRIMARY KEY (platform, wishlist_id, item_id)
);
ALTER TABLE items ADD COLUMN binding TEXT NOT NULL DEFAULT '';
ALTER TABLE items ADD COLUMN compare_at_price_cents INTEGER NOT NULL DEFAULT -1;
CREATE TABLE events (
  id INTEGER PRIMARY KEY AUTOINCREMENT, ts TEXT, platform TEXT, wishlist_id TEXT,
  event_type TEXT, item_id TEXT, name TEXT, from_price_cents INTEGER, to_price_cents INTEGER,
  run_id TEXT, cycle_id TEXT
);
CREATE TABLE item_observations (
  id INTEGER PRIMARY KEY AUTOINCREMENT, observed_at TEXT NOT NULL, platform TEXT NOT NULL,
  wishlist_id TEXT NOT NULL, item_id TEXT NOT NULL, name TEXT NOT NULL, price_cents INTEGER,
  currency TEXT, available INTEGER, present INTEGER NOT NULL, product_url TEXT NOT NULL DEFAULT '',
  image_url TEXT NOT NULL DEFAULT '', binding TEXT NOT NULL DEFAULT '', run_id TEXT, cycle_id TEXT,
  compare_at_price_cents INTEGER
);
CREATE INDEX idx_item_observations_item_time ON item_observations(platform,wishlist_id,item_id,observed_at,id);
CREATE INDEX idx_item_observations_cycle ON item_observations(platform,wishlist_id,cycle_id);
CREATE INDEX idx_item_observations_observed_at ON item_observations(observed_at);
CREATE INDEX idx_item_observations_list_time ON item_observations(platform,wishlist_id,observed_at);
CREATE INDEX idx_item_observations_sale_lookup
  ON item_observations(platform,wishlist_id,item_id,julianday(observed_at),price_cents)
  WHERE present=1 AND price_cents>0;
