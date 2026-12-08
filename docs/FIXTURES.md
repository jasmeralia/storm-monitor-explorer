# Synthetic database fixtures

The SQLite fixtures in `tests/fixtures/schemas/` describe schema states used by the
read-only adapters. Their DDL follows the monitors' table definitions and migration
order, while `tests/fixtures/builders.py` fills them only with synthetic values.
Fixture comments use this document as their provenance; they contain no source
repository paths or copied database rows.

The variants cover current schemas, earlier migrated and legacy states, partial
optional capabilities, and incompatible schemas. The adult current schema is upstream
schema v5: it includes the schema version, pricing support tables, duplicate archive,
the unique partial video identity index, the per-site scan heartbeat table, and the
per-video `last_scanned_at` column. The adult `v4` and `v3` variants are the earlier
upstream states, one and two migrations before current. The wishlist schema covers its observation indexes and added
event metadata. Trakt fixtures include the persisted schema version and notification
history.

Regenerate local development databases with `scripts/make_fixtures.py`. To update a
fixture after an upstream schema change, compare against the monitor's current schema
and update the schema files in migration order. Keep earlier variants aligned with
genuine earlier states, update the synthetic builders where columns change, and add
or adjust tests for capabilities and schema classification.

`scripts/make_screenshots.py` builds disposable fixture databases from the same synthetic
builders and starts a local app against those files. It captures the wishlists, Trakt, adult,
and status pages into `docs/screenshots/`; it never reads configured monitor databases. The
script requires the optional `screenshots` dependency group and Playwright's Chromium browser:

```sh
uv sync --group dev --group screenshots
uv run playwright install chromium
uv run python scripts/make_screenshots.py
```

Fixture-backed API and export tests exercise the six list views through their HTML, JSON API,
CSV, and JSON export routes. Current, migrated, legacy, partial, and incompatible schemas stay
synthetic; no screenshot or test requires a live monitor database.
