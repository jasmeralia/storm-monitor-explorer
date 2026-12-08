-- Source: see docs/FIXTURES.md
-- Legacy required schema, before optional metadata and event/observation tables.
CREATE TABLE items (
  platform TEXT, wishlist_id TEXT, item_id TEXT, name TEXT, price_cents INTEGER,
  currency TEXT, product_url TEXT, image_url TEXT, available INTEGER, first_seen TEXT,
  last_seen TEXT, PRIMARY KEY (platform, wishlist_id, item_id)
);
