# Storm Monitor Explorer

A read-only, authenticated web interface for browsing and filtering SQLite databases produced
by monitoring services. Each source is optional and appears only when its database path is
configured. Pages are server-rendered, filters are shareable through URL query parameters, and
the databases are opened strictly read-only.

The interface uses a dark-only theme. Optional screenshots use synthetic fixture data only.

## Local setup

Requirements: Python 3.12 or newer and [uv](https://docs.astral.sh/uv/).

```sh
make venv
cp .env.example .env
make hash-password
```

Put the printed Argon2id value in `AUTH_PASSWORD_HASH`. Generate a base64 session secret with
`python -c 'import secrets,base64; print(base64.b64encode(secrets.token_bytes(32)).decode())'`
and set `SESSION_SECRET`. Configure at least one source database path, then run
`make run`. For synthetic local databases, run `make fixtures` and point the source variables
at the generated files in `dev-data/`.

## Database mount shapes

Every database mount must be read-only. Wishlist and Trakt use rollback-journal SQLite and are
mounted as individual files. Their containing directories may hold tokens, credentials, or
configuration, so do not mount those directories. The adult source uses WAL and requires its
database plus `-wal` and `-shm` sidecars to be visible; mount the dedicated database directory,
read-only. Startup refuses an adult WAL database presented as a single-file mount. Do not mount
the adult monitor's session directory. The optional wishlist JSON config is a read-only
single-file mount; only platform, name, identifier, and enabled are read.

The example Compose file uses placeholders and mounts `.env` as a read-only file. It does not
use Compose's `env_file:` directive. Replace placeholders with paths that exist before starting
the container. See `docs/DESIGN.md` §3.5 and §10.8 for the mount rationale and complete shape.

## Configuration reference

All variables use pydantic-settings. Process environment variables override the optional dotenv
file at `ENV_FILE`. Secrets are commented out in `.env.example`.

| Variable | Default | Description |
|---|---:|---|
| `ENV_FILE` | `./.env` locally, `/app/.env` in container | Optional dotenv path; environment only. |
| `APP_VERSION` | empty | Build version displayed by the app. |
| `HOST` | `0.0.0.0` | Bind address. |
| `PORT` | `8080` | HTTP port. |
| `ROOT_PATH` | empty | Proxy URL prefix. |
| `FORWARDED_ALLOW_IPS` | `127.0.0.1` | Trusted proxy IPs passed to Uvicorn. |
| `WEB_WORKERS` | `1` | Uvicorn worker count. |
| `LOG_LEVEL` | `INFO` | `CRITICAL`, `ERROR`, `WARNING`, `INFO`, or `DEBUG`. |
| `LOG_FORMAT` | `text` | `text` or `json`. |
| `DISPLAY_TIMEZONE` | `UTC` | IANA timezone for display and date filters. |
| `DEFAULT_PAGE_SIZE` | `50` | One of 25, 50, 100, or 250. |
| `MAX_PAGE_SIZE` | `250` | Maximum page size. |
| `EXPORT_MAX_ROWS` | `10000` | Export row cap. |
| `SAVED_VIEWS_PATH` | unset | Optional read-only YAML preset file. Entries use `tab`, `name`, and `query`. |
| `SHOW_THUMBNAILS` | `true` | Wishlist and Trakt thumbnails. |
| `LONG_STANDING_DAYS` | `180` | Long-standing age badge threshold. |
| `DB_BUSY_TIMEOUT_MS` | `1000` | SQLite reader lock wait. |
| `QUERY_TIMEOUT_MS` | `2000` | Maximum read transaction duration; must stay under 5 s. |
| `SLOW_QUERY_MS` | `500` | Cumulative SQLite execution and fetch time in milliseconds that triggers a warning. Set to `0` to disable. |
| `CACHE_TTL_SECONDS` | `60` | Cache time-to-live. |
| `CACHE_MAX_ENTRIES` | `256` | Per-process cache bound. |
| `MOUNTINFO_PATH` | `/proc/self/mountinfo` | Mount table path for validation; tests and fixture screenshots can provide a synthetic table. Production leaves it unset. |
| `WISHLIST_DB_PATH` | unset | Wishlist database file; unset hides the tab. |
| `WISHLIST_CONFIG_PATH` | unset | Optional read-only config file, names only. |
| `WISHLIST_NAME_OVERRIDES` | `{}` | JSON identifier-to-name map. |
| `WISHLIST_URL_TEMPLATES` | built-in | JSON platform-to-URL-template map. |
| `WISHLIST_STALE_AFTER_HOURS` | `48` | Wishlist freshness threshold. |
| `WISHLIST_SALE_LOOKBACK_DAYS` | `90` | Wishlist reference-price window. |
| `TRAKT_DB_PATH` | unset | Trakt database file; unset hides the tab. |
| `TRAKT_SALE_PRICE_THRESHOLD` | `5.0` | Approximate sale threshold if sale-state columns are absent. |
| `TRAKT_STALE_AFTER_HOURS` | `48` | Trakt freshness threshold. |
| `ADULT_DB_PATH` | unset | Adult database file in a dedicated directory mount. |
| `ADULT_TAB_LABEL` | `Videos` | Adult source tab label. |
| `ADULT_TAB_SLUG` | `videos` | Adult source URL segment. |
| `ADULT_SHOW_THUMBNAILS` | `false` | Adult thumbnails; off by default. |
| `ADULT_SALE_LOOKBACK_DAYS` | `90` | Adult price-reference window. |
| `ADULT_PRICE_STALE_AFTER_HOURS` | `168` | Adult per-video price freshness threshold. |
| `AUTH_MODE` | `password` | `password` or `none`; `proxy` is reserved and rejected. |
| `AUTH_USERNAME` | `admin` | Single login username. |
| `AUTH_PASSWORD_HASH` | unset | Required Argon2id PHC string in password mode. |
| `AUTH_PASSWORD_STATE_PATH` | unset | Persistent file for password changes in the Account page. `.env.example` sets a local path; in Docker, mount its parent directory writable and point this at the mounted path. |
| `SESSION_SECRET` | unset | Required base64 secret of at least 32 random bytes. |
| `SESSION_MAX_AGE_HOURS` | `168` | Absolute session lifetime from login, even while the session is in use. |
| `COOKIE_SECURE` | `true` | Secure cookie flag; disable only for local HTTP. |
| `LOGIN_RATE_LIMIT` | `5/minute` | Per-client login limit. |
| `LOGIN_GLOBAL_RATE_LIMIT` | `30` | Application-wide failed-login ceiling in the same window as `LOGIN_RATE_LIMIT`. Higher values reduce lockout risk but allow more concurrent guessing. |
| `AUTH_PROXY_HEADER` | `Remote-User` | Reserved for future proxy authentication. |
| `AUTH_PROXY_TRUSTED_IPS` | unset | Reserved for future proxy authentication. |
| `ALLOW_UNAUTHENTICATED` | `false` | Required with `AUTH_MODE=none`. |
| `ALLOW_UNAUTHENTICATED_REMOTE` | `false` | Also required to use `AUTH_MODE=none` on a non-loopback bind. Use only behind a restricted reverse proxy; never publish the app port directly. |
| `HEALTH_DETAIL_PUBLIC` | `false` | Reserved detailed public readiness option. |

The wishlist source expects its current-state `items` table; event and observation tables enable
history-dependent features. Trakt requires `watchlist_items`; databases without it report an
incompatible source. Adult discounts need the full pricing column group and price-history table;
until available, their controls explain that price tracking is unavailable.

## Price history charts

Wishlist item details and row drawers chart all retained item observations, while their tables remain paginated.
The Wishlist Items page has a compact filter toolbar with visible common controls and a disclosure
for less-used filters. Its dense, responsive result rows preserve shareable query parameters,
support adjustable text size, and load item facts and price history into an inline detail row.
Video rows offer an inline detail drawer and a full detail page. Per-video purchase details chart
the complete change-only price history and extend the last step to the latest price check when
that timestamp is available. Both charts use accessible,
server-rendered SVG with keyboard and pointer/touch inspection. A single priced observation is
shown as text; missing history and unpriced history have distinct messages. Subscription videos
and title-and-quality items have no per-item series chart.

## API, exports, and saved views

Authenticated list APIs are `/api/v1/<tab>/<view>` for wishlist `items`, `changes`, and `lists`,
Trakt `items` and `alerts`, and adult `items`. Adult API routes use the configured
`ADULT_TAB_SLUG` segment, like the adult HTML views and exports. Every list response contains
`items`, `total`, `page`, `per_page`, `sort`, `facets`, and `source_status`. Notices are sent in the
`X-Notices` header and stale fallbacks in `X-Result-Stale`. Source errors
return JSON with an `error` object and the same HTTP status as the HTML view. `/api/v1/status`
returns readiness data.

Each list exports to `/<tab>/<view>.csv` and `/<tab>/<view>.json`: `/wishlists/items`,
`/wishlists/changes`, `/wishlists/lists`, `/trakt/items`, `/trakt/alerts`, and
`/<ADULT_TAB_SLUG>/items`. CSV and JSON links are visible on the Videos screen. Exports keep the
active filters and sort, include all matching pages
up to `EXPORT_MAX_ROWS`, and report truncation with `X-Export-Truncated: true`; JSON also contains
`truncated`. CSV columns are fixed per view and exclude source paths, credentials, and raw JSON
blobs. Cells beginning with `=`, `+`, `-`, `@`, tab, or carriage return receive a leading
apostrophe, including title, performer, and tag fields.

The JSON API accepts the same query parameters as its HTML view. Repeated facet parameters may
be supplied more than once. The supported parameters are:

- Wishlist items: `q`, `q_in`, `platform`, `owner`, `list`, `price_below`, `price_min`, `price_known`,
  `discount_min`, `sale_basis`, `available`, `format`, `age_min`, `age_max`, `long_standing`,
  `freshness`, `added_after`, `added_before`, `seen_after`, `changed_within`, `sort`, `dir`,
  `page`, and `per_page`.
- Wishlist changes: `q`, `type`, `platform`, `direction`, `date_after`, `date_before`,
  `change_min`, `change_max`, `sort`, `dir`, `page`, and `per_page`.
- Wishlist lists: `q`, `sort`, `dir`, `page`, and `per_page`.
- Trakt items: `q`, `type`, `quality`, `discount_min`, `price_below`, `price_min`, `buyable`,
  `monitor_sale`, `status`, `age_min`, `age_max`, `year_min`, `year_max`, `alerted_within`,
  `show_superseded`, `sort`, `dir`, `page`, and `per_page`.
- Trakt alerts: `q`, `type`, `quality`, `date_after`, `date_before`, `price_below`,
  `discount_min`, `sort`, `dir`, `page`, and `per_page`.
- Adult items: `q`, `q_in`, `site`, `pricing`, `creator`, `performer`, `tag`, `tag_mode`, `type`,
  `notified`, `dur_min`, `dur_max`, `age_min`, `age_max`, `seen_after`, `seen_before`,
  `price_below`, `price_min`, `discount_min`, `sale_basis`, `delivery_failing`, `sort`, `dir`,
  `page`, and `per_page`.

Invalid values are ignored with a notice. The API's `applied` object contains accepted canonical
values, omitting defaults where appropriate. In password mode, unauthenticated requests receive
`401` JSON; in `AUTH_MODE=none`, routes are available to any client that can reach the app.
Source gate failures return a structured `error` object and the same status as the corresponding
HTML view. `/api/v1/status` returns readiness data.

| Export | Stable CSV/JSON row columns |
|---|---|
| Wishlist items | `name`, `platform`, `wishlist_name`, `wishlist_id`, `item_id`, `price_cents`, `currency`, `available`, `age_days`, `last_seen`, `product_url_safe` |
| Wishlist changes | `ts`, `platform`, `wishlist_id`, `event_type`, `item_id`, `name`, `from_price_cents`, `to_price_cents`, `change_pct` |
| Wishlist lists | `platform`, `identifier`, `name`, `items`, `available`, `unknown_price`, `on_sale`, `last_seen`, `stale`, `status` |
| Trakt items | `trakt_id`, `media_type`, `title`, `year`, `quality`, `price`, `currency`, `reference_price`, `observed_at`, `first_seen_at`, `last_seen_at`, `age_days`, `discount_pct`, `status_label`, `monitor_sale` |
| Trakt alerts | `notified_at`, `title`, `quality`, `price`, `original_price`, `media_type`, `trakt_id`, `discount_pct`, `special` |
| Adult items | `site_name`, `item_id`, `title`, `url_safe`, `first_seen_at`, `notified_at`, `duration`, `current_price_cents`, `video_type`, `creator`, `performer_values`, `tag_values`, `age_days`, `discount_pct`, `pricing_model` |

Saved views are loaded read-only from `SAVED_VIEWS_PATH`:

```yaml
- tab: wishlists
  name: Example sale items
  query:
    discount_min: 20
    sort: discount
    dir: desc
- tab: adult
  name: Recent videos
  query:
    age_max: 7
- tab: trakt
  name: Recent sale alerts
  query:
    status: current
    discount_min: 20
    sort: discount
    dir: desc
```

Valid tabs are `wishlists`, `trakt`, and `adult`. Invalid entries are logged and skipped. Adult
links use `ADULT_TAB_SLUG`, and all preset links honor `ROOT_PATH`.

## Security and operations

Slow SQLite statements produce one warning when they reach `SLOW_QUERY_MS`. Both log formats
include the source key, elapsed milliseconds, and SQL template with parameter placeholders.
Bound values and database paths stay out of these warnings.

Password login is enabled by default. The Account page lets the signed-in user change the
password; the new Argon2id verifier is stored in `AUTH_PASSWORD_STATE_PATH`, and other sessions
are invalidated. In Docker, mount the parent directory as a writable persistent volume while
keeping monitor database mounts read-only.

For a deployment whose reverse proxy already restricts access, auth can be disabled with
`AUTH_MODE=none` and `ALLOW_UNAUTHENTICATED=true`. On a non-loopback bind, also set
`ALLOW_UNAUTHENTICATED_REMOTE=true`. Keep the service reachable only through the restricted
proxy network and never publish its port directly.

In password mode, the app sets session cookies `HttpOnly`, `Secure`, and `SameSite=Strict`, checks
CSRF on login/logout/password change, limits login attempts, sends a restrictive CSP and noindex
headers, and validates URL schemes before rendering scraped links. `/healthz` is public liveness;
`/status` requires login only when password mode is enabled.

The container runs as a non-root user, uses a read-only root filesystem with `/tmp` tmpfs, drops
capabilities, and needs no outbound network access. All monitor DB mounts in Compose are `:ro`.

## Development

```sh
make test-fast
make lintfix
make lint
make test
make coverage
```

The fixtures under `tests/fixtures/` use upstream DDL and synthetic rows only. `make fixtures`
generates ignored local sample DBs; `scripts/make_fixtures.py --scale 10x` creates a larger
synthetic set for performance checks. See `docs/DESIGN.md` for the detailed behavior and phase
acceptance criteria, and `docs/GITHUB-SETUP.md` for the GitHub setup checklist.

Screenshots use synthetic fixture data and render at a 1290 × 690 CSS-pixel tablet viewport.
Generate all four with the optional screenshot tools and Playwright's Chromium browser:

```sh
uv sync --group dev --group screenshots
uv run playwright install chromium
uv run python scripts/make_screenshots.py
```

The script writes `wishlists.png`, `trakt.png`, `adult.png`, and `status.png` under
`docs/screenshots/`. It exits with an actionable install command if Playwright or its browser is
missing.
