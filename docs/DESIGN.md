# storm-monitor-explorer — Design Document

Status: **Draft, revision 4.** Every decision is recorded in §12, and every blocking
upstream task is listed in §0. Nothing here is implemented yet. The implementation itself
is tracked as odoo task 679.

storm-monitor-explorer is a read-only web interface for browsing, searching, and filtering the
SQLite databases written by three sibling monitor services:

| Source key | Upstream project | What it records |
|---|---|---|
| `wishlists` | `wishlist-monitor` | Items on Amazon and Throne wishlists, plus Honey Birdette markdowns. Stores current state, change events, and a per-poll observation history. |
| `trakt` | `trakt-watchlist-monitor` | Amazon Prime Video buy prices for titles on a Trakt watchlist, plus a log of price-drop notifications. |
| `adult` | `adult-sub-monitor` | New videos detected on adult subscription sites and per-video purchase sites, with metadata and notification state. After upstream odoo task 678, it also records per-video price history. |

Each source is optional. The app shows a tab only for sources whose database path is
configured. It never writes to any monitor database.

All names, paths, hostnames, and values in this document are placeholders.

---

## 0. Prerequisites and blocking tasks

Task numbers refer to the owner's task tracker. The implementation itself is task **odoo task 679**.
Every phase in §11 names the blockers it waits on. Phases with no blocker can start now.

| Task | Repo | Change | Blocks | Behaviour until it lands |
|---|---|---|---|---|
| **odoo task 671** | trakt-watchlist-monitor | Add the `watchlist_items` table: titles, years, IDs, `listed_at`, and watchlist and collection status (§5.2.4) | **Phase 4: the entire Trakt tab** | The Trakt source reports `incompatible` and the tab shows the prerequisite message. There is no IDs-only interim tab (D3). |
| **odoo task 676** | adult-sub-monitor | Move the WAL DB into a dedicated subdirectory, away from persisted browser sessions (§3.5) | **Deploying** the adult tab (Phase 5a). Building and testing it against fixtures is not blocked. | The adult tab is not deployed. A single-file mount of the WAL DB is refused at startup. |
| **odoo task 678** | adult-sub-monitor | Per-video price tracking: numeric `video_id`, `pricing_model`, first, current and list price, and a change-only `price_observations` table (§5.3.1) | **Phase 5b**: the adult tab's `discount_min` / `sale_basis` filters and its Reference and Discount % columns | These controls show as "unavailable" or are hidden (§5.3.3). The rest of the adult tab works. |
| **odoo task 590** | adult-sub-monitor | Deduplicate per-video purchase rows on the stable numeric video ID | Indirectly blocks Phase 5b, through odoo task 678, which keys price history on that ID | — |

Related tasks that do **not** block anything here (the UI copes with the current state):

| Task | Effect on this app |
|---|---|
| odoo task 677 | Removes legacy duplicate adult `site_name` values. **Complete:** schema v3 migrates the duplicate rows; no UI alias mapping is needed. |
| odoo task 670 | A wishlist sale watch is frozen by the monitor's drop guard. Its rows show the stale badge until the fix lands. |
| odoo task 503 | Wishlist item identity churns on one platform. Age on list uses the earliest `added` event to compensate (§5.1.3). |

---

## 1. Goals and non-goals

### Goals

1. **Replace and extend the existing command-line name search.** That tool is a
   case-insensitive substring match on wishlist item names. For each match it prints the
   wishlist name, wishlist URL, item URL, and item name. storm-monitor-explorer must do all of that
   in a browser, and add structured filters. Example queries that must work:
   - "All items currently on sale in wishlist *X*" (for any platform).
   - "All items currently on sale for Throne user *Y*".
   - "Items at least 20% off and priced below $25, across all lists".
   - "Items that have been on any list for more than a year, oldest first": the
     longest-unpurchased items.
   - "Watchlist movies in UHD under $5 that dropped at least 30%".
   - "Videos from site *Z* first seen in the last 7 days, tagged *T*, longer than 20 minutes".
   - "Per-video purchase videos by creator *C* at least 30% off". Subscription-site videos
     are N/A for discounts.
2. **One tab per source**, shown only when that source is configured. The app works with
   any subset of the three sources, including just one.
3. **Sortable columns** in both directions where sorting is meaningful, with deterministic
   ordering.
4. **Shareable state.** Every filter, sort, and page setting lives in the URL query string,
   so a view can be bookmarked or pasted.
5. **Strictly read-only DB access** that is safe to run while the monitors are writing.
6. **Graceful handling of schema drift.** When a schema changes, the affected tab degrades
   or explains the problem instead of crashing the app.
7. **Secure by default** for remote access through a reverse proxy. Authentication is on
   unless deliberately disabled.
8. **Tooling, CI, and release flow that match the sibling repos**, so maintenance is
   uniform.
9. **Test-driven development** throughout: red, green, refactor, with tests written
   first for every phase (§9.0, §11).

### Non-goals

- Writing to any monitor DB. That excludes editing items, acknowledging alerts, resetting
  notification state, and triggering monitor runs.
- Replacing the monitors' email and Discord notifications.
- Scraping or calling third-party APIs from the web app. The UI shows only what the
  monitors stored. Trakt titles therefore come from a table that trakt-watchlist-monitor
  must add first (§5.2.4).
- Multi-user accounts or roles. This is a single-operator tool.
- A JavaScript SPA build pipeline. There is no Node toolchain in the repo.
- Cross-source joins. The three sources are unrelated datasets, and each tab stands alone.
- Real-time push updates. Monitors poll on hour-scale cycles, so page-load freshness is
  enough.

---

## 2. Architecture

```
          browser
             │  HTTPS
     ┌───────▼────────┐
     │ reverse proxy  │  TLS, HSTS, IP allow-list (no authentication)
     └───────┬────────┘
             │  HTTP (private network)
┌────────────▼─────────────────────────────────────────────────────────┐
│ storm-monitor-explorer container (non-root, read-only rootfs)              │
│                                                                      │
│  FastAPI app ── auth middleware ── security-headers middleware       │
│     │                                                                │
│     ├── web routes (HTML, Jinja2; HTMX partial swaps)                │
│     ├── JSON API routes (/api/v1/...) ─┐                             │
│     │                                  ▼                             │
│     │                     Source registry (enabled sources only)     │
│     │                     ├── WishlistSource                         │
│     │                     ├── TraktSource                            │
│     │                     └── AdultSource                            │
│     │                                  │                             │
│     │                     Query builder (whitelisted SQL fragments)  │
│     │                                  │                             │
│     │                     ReadOnlyDatabase (sqlite3, mode=ro,        │
│     │                       query_only, busy/statement timeouts,     │
│     │                       schema introspection, snapshot cache)    │
└─────┼──────────────────────────────────┼─────────────────────────────┘
      │                                  │ bind mounts, all :ro (§3.5)
      │      /data/wishlists.sqlite3   /data/trakt.db   (single-file, rollback journal)
      │      /data/adult/              (dedicated directory, WAL)
```

### 2.1 Tech stack

| Concern | Choice | Reasoning |
|---|---|---|
| Language | Python ≥ 3.12 | Matches the siblings (3.12 floor in trakt and adult, CI on 3.12/3.13). |
| Web framework | **FastAPI** on **uvicorn** | Pydantic-native, like the trakt and adult repos. Typed query-parameter models suit validating filter state. Sync route handlers run in a threadpool, which suits the blocking `sqlite3` calls. |
| Rendering | **Server-rendered Jinja2** with **HTMX** (vendored, served from `/static`) | Jinja2 is already used by wishlist and trakt for emails. Server rendering keeps sorting, filtering, and paging in SQL, where the data lives. HTMX swaps the table fragment without a full reload while the URL stays authoritative (`hx-push-url`). Every page also works with JS disabled as plain GET forms. No Node toolchain. |
| DB access | stdlib `sqlite3`, no ORM | Same as all three siblings. Reads only. A small whitelisting query builder (§3.4) is safer and simpler than SQLAlchemy for dynamic sort and filter on foreign schemas. |
| Settings | **pydantic-settings** | Matches trakt. Reads real env vars first, then a `.env` file (§7). |
| Auth | Starlette `SessionMiddleware` (signed cookie) and **argon2-cffi** | Single-user password login. See §8. |
| Charts | Server-rendered accessible SVG price-history step charts; `web/svg.py` computes geometry and a Jinja partial draws it | No chart library or inline scripting; chart interaction uses the external application script and stays within the strict CSP. |
| Packaging | **uv** with `pyproject.toml` and `uv.lock` | Matches trakt and the native-cron deployments of wishlist and trakt. |

Considered and rejected:
- **Flask.** Viable, but it loses typed query models and duplicates pydantic validation by
  hand.
- **React/Vue SPA.** Adds a JS build, a larger supply chain, client-side state that must be
  synced to the URL, and a looser CSP, all for no gain at this data size.
- **Datasette.** It browses SQLite well, but it cannot express the derived "on sale" logic,
  the cross-table joins, the source-specific UX, or the auth model without heavy plugins.

### 2.2 Request flow

1. In password mode, the auth middleware checks the session cookie (§8). Unauthenticated
   requests get a redirect to `/login`, or 401 for the API. `AUTH_MODE=none` skips this check
   after its explicit configuration guard rails pass.
2. The route parses query params into a per-tab pydantic `FilterState`. Unknown keys are
   ignored, and invalid values are dropped with a visible notice rather than causing a 422.
   A shared link with a stale param still renders.
3. The source checks its `SchemaStatus` (§4), which is cached and refreshed when the DB's
   snapshot token changes.
4. The query builder produces `(sql, params)` for the page query and for the count query.
5. `ReadOnlyDatabase.read()` runs both queries inside one short read transaction for a
   consistent snapshot. A progress-handler timeout guards the transaction.
6. The route renders the full page, or only the table fragment when `HX-Request: true`.

### 2.3 UI appearance

The UI is dark only. The page background is `#12151b`; panels use `#181c24` and `#1d222c`, with
`#262b36` borders. Main text is `#e7eaf0`, muted text is `#8b93a3`, and the accent is `#f2c14e`
with `#1b1406` text on accent buttons. Main, muted, and accent-button text each meet at least
4.5:1 contrast for normal text.

The compact header keeps navigation and page actions in one short row. Views share a compact
toolbar: common filters remain visible, while less-used filters sit under a “More” disclosure that
shows its active-filter count. Results use dense rows and compact spacing. The status page presents
each source as a status card.

Price history is rendered as server-side SVG step lines. Charts can show a dashed comparison line
and shaded unavailable periods, and support keyboard and pointer inspection. On narrow screens,
charts stay in a horizontally scrollable responsive box. Wishlist and video rows open a details
drawer inline, with a full detail page available as a regular link.

At 1100px and 820px, views hide lower-priority columns progressively; each view documents its
specific hidden columns below. Wishlist rows switch to a two-line layout at 620px. Coarse-pointer
form controls are at least 32px tall; rows are 31px tall and icon targets are at least 30 × 26px.

---

## 3. Data access layer (shared)

### 3.1 Opening databases read-only

Every connection is opened like this:

```python
sqlite3.connect(f"file:{quote(path)}?mode=ro", uri=True, check_same_thread=False,
                isolation_level=None, timeout=busy_timeout_s)
PRAGMA query_only = ON;        -- second guard against accidental writes
PRAGMA busy_timeout = <DB_BUSY_TIMEOUT_MS>;
PRAGMA trusted_schema = OFF;   -- foreign DB: don't run schema-defined functions
```

- `mode=ro` stops SQLite from creating, migrating, or checkpointing the file.
- **Never use `immutable=1` as the default.** It disables locking and change detection, so a
  concurrent write could produce torn reads. The only exception is the guarded fallback in
  §3.2.
- Connections are short-lived: one per request, from a small per-source pool of
  pre-opened connections, with `PRAGMA data_version` used to detect changes. They never
  stay inside a transaction between requests.
- **Mount shape depends on journal mode** (§3.5). Rollback-journal DBs are mounted as a
  single file. A WAL DB is mounted as its own dedicated directory. At startup the app
  checks that each source's mount shape matches its journal mode.
- `ReadOnlyDatabase._connect` installs the slow-query connection factory for ordinary reads,
  export snapshots, snapshot checks, and immutable fallback. Its cursor accumulates the time
  spent in `execute`, fetch calls, and each iteration step. Time spent by the caller between
  those calls is excluded. The first call that reaches `SLOW_QUERY_MS` (500 ms by default)
  emits one warning per statement, including when a timed call raises. `SLOW_QUERY_MS=0` uses
  the standard SQLite connection and cursor. Transaction deadlines are enforced separately.

### 3.2 Concurrency with the monitor writers

The upstream journal modes differ:

| Source | Journal mode | Writer pattern |
|---|---|---|
| wishlists | rollback (`DELETE`) | Periodic run. One write transaction per wishlist per cycle, which can insert thousands of observation rows. Default `sqlite3` busy timeout (5 s). |
| trakt | rollback (`DELETE`) | Periodic run. Many small autocommit-style transactions per cycle. Default busy timeout (5 s). |
| adult | **WAL** | Long-running daemon that holds its connection open. Small transactions. |

**Rollback-journal sources (wishlists, trakt).**
- A reader holds a SHARED lock for the duration of its read transaction. A writer that
  wants to commit must wait for all SHARED locks to clear, and it gives up after its own
  busy timeout (5 s by default upstream).
- **Design rule:** every read transaction is capped at `QUERY_TIMEOUT_MS` (default
  2000 ms, enforced by `set_progress_handler`). That keeps it well under the writers'
  5 s timeout, so the web UI can never cause a monitor's write to fail.
- Expensive derived data, such as reference prices, is computed once per snapshot and
  cached (§3.3). It is not recomputed on every request.
- While a writer holds PENDING or EXCLUSIVE, new readers get `SQLITE_BUSY`. The reader waits
  up to `DB_BUSY_TIMEOUT_MS` (default 1000 ms). If it still cannot read, it serves the last
  cached result for an identical query when one exists, marked "possibly stale". Otherwise
  it shows a "source busy, retrying" notice with an HTMX auto-retry after 2 s.
- **Hot journal.** If a writer crashed mid-transaction, a `-journal` file may be hot.
  - A read-only connection that can **see** the journal cannot roll it back. It gets "attempt
    to write a readonly database", which is safe. The source then reports `degraded:
    recovery pending (writer must reopen DB)`. The next monitor run recovers it.
  - With the **single-file mount** used for these sources (§3.5), the journal is invisible.
    The reader cannot detect the crash and silently reads the half-applied, uncommitted
    pages until the monitor's next run rolls them back. This is the accepted caveat of
    single-file mounts: it is rare, display-only, and self-healing.

**WAL source (adult).**
- Readers never block the writer and the writer never blocks readers. Each read
  transaction sees a consistent snapshot.
- A read-only reader works while the `-wal` and `-shm` files exist, even when the reader
  cannot write to them. That was verified with SQLite 3.46 using a read-only `-shm` file and
  a read-only directory.
- **Edge case:** when the writer closes cleanly, SQLite checkpoints and deletes `-wal` and
  `-shm`. A `mode=ro` reader in a read-only directory then fails with *"attempt to write a
  readonly database"* (`SQLITE_READONLY_CANTINIT`), which was also verified. Fallback order:
  1. If `-wal` does not exist, the main file is readable, and the source is on its dedicated
     read-only directory mount, retry the query with `mode=ro&immutable=1`. These verified
     conditions, rather than SQLite error text, decide whether to use the fallback. Mark the
     response `degraded: writer offline (immutable read)`.
     **This step is valid only when the DB's directory is mounted.** In a single-file
     mount, `-wal` *always* looks absent, so the fallback would silently serve stale data
     forever. The startup mount check (§3.5) refuses that configuration for WAL sources,
     so the fallback never runs there.
  2. Re-check on every request. As soon as `-wal` reappears, return to normal `mode=ro`.
  3. Accepted race: a writer that starts during the few-millisecond immutable read could
     produce one torn read. The result is only displayed, never persisted, and the next
     request corrects it.
- Do **not** checkpoint, and do **not** change the journal mode.

**Integration tests** reproduce every case above with a real writer subprocess and a
`chmod`-ed read-only directory (§9.4).

### 3.3 Snapshot token and caching

- `snapshot_token = (st_mtime_ns, st_size)` of the DB file and of the `-wal` file if
  present, plus `PRAGMA data_version` from the pooled connection.
- Per-source caches are keyed by the token and also capped by `CACHE_TTL_SECONDS`:
  - schema introspection result (§4),
  - facet value lists (wishlist names, platforms, formats, sites, creators, performers, tags,
    qualities),
  - derived reference prices and original first-seen times for wishlist items (§5.1.2,
    §5.1.3),
  - the last successful page result for each normalized query string (for the busy
    fallback).
- Caches are bounded in memory (LRU, `CACHE_MAX_ENTRIES`, default 256). Nothing is written
  to disk.

### 3.4 Query builder and sorting rules

- Filters map to **whitelisted SQL fragments with bound parameters**. User input never
  becomes an identifier, and `sort` values are looked up in a per-view dict of
  `{key: SortSpec(expr, default_dir, nulls="last")}`.
- Text search uses `LIKE ? ESCAPE '\'` with `%`, `_` and `\` escaped, case-insensitive for
  ASCII. Search is substring-based, matching the existing CLI's semantics. Multiple
  whitespace-separated terms are ANDed. Quoted phrases are kept together.
- NULL and unknown values always sort **last** in both directions, using `ORDER BY (expr IS
  NULL), expr <dir>`. Sentinel values such as `-1` price cents are converted to NULL in the
  select expression first (§5.1.1).
- A deterministic tiebreaker (the table's primary key) is always appended, so pages never
  overlap or skip rows.
- URL form: `?sort=<key>&dir=asc|desc`. Clicking an unsorted header uses that column's
  natural first direction: descending for dates, prices, discount %, and duration;
  ascending for text. Clicking it again flips the direction. Headers carry `aria-sort`.
- **Pagination:** `LIMIT/OFFSET` with `page` and `per_page` params. Page sizes are 25, 50,
  100, or 250, with a default of 50 (`DEFAULT_PAGE_SIZE`). The total comes from a
  `COUNT(*)` in the same read transaction. Every tab's working set is small (§6), so
  OFFSET cost is negligible, and there is no virtualization or keyset paging. If a source
  grows past about 50k filtered rows, keyset paging can be swapped in behind the same URL
  params.

### 3.5 Mount strategy: single file vs. directory

A Docker bind mount of a single file makes that file's **inode** appear at the mount path.
Sibling files in the host directory are not visible. SQLite finds its side files by
name next to the DB path (`<db>-journal`, `<db>-wal`, `<db>-shm`), so in a single-file
mount it looks for them in the container's directory, not the host's.

This was verified with SQLite 3.46. A hard link in another directory reproduces exactly
what a single-file bind mount presents: same inode, different sibling directory.

| Case | Single-file view | Directory view |
|---|---|---|
| WAL, writer live, recent commits still in the `-wal` | **Fails**: "disk I/O error" (writable container dir, where it also creates its own private `-wal`) or "attempt to write a readonly database" (read-only dir) | Works and sees every commit |
| WAL, writer offline, read with `immutable=1` | "Works" but **silently stale**: it returned the main-file state and missed every commit still in the host's `-wal` | Fallback only when `-wal` is genuinely absent (§3.2) |
| Rollback journal, normal operation | **Works**. POSIX locks live on the inode, so the reader's SHARED lock blocked the writer's commit exactly as it does through the directory, and later commits were visible | Works |
| Rollback journal, writer crashed with a hot journal | **Silently wrong**: it read the half-applied uncommitted transaction (1464 of 1500 rows changed in the test) | Fails safely with "readonly database" until the writer recovers |
| Host replaces the DB file by rename (for example a manual restore) | **Pinned to the old inode**: silently stale until the container restarts | Sees the new file |

Neither monitor's code ever renames, replaces, or `VACUUM INTO`s its DB file; a code
search turned up nothing. Replacement only happens if an operator restores a backup,
and the documented procedure after a restore is "restart storm-monitor-explorer".

**Decision per source:**

| Source | Journal | Mount | Why |
|---|---|---|---|
| wishlists | rollback | **Single file** (`…/wishlist_state.sqlite3:/data/wishlists.sqlite3:ro`) | It works for normal operation. The DB's directory also holds the monitor's `.env` (SMTP credentials), its config, its logs, and its debug dumps. A directory mount would expose those, and that is worse than the hot-journal caveat. |
| trakt | rollback | **Single file** | Same reasoning. The DB's directory holds the monitor's OAuth `tokens.env`. |
| adult | **WAL** | **Directory, and it must be dedicated** | A single-file mount does not work for WAL at all (table above). The DB currently shares its directory with persisted browser sessions (login cookies), so it must first move to its own subdirectory upstream. This is a **prerequisite** for deploying the adult tab: odoo task 676 (§0). |
| wishlist config (optional) | n/a | Single file | Used for display names only. Many editors save by writing a new file and renaming it, so after editing it restart storm-monitor-explorer, or use `WISHLIST_NAME_OVERRIDES` instead. |

Optional hardening, not required: giving the wishlist and trakt DBs dedicated directories
too would remove the hot-journal and rename caveats. The design does not depend on it.

**Startup mount check.** Parse `/proc/self/mountinfo` and the DB header (offsets 18 and
19 are 2 for WAL):
- **WAL DB that is itself a mount point** (a single-file mount): the source is marked
  `incompatible: WAL database must be mounted as a directory`, with a link to this section.
- **WAL DB in a writable directory bind mount:** the source is marked incompatible before a
  reader opens it; all monitor mounts must be read-only.
- **Rollback DB in a single-file mount:** `ok`. `/status` notes "single-file mount:
  hot-journal detection unavailable".
- **DB in a directory that contains files other than the DB and its side files:** a
  warning in `/status` ("DB directory is shared with N other files; consider a dedicated
  directory"). File names are not logged.

---

## 4. Schema-version detection and drift handling

None of the three monitors sets `PRAGMA user_version`. adult has a `schema_version` table,
but columns were later added without bumping it. All three migrate by `CREATE TABLE IF NOT
EXISTS` plus `ALTER TABLE ... ADD COLUMN`. As a result, **column order in long-lived
databases differs from the `CREATE TABLE` text in code.**

Rules:
1. **Never `SELECT *` and never access columns by position.** Always name columns and read
   rows as `sqlite3.Row`.
2. Each source declares a `SchemaSpec`:
   - `required`: tables and columns without which the tab cannot work.
   - `optional`: columns or tables that unlock features (capabilities).
   - `known_fingerprints`: a map of fingerprint to a human label, for logging and status
     only.
3. At startup and whenever the snapshot token changes, the source runs `PRAGMA
   table_info(<table>)` for each table it uses. It then computes:
   - `fingerprint = sha256(sorted (table, column, declared_type))[:12]`. This is
     order-independent, so column-order drift is harmless.
   - `capabilities`: a set of flags derived from the optional columns that are present.
     A capability can require **a group of columns, all or nothing**. For example the
     adult `pricing` cap needs all six pricing columns (§5.3.1). A partially migrated
     group counts as absent, and `/status` reports `degraded` with the missing members.
   - `status`: `ok`, `ok_unrecognized` (all requirements met, unfamiliar fingerprint),
     `degraded` (an optional feature is missing), or `incompatible` (a requirement is
     missing).
4. Each status is handled differently:
   - `ok_unrecognized` logs a warning once per fingerprint and is listed in `/status`. The
     UI works normally.
   - `degraded` hides the dependent filters and columns, with a small notice ("History
     unavailable: `item_observations` table not found").
   - **Planned capabilities** are a deliberate exception: features waiting on a known
     upstream task (for example the adult discount controls, odoo task 678). Their controls stay
     **visible but disabled**, labelled "unavailable" with the reason, so the feature can
     be discovered. Their absence alone does not make a source `degraded`. URL params
     that target an unavailable feature are ignored with a notice, so shared links
     still render.
   - `incompatible` shows an error panel in that tab naming the missing tables or columns.
     Other tabs are unaffected, and `/status` reports the source as failed.
   - Extra, unknown columns are ignored.
5. Value-level drift is normalized in the source adapters, not in templates. That covers
   timestamp formats, sentinels, JSON-in-TEXT, and legacy identifiers (§5).
6. Recommended upstream (decision D9): each monitor adopts `PRAGMA user_version`. When
   it is present, the spec records it in `/status` alongside the fingerprint. Detection
   stays column-based either way.

---

## 5. Per-source design

Shared conventions:
- **Timestamps.** Everything is stored as UTC. Inputs come as ISO-8601 with offset
  (wishlists, trakt) or as naive `YYYY-MM-DD HH:MM:SS`, which is SQLite `CURRENT_TIMESTAMP`
  and is treated as UTC (adult). They are displayed in `DISPLAY_TIMEZONE`, with the
  relative time in a `title` tooltip. Date-range filters accept dates in
  `DISPLAY_TIMEZONE` and are converted to UTC bounds. Comparisons are done in SQL with
  `julianday()` to tolerate both formats.
- **Money.** Normalized to integer cents plus a currency code in view models. The sources
  store integer cents (wishlists), REAL dollars (trakt), and TEXT dollars (adult). Price
  filters take dollar inputs.
- **External URLs** come from scraped third-party content and are untrusted. They are
  rendered as links only if the scheme is `http` or `https`. See §8.5 for
  `rel`/`referrerpolicy`.
- **Freshness.** Each source and each sub-collection (wishlist, site) shows a "last
  updated" time computed from the data. Data older than the source's `*_STALE_AFTER_HOURS`
  threshold gets a **stale** badge. A monitor's safety guards can block saves for a single
  list for weeks, and during that time its `items` rows keep showing the last accepted
  state. The UI must make that visible. **Decision D5:** stale data is always shown, with a
  badge, and is never hidden by default.
- **Common price and deal filters.** These are the same on every tab where the data
  supports them:
  - `discount_min` is a **dropdown**, not a free number. Its options are "All" (no filter),
    "Any discount" (`0`, meaning discount > 0), and `5`, `10`, … `90` (≥ N%), in 5%
    steps. Any other value is dropped with a notice. A minimum-discount dropdown replaces
    the fixed sale threshold of revision 1, so there is no global "on sale" percentage
    setting.
  - `price_below` is a dollar amount. It keeps items with a known price **strictly
    below** it. A `price_min` lower bound stays available under "More filters".
  - `age_min` and `age_max` are dropdowns of days (`7`, `14`, `30`, `60`, `90`, `180`, `365`,
    `730`), giving "has been around at least / at most N days". Each tab defines what age
    is measured from.
  - Items whose age is at least `LONG_STANDING_DAYS` (default 180) get a **long-standing**
    badge, so the oldest entries stand out in any sort.

### 5.1 Wishlists tab (`wishlist-monitor`)

#### 5.1.1 Schema mapping

| Table | Columns used | Notes |
|---|---|---|
| `items` (required) | `platform`, `wishlist_id`, `item_id` (PK), `name`, `price_cents`, `currency`, `product_url`, `image_url`, `available`, `first_seen`, `last_seen` | Current state of every item on every list. `first_seen` is preserved on upsert. Rows are deleted on removal. |
| `items.binding` (optional, cap `binding`) | | Format or variant label: a book binding, a media format, or a size for apparel such as `"S"` or `"32 DD/E"`. Empty string means none. |
| `items.compare_at_price_cents` (optional, cap `list_price`) | | Original or list price in cents. `-1` means unknown. Currently populated only by the Honey Birdette fetcher. |
| `events` (optional, cap `events`) | `id`, `ts`, `platform`, `wishlist_id`, `event_type` (`added`/`removed`/`price_change`), `item_id`, `name`, `from_price_cents`, `to_price_cents`, `run_id`?, `cycle_id`? | Price-change events are only written when the change passes the monitor's notification threshold. They are **not** a complete price history. Events are **never pruned**, so the earliest `added` event is the best record of when an item first appeared (§5.1.3). No index; this table is small. |
| `item_observations` (optional, cap `history`) | `observed_at`, `platform`, `wishlist_id`, `item_id`, `name`, `price_cents`, `currency`, `available`, `present`, `binding`, `compare_at_price_cents`? | One row per item per successful poll. `present = 0` marks disappearance. **Pruned upstream** after `OBSERVATION_RETENTION_DAYS` (default 120). Indexed on `(platform, wishlist_id, item_id, observed_at, id)`. |

Value quirks to normalize:
- `price_cents = -1` means an unknown price, typically an unavailable Amazon item. Treat it
  as NULL. `compare_at_price_cents` of `-1`, `0`, or NULL means unknown. Absence rows in
  `item_observations` store a NULL price.
- `wishlist_id` is **the raw `identifier` string from the monitor's config file**. It may be
  a full URL or a bare ID or username, and both forms can appear for the same platform. A
  list whose identifier was later rewritten in the config appears under two
  `wishlist_id`s. The orphaned one stops updating and shows as stale.
- **Wishlist display names are not in the DB.** They live in the monitor's JSON config
  (`wishlists[].name`, `.identifier`, `.platform`). Name resolution, in order:
  1. `WISHLIST_NAME_OVERRIDES`, a JSON map from identifier to name.
  2. `WISHLIST_CONFIG_PATH`, which is optional and mounted read-only. The app reads **only**
     `platform`, `name`, `identifier`, and `enabled`. It ignores recipients and options.
  3. A fallback label derived from the identifier, such as `amazon:<list id>` or
     `throne:<username>`.
  Matching is exact first, then on a normalized key: strip the scheme and host, take the
  last path segment, and lowercase it. That way `https://<host>/<user>` and `<user>`
  resolve to the same name.
- Wishlist URL: reproduce the monitor's `_wishlist_url()` rules. Use the identifier as-is
  when it is a URL. Otherwise use the platform URL template, configurable via
  `WISHLIST_URL_TEMPLATES` with defaults for amazon and throne.
- The Items view's optional `owner` filter groups resolved display names by the first exact
  ` - ` separator. A selected owner matches lists across platforms; names without that separator
  are not included in the owner dropdown.
- Config entries that have **no rows** in the DB are listed in the Lists view as "never
  stored". DB lists with **no config entry** are listed as "not in config (orphaned)".
- **`items.first_seen` is reset whenever an item is removed and re-added.** The `items` row
  is deleted on removal and re-inserted with a new `first_seen`. Scrape flakiness and
  identity churn cause frequent remove/re-add cycles, so on a long-lived database
  `first_seen` can badly understate how long an item has really been on a list. Age uses
  the earliest `added` event instead (§5.1.3).

#### 5.1.2 "On sale" definition

The DB has a real list price only where `compare_at_price_cents > 0`, which today means
Honey Birdette only. For Amazon and Throne items, sale state has to be derived from
history. The UI makes the basis explicit:

| `sale_basis` | Applies when | Reference price | Discount % |
|---|---|---|---|
| `list_price` | `compare_at_price_cents > price_cents > 0` | `compare_at_price_cents` | `1 - price/compare_at` |
| `price_drop` | No list price, `history` capability present | Highest known price (`price_cents > 0`) for the same `(platform, wishlist_id, item_id)` in `item_observations` within the last `WISHLIST_SALE_LOOKBACK_DAYS` (default 90; values above the upstream retention period are clamped and flagged in `/status`) | `1 - price/reference` |
| `last_change` | No list price, no `history`, but `events` present | `from_price_cents` of the most recent `price_change` event, if it was a decrease | same |

There is no fixed sale threshold. The `discount_min` dropdown (§5, shared conventions)
picks the minimum discount. Any value other than "All" keeps only items that:
- have a known current price,
- have a reference price,
- meet `discount_pct ≥ discount_min`, or `> 0` for "Any discount".

When `discount_min` is set, the `available` filter defaults to `yes`, because an
unavailable item can't be bought at its discounted price. The user can override that
default.

The Lists view's "On sale" count uses "Any discount".

- The Discount column shows the basis as an icon, with a tooltip such as "vs list price"
  or "vs 90-day high".
- Items with too little history, such as a list that started being monitored recently,
  simply have no reference price. The UI says "insufficient history" rather than "not on
  sale".
- Reference prices are computed once per snapshot token for all current items with one
  correlated subquery per item over the observation index. On a dataset of about 1k
  current items and about 500k observations, this measured 60–350 ms depending on the
  lookback, which is why it is cached and never recomputed per request.

#### 5.1.3 Age on list

The age column and filter highlight items that have been wanted the longest without being
bought. Bought items leave the list, so every current row is still unpurchased.

- `original_first_seen` is `MIN(earliest 'added' event ts for the same (platform,
  wishlist_id, item_id), items.first_seen)`. Without the `events` capability it falls back
  to `items.first_seen` and shows a "may be understated" notice.
- `age_days = now − original_first_seen`.
- **Lower bound.** The monitor cannot know when an item was added before it began
  tracking the list. When an item's first `added` event is in the same cycle as the list's
  earliest recorded event, the age is displayed as "≥ N days (since tracking began)".
  Sorting and filtering use the plain value.
- Per platform:
  - Amazon and Throne: the time on the wishlist, as described above.
  - Honey Birdette: the Honey Birdette "list" is a sale watch, not a wishlist, so the
    column means "time since this markdown was first detected". The column header tooltip
    says so for those rows.
- The map is computed once per snapshot token by one grouped query over `events`. It is
  cached with the reference prices.

#### 5.1.4 Views

**(a) Items** (`/wishlists`, the default view). One row per current `items` row.

Filters (all in the URL):

| Param | Type | Behaviour |
|---|---|---|
| `q` | text | Substring match on `name`. Checking `q_in=url` also matches `product_url` and `item_id`. This replaces the CLI search. |
| `platform` | multi facet | `amazon`, `throne`, `honeybirdette`. Values come from `SELECT DISTINCT`. |
| `list` | multi facet | Wishlist keys, with display names grouped by platform. |
| `discount_min` | dropdown: All / Any discount / 5…90 (step 5) | §5.1.2. Replaces revision 1's `on_sale` boolean and `discount_max`. |
| `sale_basis` | multi | `list_price`, `price_drop`, `last_change`. Shown only when `discount_min` is set. |
| `price_below` | $ | Current price strictly below the amount (known prices only). |
| `price_min` | $ | Under "More filters". |
| `price_known` | `any` / `known` / `unknown` | Unknown means the `-1` sentinel. |
| `available` | `any` / `yes` / `no` | Default `any`, or `yes` while `discount_min` is set. |
| `format` | multi facet | `binding` values. Hidden when the `binding` capability is absent or every value is empty. |
| `age_min`, `age_max` | dropdown, days | On `age_days` (§5.1.3). For example `age_min=365` means "on the list for a year or more". |
| `long_standing` | bool | Shorthand for `age_min=LONG_STANDING_DAYS`. |
| `added_after`, `added_before` | date | On `original_first_seen`, under "More filters". |
| `seen_after` | date | On `last_seen`. |
| `freshness` | `all` / `fresh` / `stale` | Default `all`. Stale rows carry a badge. A summary line reports "N rows from M stale lists" with a one-click toggle. |
| `changed_within` | days | Has a `price_change` event (or an observation price change) within N days. |

Columns:

| Column | Sortable | Sort key / notes |
|---|---|---|
| Image | No | Has no meaningful order. Hidden when `SHOW_THUMBNAILS=false`. |
| Name | Yes | `name COLLATE NOCASE`. Links to item detail. |
| Wishlist | Yes | Resolved display name. Sorted via a `CASE` mapping built from the resolved-name table, passed as bound params. |
| Platform | Yes | |
| Format / size | Yes | `NULLIF(binding,'')`. |
| Price | Yes | Normalized cents. Unknown values sort last. |
| Reference | Yes | List price or derived reference. |
| Discount % | Yes | Null sorts last. This is the default sort while `discount_min` is set. |
| Available | Yes | |
| On list for | Yes | `age_days` (§5.1.3), shown as "1 y 2 mo" and similar, with the long-standing badge. Sort key `age`; descending puts the oldest first. **Default sort** (descending) when no discount filter is active. |
| Last seen | Yes | Shows the stale badge when applicable. |
| Links | No | Product and list links. Action cells have no order. |

The default sort is `age desc`, so the longest-unpurchased items come first. With
`discount_min` set, it becomes `discount desc`. The exact `original_first_seen` timestamp
is shown in the "On list for" tooltip, so there is no separate "First seen" column.

The Items view uses a compact, wrapping toolbar in a bordered panel. Search, URL/ID search,
platform, owner, wishlist, availability, discount, and price-below controls are visible. Facet
controls use checkbox dropdowns while retaining their existing query parameter names. Less-used
filters are grouped under a disclosure that reports how many of those filters are active. Search
submits explicitly; changing a control does not submit the form. Text size is adjustable and saved
in browser storage. The result count, saved-view chips, row legend, notices, stale summary, and
current-query CSV/JSON links follow the toolbar.

Wishlist result rows are 25px tall on pointer devices, with 2px vertical and 7px horizontal cell
padding. The header stays pinned while results scroll inside their own panel. Sale rows use the
accent-soft background; stale rows are muted and retain the `badge badge-stale` marker. Wishlist
names use a deterministic 24-color class based on the resolved name, and platform badges derive
their short label from the platform value. At 1100px the Format, Reference, and extra legend fields
hide; at 820px Last seen and the legend hide and titles shorten; at 620px each result uses a compact
two-line layout. Coarse-pointer controls are 32px tall, rows are 31px tall, and icon buttons are at
least 30×26px. Each row's details link keeps a normal item-page link and loads the existing facts,
history, and price chart fragment into a full-width row when HTMX is available.

**(b) Changes** (`/wishlists/changes`). The `events` feed, shown only with the `events`
capability.
- Filters: `type` (multi), `platform`, `list`, `q` (on the event's `name`), date range on
  `ts`, `change_min` / `change_max` (signed %, for price changes), and `direction`
  (up/down).
- Columns: Time (sortable, default desc), Wishlist (sortable), Item (sortable), Event
  (sortable), From (sortable), To (sortable), Change % (sortable, computed). Removed items
  link to their history if observations exist. Event badges retain a text label and use the
  shared green, red, accent, and purple palette for added, removed, price, and availability
  changes. The platform appears with each resolved wishlist name. All filters stay visible;
  the Platform column hides at 1100px. Changes and Lists use the shared dense 25px row styling.

**(c) Lists** (`/wishlists/lists`). One row per wishlist, unioning the DB's lists with the
configured lists.
- Columns: Name, Platform, Items, Available, On sale (any discount), Unknown-price count,
  Oldest item (max `age_days`), Last updated (max `last_seen`, falling back to max
  `observed_at`), Status (`fresh` / `stale` / `never stored` / `orphaned`, where stale
  rows get a badge and are never hidden), and Links.
- Every column is sortable except Links. The default sort is Name ascending.
- Clicking a count drills into the Items view with that list pre-filtered.
- Unknown price and Oldest item columns hide below 820px. Count links preserve the list and
  platform filters, and the list URL remains available from the Links column.

**(d) Item detail** (`/wishlists/item?platform=&list=&id=`).
- Current state, all links, and a price/availability chart from the complete retained observation
  history (about 120 days), independent of the paginated table. The chart is a server-rendered,
  accessible SVG step chart with gaps for missing, non-positive, or absent-item prices; unavailable
  periods are shaded and a compare-at price is dashed. One priced observation is shown as text.
  Chart dates and labels use `DISPLAY_TIMEZONE`; mixed currencies are identified in a note.
- Below that: the item's events, and its observation table, paginated, sorted by time
  descending, with time as the only sortable column. Money values use the shared money formatter.
- The item row's History drawer loads the same chart and a paginated observation table through
  the item detail route; its chart always uses the full retained history.

### 5.2 Trakt tab (`trakt-watchlist-monitor`)

> **Prerequisite odoo task 671 (§0, decision D3):** this tab requires the `watchlist_items` table
> described in §5.2.4, which trakt-watchlist-monitor must add first. That change is
> scheduled before this tab's phase.
> **There is no IDs-only interim tab.** If the table is missing, the source reports
> `incompatible: requires trakt-watchlist-monitor with the watchlist_items table`, and the
> tab shows that message instead of data.
>
> Why no interim tab: a list of bare numeric IDs isn't useful for browsing or searching,
> since every row would need a click-through to identify. Building it would also mean a
> second code path, plus fixtures, tests, and a staleness heuristic, all thrown away once
> the table exists. The prerequisite is small and lands first anyway.

#### 5.2.1 Schema mapping

| Table | Columns | Notes |
|---|---|---|
| `watchlist_items` (**required**, added upstream) | `trakt_id`, `media_type`, `title`, `year`, `trakt_slug`, `tmdb_id`, `imdb_id`, `listed_at`, `in_watchlist`, `in_collection`, `justwatch_url`, `image_url`, `first_seen_at`, `last_seen_at` | One row per watchlist title, PK `(trakt_id, media_type)`. `listed_at` is Trakt's own "added to watchlist" time. `in_watchlist = 0` marks titles that have left the watchlist. Full DDL is in §5.2.4. |
| `watchlist_items` sale-state columns (optional, cap `sale_state`) | `on_sale`, `reference_price`, `evaluated_at` | When present, these are the monitor's own per-cycle sale decision and are used verbatim instead of the approximation in §5.2.2. |
| `price_history` (required) | `id`, `trakt_id`, `media_type` (`movie`/`show`), `quality` (`UHD`/`HD`/`SD`), `price` REAL, `currency`, `observed_at` | **Despite the name, this is not history.** `UNIQUE(trakt_id, media_type, quality) ON CONFLICT REPLACE` keeps one row per tuple, holding the *last* price written. When an item's best quality tier changes, the old tier's row stays behind and goes stale. Rows for titles removed from the watchlist also stay behind. |
| `notification_log` (optional, cap `notifications`) | `trakt_id`, `media_type`, `quality`, `notified_at`, `price`, `original_price` | One row per alert sent. `original_price = 0.0` marks a "first observation already below the absolute sale threshold" alert. |

Without `watchlist_items`, the database stores only numeric Trakt IDs: no titles, slugs,
years, or artwork. That is why the table is a prerequisite.

#### 5.2.2 Derived fields

- **Row set:** `watchlist_items` left-joined to the title's current offer. A title with no
  Amazon buy offer still appears, with an empty price, so "on my watchlist but not
  buyable" is visible too.
- **Current offer:** for each `(trakt_id, media_type)`, the `price_history` row with the
  greatest `observed_at`. Other quality rows for the same title are "superseded". They are
  hidden by default and can be shown with `show_superseded=1`.
- **Watchlist status:** from `in_watchlist` and `in_collection`. `current` means on the
  watchlist and not collected, `collected` means collected, `removed` means
  `in_watchlist = 0`. This replaces revision 1's observed-at staleness heuristic. Source
  freshness (max `last_seen_at`) is still reported, and stale data still gets a badge.
- **Last alert:** the latest `notification_log` row for the offer's tuple, with its
  `price` and `original_price`.
- **Discount % (the "drop"):**
  - With `sale_state`: `1 - price / reference_price`.
  - Otherwise: `1 - current_price / last_alert.original_price`, when `original_price > 0`
    and `current_price ≤ last_alert.price`. In other words, the sale that triggered the
    last alert is still in effect. Otherwise the discount is NULL ("no active drop").
- **Monitor sale flag:**
  - With `sale_state`: `on_sale` verbatim.
  - Otherwise, approximated: `current_price < TRAKT_SALE_PRICE_THRESHOLD`, or the
    discount above is non-NULL. The tooltip says when the value is approximated.
- **Age on watchlist:** `now − listed_at`, falling back to `first_seen_at` when `listed_at`
  is NULL. Only `listed_at` reflects time before monitoring began.

#### 5.2.3 Views

**(a) Watchlist prices** (`/trakt`).

The Watchlist and Alerts views share a compact tab row linking to their existing routes.
Search, type, quality, discount, price-below, status, and buyable filters are visible on the
watchlist toolbar; less-used filters are under More. Alerts keeps search, type, quality,
discount, and price-below visible, with its date range under More. Quality facets use
checkbox dropdowns while keeping the `quality` query key.

Filters:

The shared toolbar keeps Search, Search in, Site, Creator, Performer, Tags, and Pricing visible.
Type, duration, price, first-seen dates, sale controls, age, notification state, delivery status,
and page size are grouped under “More (n active)”. Facets use checkbox dropdowns with the
existing query parameter names. When a source lacks pricing or history support, the disabled and
unavailable labels remain visible as applicable.
- `q`: substring match on `title`. A bare number also matches `trakt_id` or `tmdb_id`
  exactly.
- `type`: movie/show.
- `quality`: multi.
- `discount_min`: the shared dropdown (§5), applied to Discount %.
- `price_below`: $, on the current price. `price_min` is under "More filters".
- `monitor_sale`: bool, the monitor sale flag (§5.2.2).
- `buyable`: `any` / `yes` / `no`, meaning whether a current Amazon offer exists.
- `age_min` / `age_max`: the shared dropdowns, on age on watchlist.
- `year_min` / `year_max`: release year.
- `alerted_within`: days.
- `status`: `current` (default), `collected`, `removed`, or `all`.
- `show_superseded`: bool.

Columns:

| Column | Sortable | Notes |
|---|---|---|
| Poster | No | An image has no order. `SHOW_THUMBNAILS` applies. |
| Title | Yes | NOCASE. Links to Trakt (slug) and JustWatch. |
| Year | Yes | |
| Type | Yes | |
| Quality | Yes | Uses the ordinal UHD > HD > SD, not alphabetical order. |
| Price | Yes | Null (not buyable) sorts last. |
| Pre-drop price | Yes | The reference price. Shows a dash when there is none. |
| Discount % | Yes | Null sorts last. **Default sort** (descending) while `discount_min` is set. |
| Monitor sale | Yes | |
| On watchlist for | Yes | Sort key `age`. Has the long-standing badge. **Default sort** (descending) otherwise, mirroring the wishlists tab: the longest-wanted titles come first. |
| Last observed | Yes | Price observation time. |
| Last alert | Yes | |

At 1100px, Pre-drop price, Monitor sale, and Last alert hide on the watchlist, and Pre-drop
hides on Alerts. At 820px, Last observed hides on the watchlist. Sortable headers remain linked
with their `aria-sort` state at every width.

**(b) Alerts** (`/trakt/alerts`). `notification_log` joined to `watchlist_items` for
titles, as a feed.
- Filters: `type`, `quality`, date range, `discount_min` (on that alert's own drop,
  `1 - price/original_price`), `price_below`, and `q`.
- Columns: Time (default desc), Title, Type, Quality, Price, Pre-drop, and Drop %. All are
  sortable.

#### 5.2.4 Titles: the upstream `watchlist_items` table (prerequisite)

Decided (D3): trakt-watchlist-monitor adds this table, and that work happens first:

```sql
CREATE TABLE IF NOT EXISTS watchlist_items (
    trakt_id      INTEGER NOT NULL,
    media_type    TEXT    NOT NULL,           -- 'movie' | 'show'
    title         TEXT    NOT NULL,
    year          INTEGER,
    trakt_slug    TEXT,
    tmdb_id       INTEGER,
    imdb_id       TEXT,
    listed_at     TEXT,                       -- Trakt watchlist 'listed_at' (ISO-8601 UTC)
    in_watchlist  INTEGER NOT NULL DEFAULT 1, -- 0 once no longer on the watchlist
    in_collection INTEGER NOT NULL DEFAULT 0, -- 1 if excluded because already collected
    justwatch_url TEXT,
    image_url     TEXT,
    first_seen_at TEXT    NOT NULL,
    last_seen_at  TEXT    NOT NULL,
    PRIMARY KEY (trakt_id, media_type)
);
-- optional, same change: on_sale INTEGER, reference_price REAL, evaluated_at TEXT
```

Upstream rules:
- Upsert all raw watchlist items on every **successful** fetch.
- Set `in_watchlist = 0` for rows absent from a complete fetch.
- Never write on a failed or partial fetch.
- Never overwrite a known value with NULL.
- Set `PRAGMA user_version`.

Rejected alternatives:
- **The web app calls the Trakt API itself.** That needs outbound network access and API
  credentials in the web container, rate-limit handling, and a writable cache, and it
  breaks the "only show what the monitors stored" principle.
- **An IDs-only interim tab.** See the prerequisite note at the top of §5.2.

### 5.3 Adult tab (`adult-sub-monitor`)

Purpose, stated neutrally: list the videos the monitor has detected across configured
**subscription sites** and **per-video purchase sites**, with their stored metadata. For
per-video purchase rows only, it also shows price movements (§5.3.3).

The tab label is configurable (`ADULT_TAB_LABEL`, default `Videos`), and so is its URL path
segment (`ADULT_TAB_SLUG`, default `videos`). Neither the label nor the path needs to
reveal the content type.

> **Deployment prerequisite odoo task 676 (§0, decision D6):** this DB uses WAL, so it must be
> mounted as a directory (§3.5). That directory must contain only the DB and its side
> files, so upstream moves the DB into a dedicated subdirectory, separate from persisted
> browser sessions, before this tab is deployed. The code can be built and tested against
> fixtures before then.
>
> **Feature prerequisite odoo task 678 (§0, decision D14):** the discount filter and sale columns
> need upstream price tracking. Until it exists they degrade to "unavailable" (§5.3.3),
> and the rest of the tab is unaffected.

#### 5.3.1 Schema mapping

| Table | Columns | Notes |
|---|---|---|
| `seen_items` (required) | `site_name`, `item_id` (PK), `title`, `url`, `first_seen_at`, `notified_at` | One row per detected video. Today it is never updated after insert, except to set `notified_at`. |
| `seen_items` (optional caps) | `thumbnail_url`, `performers` (JSON array TEXT), `tags` (JSON array TEXT), `duration` (TEXT `MM:SS` or `H:MM:SS`), `price` (TEXT decimal dollars, the price at first detection), `video_type`, `creator`, `description` | Each column unlocks its filter or column. JSON columns are parsed with SQLite's JSON1 `json_each()`; a malformed JSON value is treated as an empty list via `json_valid()`. |
| `seen_items` pricing columns (optional, cap `pricing`, added upstream by odoo task 678) | `video_id`, `pricing_model` (`per_video` \| `subscription`), `first_price_cents`, `current_price_cents`, `list_price_cents` (NULL when the site exposes none), `price_checked_at` | The current price is re-observed periodically for per-video rows. `pricing_model` is the authoritative per-row eligibility flag for anything sale-related. **All six columns are required together** for the cap; a partial set counts as absent and is reported in `/status`. |
| `price_observations` (optional, cap `price_history`, added upstream by odoo task 678) | `site_name`, `video_id`, `observed_at`, `price_cents`, `list_price_cents`, `currency` | Rows are recorded **on change only** (the first observation is always recorded). `price_checked_at` on the item is the "still verified" heartbeat. Indexed on `(site_name, video_id, observed_at)`. |
| `failed_notifications` (optional, cap `delivery`) | `site_name`, `item_id`, `attempt_count`, `last_error`, `last_attempted_at` | Shown as a "delivery failing" badge and filter. |
| `site_scan_state` (optional, cap `site_scan`, upstream schema v4) | `site_name` (PK), `last_success_at` | One row per subscription site: the time of its last successful listing scan. **This is the authority for subscription freshness** (see below). Absent on older monitor versions. |
| `seen_items.last_scanned_at` (optional, cap `scan_timestamps`, upstream schema v5) | `last_scanned_at` | Time the video was last seen in a successful subscription scan. Set on subscription sites (Venus and WowGirls) and written in the same transaction as their `site_scan_state` row. NULL on rows that were never scanned under v5, and on per-video purchase rows. Shown as "Last scanned" in the video detail and as `last_scanned_at` in the JSON API. |
| `schema_version` | `version` | Shown in `/status` only. Columns were added after version 1 without bumping it, so detection relies on columns (§4). If upstream adopts `PRAGMA user_version` (odoo task 678 sets it), that is shown too. |

Value quirks:
- **`site_name` is the site's display name.** Schema v3 removes legacy key-named rows
  when a matching display-named row exists. The explorer reads the stored value as-is
  and does not alias or normalize site names. The monitor's config file is **not** read,
  because it can contain credentials and webhook URLs (§8.6).
- `price` is TEXT. Filtering and sorting use `CAST(price AS REAL)`, guarded with a numeric
  `GLOB` check so non-numeric text becomes NULL. With the `pricing` cap, the integer
  `current_price_cents` is used instead.
- **Per-video vs. subscription rows.**
  - With `pricing`, the row's `pricing_model` decides.
  - Without it, a row is treated as per-video when `price IS NOT NULL`, and as subscription
    otherwise. Subscription sites have no per-item price, so this matches today's data.
    The fallback is only used for the "Pricing" facet and labels, never to enable
    discounts.
- Identity: `item_id` is the full URL, which includes a slug. The same numeric video ID can
  therefore appear twice under different slugs (upstream odoo task 590). With `pricing`, rows are
  grouped by `(site_name, video_id)` for price joins. The video list itself still shows one
  row per `item_id`, with a "possible duplicate" badge when a `video_id` repeats.
- `duration` is parsed to seconds in SQL (`MM:SS` or `H:MM:SS`). Unparseable values become
  NULL.
- `performers` is filled for subscription-site rows and `creator` for per-video purchase
  rows. The UI shows a combined **"People"** column, with separate facets.
- `notified_at IS NULL` means either the item was ingested without notification (for
  example during an initial backfill or with notifications disabled) or delivery is
  pending. The `delivery` capability tells these apart.
- **Subscription-site freshness.** With the `site_scan` capability, a subscription site is
  fresh when its `site_scan_state.last_success_at` is within the adult stale threshold. A
  site with no heartbeat row is stale, because the monitor has not recorded a successful
  scan for it. Recent notifications do not keep a site fresh. Without the capability (older
  monitor versions), freshness falls back to `COALESCE(notified_at, first_seen_at)`, the
  pre-v4 proxy. Per-video purchase sites keep using `price_checked_at`.

#### 5.3.2 View: Videos (`/<ADULT_TAB_SLUG>`)

Filters:

| Param | Type | Notes |
|---|---|---|
| `q` | text | Substring match on `title`. `q_in=desc` also matches `description`. |
| `site` | multi facet | The distinct stored `site_name` values, used as-is (§5.3.1). |
| `pricing` | `all` / `per_video` / `subscription` | Default `all`. Labelled "Pricing: per-video purchase / subscription". |
| `creator` | multi facet | Distinct `creator` values. |
| `performer` | multi facet | From `json_each(performers)`, with typeahead. |
| `tag` | multi facet, with `tag_mode=any\|all` | From `json_each(tags)`. Typeahead uses a cached distinct-tag list, since there can be thousands of distinct tags. |
| `type` | multi facet | `video_type`. NULL is shown as "(none)". |
| `discount_min` | shared dropdown: All / Any discount / 5…90 (step 5) | §5.3.3. **Per-video rows only.** While it is set, subscription rows are excluded and a notice says "Discount filters apply to per-video purchase sites only. N subscription-site videos are not shown." Without the `pricing` cap, the control is shown **disabled**, with "Unavailable: this database has no price tracking yet". A `discount_min` in the URL is then ignored, with a notice. |
| `sale_basis` | multi: `list_price`, `price_drop`, `below_first` | Shown only while `discount_min` is set. `price_drop` needs the `price_history` cap. |
| `price_below` | $ | Current price strictly below the amount: `current_price_cents` with `pricing`, otherwise the first-seen `price`. Rows without a price, such as subscription rows, are excluded while it is set. `price_min` is under "More filters". |
| `dur_min`, `dur_max` | minutes | |
| `age_min`, `age_max` | shared day dropdowns | Age is the time since the monitor first detected the video (`first_seen_at`). `age_max=7` means "new this week". |
| `seen_after`, `seen_before` | date | On `first_seen_at`, under "More filters". |
| `notified` | `any` / `yes` / `no` | |
| `delivery_failing` | bool | Requires the `delivery` capability. |

Columns:

| Column | Sortable | Notes |
|---|---|---|
| Thumbnail | No | **Off by default** (`ADULT_SHOW_THUMBNAILS=false`). See §8.5. |
| Title | Yes | NOCASE. Links out. |
| Site | Yes | Uses the canonical name. |
| People | Yes | Sorts by `creator`, then by the first performer, both NOCASE. |
| Type | Yes | |
| Duration | Yes | Parsed seconds. Null sorts last. |
| Price | Yes | Current price (or first-seen price without `pricing`), shown numerically. The tooltip shows the first-seen price and "checked <time>". Null sorts last. Subscription rows show "—". |
| Reference | Yes | List price or derived reference (§5.3.3). Present only with `pricing`. Null sorts last. |
| Discount % | Yes | Present only with `pricing`. The sale-basis icon has a tooltip. **Subscription rows show a muted "N/A (subscription)"** and always sort last in both directions, like NULLs. Per-video rows with no reference show "—". **Default sort** (descending) while `discount_min` is set. |
| Tags | No | A multi-value list has no single meaningful order. Tags are shown as chips, and clicking a chip adds a `tag` filter. |
| First seen | Yes | Shows the date, with the age ("3 d ago") as secondary text. **Default sort** (descending, newest first) when no discount filter is active. The tab's purpose is "what's new", so it does not use the wishlist-style oldest-first default. |
| Notified | Yes | |

The long-standing badge is not used on this tab. Age here means "how long ago it was
released or detected", not "how long it has been wanted".

The dense table uses 25 px rows. Type, Reference, Notified, and Tags hide at widths up to
1100 px; Site and First seen hide at widths up to 820 px. Every row has an “Open details” page
link and an inline drawer control. The drawer request returns only the detail row for HTMX, with
video facts, description (escaped, with line breaks preserved), and the full tag list. Per-video
purchase rows with `price_history` also show an accessible SVG step chart based on the complete
change-only history, followed by the paginated observation table. The chart extends its final
step to `price_checked_at` when available. Subscription rows show no per-video chart. The
title-and-quality source retains only a latest price by title and quality, so no observation-series
chart is shown there. Charts share a scrollable 640-by-280 viewBox, keyboard navigation, and
pointer/touch date-and-price inspection; tables remain the text alternative. The chart's delegated
handlers continue to work after HTMX swaps the drawer into the page. CSV and JSON links include
the current query so exports retain active filters and sort order.

#### 5.3.3 Sale and discount logic (per-video purchase rows only)

Eligibility: `pricing_model = 'per_video'` **and** `current_price_cents` is known. Every
other row has discount N/A and never matches `discount_min`.

| `sale_basis` | Applies when | Reference | Requires |
|---|---|---|---|
| `list_price` | `list_price_cents > current_price_cents > 0` | `list_price_cents` | `pricing` |
| `price_drop` | No list price. The current price is below the highest `price_cents` observed for the same `(site_name, video_id)` within `ADULT_SALE_LOOKBACK_DAYS` (default 90) | that maximum | `pricing` + `price_history` |
| `below_first` | Neither of the above, and `current_price_cents < first_price_cents` | `first_price_cents` | `pricing` |

`discount_pct = 1 - current / reference`. The precedence is the order in the table: the
first basis that applies wins.

Freshness: when `price_checked_at` is older than `ADULT_PRICE_STALE_AFTER_HOURS` (default
168, a week), the price shows a stale badge, as the wishlist lists do (D5). Stale prices
are still filtered and sorted, never hidden.

Graceful degradation, decided by the schema capabilities in §4:

| Capabilities present | Discount UI |
|---|---|
| neither | The `discount_min` control is disabled and marked "unavailable". The Reference and Discount % columns are hidden. The tab notice reads "Price tracking not available in this database". |
| `pricing` only | Discounts work for the `list_price` and `below_first` bases. `price_drop` is listed as unavailable in the `sale_basis` control. |
| `pricing` + `price_history` | Full functionality. |
| partial `pricing` column set | Treated as neither. `/status` reports `degraded: incomplete pricing columns (…)`. |

Reference prices for the `price_drop` basis are computed once per snapshot token, using the
same caching as the wishlist reference prices (§3.3).

---

## 6. Performance

Design sizing: up to 10k current wishlist items, 5M observation rows, 5k Trakt rows, and
50k adult rows on a single small container (one vCPU, 256 MB RAM).

| Operation | Strategy | Target (p95) |
|---|---|---|
| Wishlist items page with filters | Table scan of `items` joined to the cached reference-price map | < 50 ms |
| Reference-price computation | Indexed correlated subquery per current item, once per snapshot token | < 500 ms, off the request path where possible: warm on startup and recompute lazily on the first request after a token change |
| Original first-seen map (age) | One `GROUP BY platform, wishlist_id, item_id` over `added` events, once per snapshot token, cached with the reference prices | < 50 ms |
| Facet lists | Cached per token | < 5 ms after the first load |
| Item detail history | Index range scan on `idx_item_observations_item_time` using **equality on all three key columns** (never `LIKE`) | < 50 ms |
| Changes feed | `events` ordered by `id` with LIMIT. This table has no index, but it is small enough. | < 30 ms |
| Adult tag and performer filters | `EXISTS (SELECT 1 FROM json_each(tags) WHERE value IN (...))` | < 100 ms at 50k rows |
| Adult `price_drop` reference prices (with odoo task 678) | Per-`(site_name, video_id)` max over the indexed, change-only `price_observations`, once per snapshot token | < 200 ms at 50k per-video rows |
| Any request | Hard cap of `QUERY_TIMEOUT_MS` (2000 ms) on the read transaction (§3.2) | — |

- The app cannot add indexes to read-only DBs. If a query needs one, the fix is an upstream
  migration in the monitor. Missing indexes are documented here as upstream suggestions,
  not worked around with copies.
- uvicorn runs 1 worker by default (`WEB_WORKERS`). The threadpool size is bounded at 8
  concurrent requests. Caches are per process, so going multi-worker multiplies cache
  memory.
- `/status` reports query timings: the last value and an exponentially weighted moving
  average for each source.

---

## 7. Configuration

All configuration goes through **pydantic-settings** (`src/storm_monitor_explorer/config.py`,
`settings = Settings()`). Application code never calls `os.getenv`.

Sources are layered, highest priority first:
1. real environment variables,
2. the `.env` file at `ENV_FILE` (default `/app/.env` in the container, `./.env` locally),
   which is bind-mounted read-only in Docker,
3. defaults.

The `.env` file is optional. A missing file is not an error. Compose's `env_file:` is
**not** used, because some NAS Compose front-ends don't support it. The `.env` is
bind-mounted as a file instead.

| Variable | Default | Purpose |
|---|---|---|
| **General** | | |
| `ENV_FILE` | `/app/.env` | Path of the dotenv file. This is read from the real environment only. |
| `APP_VERSION` | `""` | Set from a build arg. Shown in the footer and in `/status`. |
| `HOST` | `0.0.0.0` | Bind address. |
| `PORT` | `8080` | |
| `ROOT_PATH` | `""` | URL prefix when served under a sub-path behind the proxy. |
| `FORWARDED_ALLOW_IPS` | `127.0.0.1` | Proxies trusted for `X-Forwarded-*`. Passed to uvicorn's `--forwarded-allow-ips`. |
| `WEB_WORKERS` | `1` | uvicorn workers. |
| `LOG_LEVEL` | `INFO` | `CRITICAL` … `DEBUG`, validated. |
| `LOG_FORMAT` | `text` | `text` or `json`, for log shippers. |
| `DISPLAY_TIMEZONE` | `UTC` | An IANA zone name used for display and for interpreting date filters. |
| `DEFAULT_PAGE_SIZE` | `50` | Must be one of 25, 50, 100, or 250. |
| `MAX_PAGE_SIZE` | `250` | |
| `EXPORT_MAX_ROWS` | `10000` | Cap on CSV and JSON exports. |
| `SAVED_VIEWS_PATH` | unset | Optional read-only YAML of named view presets (§10.11). |
| `SHOW_THUMBNAILS` | `true` | Thumbnails on the wishlists and trakt tabs. |
| `LONG_STANDING_DAYS` | `180` | Age at which wishlist items and watchlist titles get the long-standing badge, and the target of `long_standing=1`. |
| **Database access** | | |
| `DB_BUSY_TIMEOUT_MS` | `1000` | Reader busy wait. |
| `QUERY_TIMEOUT_MS` | `2000` | Hard cap per read transaction. It must stay below the monitors' write busy timeout (5 s). |
| `SLOW_QUERY_MS` | `500` | Cumulative SQLite execution and fetch time in milliseconds that triggers a warning. Set to `0` to disable. |
| `CACHE_TTL_SECONDS` | `60` | An upper bound on top of snapshot-token invalidation. |
| `CACHE_MAX_ENTRIES` | `256` | |
| `MOUNTINFO_PATH` | `/proc/self/mountinfo` | Lets tests and fixture screenshots supply a synthetic mount table; production leaves it unset. |
| **Wishlists source** | | |
| `WISHLIST_DB_PATH` | unset | **When unset, the tab is hidden.** When set but unreadable, the tab is shown with an error. Single-file mount (§3.5). |
| `WISHLIST_CONFIG_PATH` | unset | Optional monitor config JSON, used for list names only. Single-file mount; restart after editing it. |
| `WISHLIST_NAME_OVERRIDES` | `{}` | A JSON object mapping identifier to display name. |
| `WISHLIST_URL_TEMPLATES` | built-in amazon/throne | A JSON object mapping platform to a URL template with an `{identifier}` placeholder. |
| `WISHLIST_STALE_AFTER_HOURS` | `48` | |
| `WISHLIST_SALE_LOOKBACK_DAYS` | `90` | The reference-price window for the `price_drop` basis. There is no minimum-discount setting; that is the per-request `discount_min` dropdown. |
| **Trakt source** | | |
| `TRAKT_DB_PATH` | unset | **When unset, the tab is hidden.** Single-file mount. The DB must contain `watchlist_items` (§5.2), or the tab reports `incompatible`. |
| `TRAKT_SALE_PRICE_THRESHOLD` | `5.0` | Mirror the monitor's `SALE_PRICE_THRESHOLD`. Used only for the approximated monitor sale flag when the `sale_state` capability is absent. |
| `TRAKT_STALE_AFTER_HOURS` | `48` | Source freshness (max `watchlist_items.last_seen_at`). |
| **Adult source** | | |
| `ADULT_DB_PATH` | unset | **When unset, the tab is hidden.** Must sit in a dedicated, directory-mounted folder (§3.5, blocked by odoo task 676). |
| `ADULT_TAB_LABEL` | `Videos` | |
| `ADULT_TAB_SLUG` | `videos` | |
| `ADULT_SHOW_THUMBNAILS` | `false` | |
| `ADULT_SALE_LOOKBACK_DAYS` | `90` | Reference window for the `price_drop` basis. Needs the `price_history` cap (§5.3.3). |
| `ADULT_PRICE_STALE_AFTER_HOURS` | `168` | A per-video price whose `price_checked_at` is older than this gets the stale badge. |
| **Auth / security** (§8) | | |
| `AUTH_MODE` | `password` | `password` or `none`. `proxy` is reserved for the optional, future header-auth mode (§8.3) and is rejected at startup until that mode is built. |
| `AUTH_USERNAME` | `admin` | |
| `AUTH_PASSWORD_HASH` | unset | An argon2id PHC string. **Required** in `password` mode. Startup fails without it. |
| `AUTH_PASSWORD_STATE_PATH` | unset | Persistent password verifier written by the Account page. The parent directory must be a writable persistent mount; the file is created with mode `0600`. |
| `SESSION_SECRET` | unset | At least 32 random bytes, base64. **Required** in `password` mode. |
| `SESSION_MAX_AGE_HOURS` | `168` | |
| `COOKIE_SECURE` | `true` | Set `false` only for plain-HTTP local development. |
| `LOGIN_RATE_LIMIT` | `5/minute` | Per client IP, plus a global limit of `30/minute`. |
| `AUTH_PROXY_HEADER` | `Remote-User` | *Future* `proxy` mode only. Ignored in v1. |
| `AUTH_PROXY_TRUSTED_IPS` | unset | *Future* `proxy` mode only. Ignored in v1. |
| `ALLOW_UNAUTHENTICATED` | `false` | Must be `true` for `AUTH_MODE=none` to start. |
| `ALLOW_UNAUTHENTICATED_REMOTE` | `false` | Also required for `AUTH_MODE=none` with a non-loopback `HOST`. Use only when a restricted reverse proxy is the sole network path to the app. |
| `HEALTH_DETAIL_PUBLIC` | `false` | When true, detailed `/status` is served without auth. Not recommended. |

Startup validation fails fast, with a clear message, when:
- a required value is missing for the chosen auth mode,
- a JSON map is malformed,
- a page size is out of range,
- **no source DB path is set at all**.

`.env.example` documents every variable, with every secret commented out.

---

## 8. Security

### 8.1 Threat model

- The service is reachable over the internet through a reverse proxy.
- The data is personal: shopping lists, a viewing watchlist, and adult-site activity.
  Disclosing it is the main harm.
- DB contents come from scraped third-party pages and are untrusted input to the renderer.
- The repo is public, so nothing environment-specific belongs in code, docs, or examples.

### 8.2 Authentication options considered

| Option | Pros | Cons |
|---|---|---|
| A. Proxy-only basic auth (reverse-proxy access list) | No app code | The app is open if the proxy rule is misconfigured or the container port is exposed. Basic-auth UX. No logout. |
| B. Proxy forward-auth / SSO (oauth2-proxy, Authelia, Authentik, …) and a trusted identity header | Real MFA and SSO, centralized | Needs an identity provider. The app must check that the header came from the proxy. |
| C. **Built-in single-user login** (argon2id hash, signed session cookie) | Secure by default without extra infrastructure, and works behind any proxy | One more secret to manage. No MFA. |
| D. Network-only (VPN or private overlay network, no public route) | Smallest attack surface | Less convenient. Not available everywhere. |
| E. **Proxy ACL only** (no app login) | Simple access behind an existing trusted IP allow-list | The proxy becomes the only access boundary; direct app access must remain blocked. |

### 8.3 Decision

**Decision D2: C, the built-in login, is the default. E is supported as an explicit opt-in
for deployments that already restrict traffic at the reverse proxy. B remains optional future
work.**

The expected deployment has no SSO or forward-auth provider. Password mode combines the
reverse proxy's TLS termination and IP allow-list with the app login. Proxy-only mode is
available when the operator accepts that the proxy is the sole access boundary:
- The **IP allow-list** stops the login page from being reachable at all from outside the
  allowed networks. That blunts credential stuffing and hides the service.
- The **built-in login** still protects the data if the allow-list is misconfigured or too
  broad (for example, a mobile carrier's address range), or if the container port is
  reached directly.

In proxy-only mode, the app must be reachable only through the restricted proxy network. A
directly published port would bypass the access list.

- `AUTH_MODE=password` is the default. The app refuses to start without
  `AUTH_PASSWORD_HASH` and `SESSION_SECRET`.
  - `uv run python -m storm_monitor_explorer hash-password` (or `make hash-password`) prompts for
    a password and prints the PHC string.
  - Sessions are Starlette signed cookies: `HttpOnly`, `Secure`, `SameSite=Strict`,
    rotated at login, with a server-side max age.
  - The login form has a CSRF token, with a constant-time compare.
  - Login attempts are rate-limited per IP and globally, using an in-memory sliding window.
    Failures return a generic error.
  - Logout is a `POST` that clears the session.
- In password mode, the Account page changes the password after checking the current password
  and CSRF token. The Argon2id verifier is atomically stored in `AUTH_PASSWORD_STATE_PATH` with
  mode `0600`; a session version invalidates earlier sessions. The state directory must be a
  writable persistent mount.
- `AUTH_MODE=none` requires `ALLOW_UNAUTHENTICATED=true`. A non-loopback bind also requires
  `ALLOW_UNAUTHENTICATED_REMOTE=true`; use that only when a restricted proxy is the sole route
  to the app.
- **Reverse proxy (complementary layer):**
  - Terminate TLS and set HSTS there.
  - Restrict the proxy host to an IP allow-list of the networks the operator uses.
  - Forward `X-Forwarded-For` and `X-Forwarded-Proto`, and list the proxy in
    `FORWARDED_ALLOW_IPS` so login rate limiting sees real client IPs.
  - Never publish the container port beyond the proxy's network.
- **`AUTH_MODE=proxy` (optional, future, not built in v1).** If a forward-auth or SSO
  provider is ever added, a trusted-header mode can be built.
  - The identity header would be honoured **only** when the immediate peer IP is in
    `AUTH_PROXY_TRUSTED_IPS`. Requests from any other peer would get 401, even if they
    carry the header.
  - Its config names are reserved now so adding it later doesn't break existing `.env`
    files.

Routes:
- Everything requires auth except `/login`, `/healthz`, `/static/*`, and `/robots.txt`.
- The JSON API uses the same session cookie. API tokens are a later option (D8).

### 8.4 HTTP hardening

Middleware sets these on every response:
- `Content-Security-Policy: default-src 'self'; script-src 'self'; style-src 'self';
  img-src 'self' <https: only if any thumbnails are enabled>; connect-src 'self';
  frame-ancestors 'none'; form-action 'self'; base-uri 'none'; object-src 'none'`.
  There are no inline scripts or styles. HTMX is vendored and configured with
  `allowEval=false`, `includeIndicatorStyles=false`, and history snapshots disabled. Logout
  clears origin-local HTMX history through an external script before returning to sign-in.
- `X-Content-Type-Options: nosniff`, `Referrer-Policy: no-referrer`,
  `X-Frame-Options: DENY`, and `Permissions-Policy` with everything off.
- `X-Robots-Tag: noindex, nofollow, noarchive`. `/robots.txt` disallows everything.
- `Cache-Control: no-store` on every authenticated HTML and JSON response.
- `Cross-Origin-Opener-Policy: same-origin` and `Cross-Origin-Resource-Policy:
  same-origin`.

All state-changing routes (login and logout) are `POST` with CSRF tokens. Every data route
is a `GET` with no side effects.

### 8.5 Rendering untrusted data

- Jinja2 autoescaping is on everywhere. No `|safe` is applied to DB data.
- Before an `href` or `src` is rendered, URLs are parsed and only `http`/`https` schemes are
  allowed. Anything else is rendered as plain text.
- Outbound links use `rel="noopener noreferrer"` and `referrerpolicy="no-referrer"`.
- Thumbnails are hot-linked from third-party hosts, which reveals the viewer's IP address
  to them. They render with `referrerpolicy="no-referrer"` and `loading="lazy"`.
  - Thumbnails are **disabled by default on the adult tab**, which also keeps the screen
    discreet.
  - An image proxy is out of scope for v1. It would need egress and a cache (D7).
- CSV export defends against formula injection: cells that start with `= + - @ \t \r`
  get a leading `'`.

### 8.6 Secrets and data minimisation

- The app never reads monitor `.env` files, Trakt tokens, or adult-sub-monitor's config
  (which may hold credentials or a webhook URL).
- The only monitor config it may read is the wishlist JSON, and only its names and
  identifiers. The env-var override can replace even that.
- **Mount scope (decision D6, §3.5):**
  - The rollback-journal DBs are mounted as **single files**, so the secrets next to them
    (`.env`, OAuth tokens) are never visible to this container.
  - The WAL DB needs a directory mount, so it is only mounted once upstream has moved it
    into a **dedicated subdirectory**, away from persisted browser sessions.
  - The startup check warns when a mounted DB directory holds unrelated files.
  - The app only ever opens the configured DB paths and serves no filesystem content.
- Logs record route, status, duration, and source. They never record query strings that
  include `q`, because search terms can be sensitive. The `q` value is logged as `<len>`.
- Slow-query warnings carry the source key, duration, and SQL template. Bind data and user
  input as parameters, including table names read from the database during schema inspection.
  The normalized SQL template is capped at 2048 UTF-8 bytes, including the truncation ellipsis.
  SQLite trace callbacks expand parameters and must be avoided for logging.

### 8.7 Container hardening

- Non-root UID (`1001`).
- `read_only: true` root filesystem, with a `tmpfs` at `/tmp`.
- `cap_drop: [ALL]` and `security_opt: [no-new-privileges:true]`.
- No outbound network is needed. Operators may attach the container to an internal-only
  network.

---

## 9. Testing strategy

### 9.0 Development approach: test-driven development

Everything in this repo is built test-first. This section is the rule; §9.1–9.5 describe
the tooling, fixtures and test lists it draws on, and each phase in §11 names the tests
that come first.

**The cycle, for every phase and every task: red, green, refactor.**
1. **Red.** Write a failing test that states the behaviour. Run it and see it fail for the
   right reason (an assertion, not an import error or typo).
2. **Green.** Write the minimum code that makes it pass. No speculative features.
3. **Refactor.** Clean up the code and the tests with the suite green. Run
   `make lintfix && make lint && make test` before moving on.

**Order of work inside a phase.**
1. **Fixtures first.** The fixture DBs exist before any data-access code (§9.2). Their
   schemas are the monitors' **real DDL**, copied from the monitors' own `CREATE TABLE`
   and migration statements (with the upstream file and commit recorded in each file's
   header), never a dump of a live database. The rows are synthetic builders only, so no
   real data ever enters the repo.
2. **Pure logic next**: the SQL builders, the classifiers, the parsers and the derivations,
   because they need no I/O and give the fastest feedback.
3. **Routes and templates last**, driven through `TestClient` against the fixture DBs.
4. Anything that can't be unit-tested gets the nearest honest test. For templates, that is
   a rendered-HTML assertion. For CI and Docker, it's a smoke build that probes `/healthz`.

**Commits and pull requests.**
- Every commit or PR contains the tests for the behaviour it adds or changes.
- **Tests are never weakened to make a change pass.** Don't loosen an assertion, delete a
  case, widen a tolerance, add a skip, or mock out the thing under test. If a test is
  wrong, fix it in its own commit, with the reason in the message. The reviewer treats any
  weakened test as a finding.
- The PR description lists the tests that were written first. Within a PR, commits keep
  the test-before-implementation order until the squash merge.
- A bug fix starts with a test that reproduces the bug.

**Coverage is a floor, not a target.** Codecov's 80% project and patch thresholds (§9.1)
remain as the minimum the CI enforces. TDD should land well above them without trying, and
coverage is never padded with assertion-free tests to reach a number.

**Fast loop.** `make test-fast` runs the failing or last-failed tests with no coverage and
stops at the first failure, and `make test-watch` reruns on file change (§10.2). The full
`make test` and `make coverage` are for before pushing.

**Definition of done for a phase.** Every phase's "tests first" list in §11 has been
written, was seen failing before its implementation, and now passes. CI is green, and
`make lintfix && make lint && make test` is clean.

### 9.1 Tooling

- `pytest`, `pytest-cov`, and FastAPI `TestClient` (httpx).
- Coverage **floor of 80% for project and patch**, enforced by Codecov status checks and by
  `--cov-fail-under=80` locally. It is a floor, not a target (§9.0).

### 9.2 Fixture databases (no real data)

These are built **before** the data-access code that reads them (§9.0, Phase 1 step 0).

- `tests/fixtures/schemas/` vendors each upstream schema as SQL, taken from the monitors'
  real `CREATE TABLE` and migration statements, never from a live database dump. Every
  file's header records the upstream file and the commit it was copied from. Each source has at least these
  variants:
  - `*_current.sql`, matching the current code.
  - `*_migrated.sql`, the same columns in **ALTER-TABLE order** (the column order a
    long-lived DB really has).
  - `*_legacy.sql`, missing every optional column and table. This exercises degraded mode.
  - `*_broken.sql`, missing a required column. This exercises incompatible mode.
- `tests/fixtures/builders.py` holds deterministic builders such as
  `build_wishlist_db(path, variant, items=[...])`. They generate synthetic rows, with
  placeholder names like "Item 0001" and `example.test` URLs, covering every value quirk:
  - `-1` price sentinels,
  - items removed and re-added, so `items.first_seen` is later than the earliest `added`
    event,
  - items present at a list's first recorded cycle (the age lower bound),
  - Trakt titles with and without an offer, with `listed_at` NULL, with
    `in_watchlist = 0`, and with or without the optional sale-state columns,
  - a Trakt DB **without** `watchlist_items` (incompatible),
  - URL-form and bare `wishlist_id` values,
  - orphaned lists,
  - absence observations,
  - superseded Trakt quality rows and `original_price = 0.0` alerts,
  - adult DBs in four pricing variants:
    - today's schema, with no pricing columns;
    - `pricing` only;
    - `pricing` plus `price_observations`;
    - a partial pricing column set.
    Each includes per-video rows with list prices, with drops only visible in
    observations, priced below the first-seen price, with stale `price_checked_at`, and
    sharing one `video_id` under two slugs. Subscription rows with NULL prices are
    included alongside.
  - malformed JSON in `tags`,
  - `H:MM:SS` durations,
  - naive versus offset timestamps,
  - stale lists.
- `make fixtures` writes sample DBs to `./dev-data/` (gitignored) for local `make run`.
  `scripts/make_fixtures.py` can generate a large dataset (`--scale 10x`) for performance
  smoke tests.
- **Policy:** no real DB, real config, or real scraped value may be committed. This is
  stated in AGENTS.md and enforced by review and by secret scanning.

### 9.3 Unit tests

- **Query builder:**
  - every filter produces the expected SQL and parameters,
  - sort whitelisting rejects unknown keys,
  - NULLs sort last in both directions,
  - the tiebreaker is always present,
  - `LIKE` escaping works.
- **Schema detection:**
  - the fingerprint is stable across column orders,
  - capability flags are correct,
  - each variant gets the right status.
- **Normalizers:** timestamps, money, durations, JSON lists, wishlist name resolution
  (exact and normalized), and URL scheme filtering.
- **Sale derivation:** each `sale_basis`, insufficient history, and unavailable items
  (including the `available=yes` default while `discount_min` is set).
- **Shared deal filters:**
  - `discount_min` accepts only `0` and multiples of 5 from 5 to 90. Other values, such as
    `7`, `95`, `-5`, or `abc`, are dropped with a notice.
  - `discount_min=0` means strictly greater than 0, and `5` means ≥ 5% at the exact
    boundary.
  - `price_below` is strict: an item priced exactly at the bound is excluded, and unknown
    prices are excluded.
  - `age_min`/`age_max` accept only the listed day values and are inclusive at the
    boundaries.
  - Age is computed at a fixed injected clock, so tests are deterministic.
- **Age derivation:**
  - original first-seen is `min(added event, first_seen)`,
  - the fallback without `events`, with its notice,
  - the "since tracking began" lower-bound flag,
  - the Trakt `listed_at` → `first_seen_at` fallback,
  - the long-standing badge at exactly `LONG_STANDING_DAYS`.
- **Adult discounts** (§5.3.3):
  - **Eligibility.** `pricing_model = 'subscription'` rows never match `discount_min`,
    not even `0`. They show "N/A (subscription)" and sort after NULLs in both
    directions. The "N subscription-site videos are not shown" count is exact.
  - **Basis precedence.** `list_price` beats `price_drop`, which beats `below_first`.
    `price_drop` uses only observations inside `ADULT_SALE_LOOKBACK_DAYS`. When the
    `price_history` capability is missing, `price_drop` is unavailable and the other two
    bases still work.
  - **Degradation table.** For each of the four fixture variants, check:
    - whether the control is disabled or enabled;
    - whether the columns are hidden or shown;
    - that `discount_min` in the URL is ignored, with a notice, when unavailable;
    - `/status` reports `degraded` only for the partial column set.
  - **Fallback classification.** Without `pricing`, a row with a price counts as
    per-video and a row without one counts as subscription. This only drives the
    `pricing` facet and labels, and never enables a discount.
  - **Identity.** Price joins group on `(site_name, video_id)`. A duplicate-slug pair
    shows one price history, plus the "possible duplicate" badge.
- **Default sorts:**
  - wishlists: `age desc`, or `discount desc` with `discount_min`,
  - trakt: `age desc`, or `discount desc` with `discount_min`,
  - adult: `first_seen desc`, or `discount desc` while `discount_min` is set.
  - An explicit `sort` always wins.
- **Settings:** env-over-dotenv precedence, fail-fast validation, and the auth-mode guard
  rails.

### 9.4 Integration tests

- **HTTP:** every route works with every subset of enabled sources (all 7 non-empty subsets
  plus none). Disabled tabs are absent from the nav and return 404. A misconfigured path
  shows the error panel.
- **Round-trip URL state:** parse, render, re-parse, and check the query is the same.
  Invalid params are dropped with a notice.
- **Concurrency**, using a writer subprocess (marked `@pytest.mark.slow` and run in CI):
  - Rollback mode: a reader during the writer's EXCLUSIVE lock gets busy, then the cached
    or stale fallback. The reader transaction cap keeps the writer's commit under 5 s.
  - Rollback hot journal: degraded status.
  - WAL with a live writer and a `chmod 555` directory: reads succeed and see new commits.
  - WAL with a cleanly closed writer and a read-only directory: the immutable fallback is
    used and marked degraded, and the app recovers when the writer returns.
  - **Single-file mounts**, simulated with a hard link to the DB in a separate directory
    (same inode, different siblings, exactly what a file bind mount presents):
    - rollback, normal operation: the reader's lock blocks the writer's commit, and new
      commits are visible;
    - rollback with a hot journal: the documented caveat. The test pins the behaviour so a
      SQLite upgrade that changes it is noticed;
    - WAL: the source must be reported `incompatible` and the immutable fallback must
      **not** run.
  - **Mount check:** parsing of `/proc/self/mountinfo` from recorded fixtures (a
    single-file bind, a directory bind, nested mounts), WAL header detection, and the
    shared-directory warning.
  - Root bypasses permission checks, so these tests skip with an explanation when the user
    is root.
- **Security:**
  - unauthenticated access is blocked on every protected route,
  - login rate limiting,
  - CSRF rejection,
  - `AUTH_MODE=proxy` is rejected at startup in v1, and an identity header has no effect,
  - CSP and the other headers are present,
  - a `javascript:` URL in the DB is not rendered as a link,
  - CSV formula escaping.
- **Read-only guarantee:** run a full route sweep against fixture DBs whose files and
  directory are read-only. Assert that file hashes and mtimes are unchanged and that no
  side files were created. In `mode=ro` the `-shm` may already exist, so the check covers
  the main file and journal.

### 9.5 Lint and types

- `ruff check` and `ruff format --check` with line length 100 and rule sets `E, F, W, I,
  UP, B, SIM, RUF`.
- `mypy --strict`.
- `pylint` with docstring checks disabled, like the siblings.
- `hadolint` for the Dockerfile and `shellcheck` for every `*.sh`.

---

## 10. Repo tooling, CI, and deployment

### 10.1 Planned layout

```
storm-monitor-explorer/
├── AGENTS.md                  # real agent guidance (see below)
├── CLAUDE.md                  # contains only: @AGENTS.md
├── README.md
├── LICENSE                    # MIT, as in sibling repos
├── .env.example
├── .gitignore                 # .env, .venv, caches, coverage, dev-data/
├── .dockerignore
├── Dockerfile
├── docker-compose.yml         # example only
├── Makefile
├── pyproject.toml
├── uv.lock
├── codecov.yml
├── .github/
│   ├── CODEOWNERS
│   ├── dependabot.yml
│   └── workflows/
│       ├── ci.yml                     # lint, test, coverage, docker smoke build; tag + publish on master
│       ├── codeql.yml                 # CodeQL (python, actions)
│       └── dependabot-auto-merge.yml  # same pattern as siblings
├── docs/
│   └── DESIGN.md
├── scripts/
│   └── make_fixtures.py
├── src/storm_monitor_explorer/
│   ├── __init__.py
│   ├── __main__.py            # `serve` (default) and `hash-password` subcommands
│   ├── app.py                 # create_app(settings) factory
│   ├── config.py              # pydantic-settings Settings
│   ├── logging.py
│   ├── security/
│   │   ├── auth.py            # password mode, session handling (proxy mode: future)
│   │   ├── csrf.py
│   │   ├── headers.py         # CSP and security headers middleware
│   │   └── ratelimit.py
│   ├── db/
│   │   ├── connection.py      # ReadOnlyDatabase, timeouts, WAL fallback
│   │   ├── slow_queries.py    # per-statement SQLite timing and warnings
│   │   ├── mounts.py          # mountinfo parsing, single-file vs. directory check (§3.5)
│   │   ├── schema.py          # SchemaSpec, fingerprinting, capabilities
│   │   ├── cache.py           # snapshot token + LRU
│   │   └── query.py           # whitelisting query builder, SortSpec
│   ├── sources/
│   │   ├── base.py            # Source protocol: status(), views, facets
│   │   ├── registry.py        # builds enabled sources from settings
│   │   ├── wishlists.py
│   │   ├── trakt.py
│   │   └── adult.py
│   ├── web/
│   │   ├── routes_common.py   # /, /login, /logout, /healthz, /status
│   │   ├── routes_wishlists.py
│   │   ├── routes_trakt.py
│   │   ├── routes_adult.py
│   │   ├── api.py             # /api/v1/...
│   │   ├── export.py          # CSV / JSON export
│   │   ├── params.py          # FilterState models, URL encode/decode
│   │   └── svg.py             # sparkline / step-chart rendering
│   ├── templates/             # base.html, partials/_table.html, per-tab pages
│   └── static/                # css/app.css, js/htmx.min.js (vendored, pinned), js/app.js
└── tests/
    ├── conftest.py
    ├── fixtures/{schemas/,builders.py}
    ├── unit/
    └── integration/
```

### 10.2 Makefile

The Makefile follows trakt's uv-based targets, adds the venv, install, coverage, and run
targets from adult, and falls back to tools on `PATH` when no venv exists, like wishlist.

| Target | Action |
|---|---|
| `venv` | `uv sync`, which creates or updates `.venv` with the dev group. |
| `install` | Alias of `venv`, plus `uv sync --locked` verification. |
| `lint` | `ruff check`, `ruff format --check`, `mypy`, `pylint`, `shellcheck` (if any `*.sh`), and `hadolint Dockerfile`. |
| `lintfix` | `ruff check --fix` and `ruff format`. |
| `test` | `pytest` (fast suite, slow tests excluded). |
| `test-fast` | The red-green loop: `pytest -x -q --ff --no-cov -m "not slow"`, with an optional `K=<expr>` or `TESTS=<path>` to narrow it. |
| `test-watch` | Reruns `test-fast` on every file change, using `ptw` from `pytest-watcher`. |
| `coverage` | `pytest` with all tests, `--cov=storm_monitor_explorer --cov-report=term-missing --cov-report=xml:coverage.xml --cov-fail-under=80`. |
| `run` | `uv run python -m storm_monitor_explorer serve --reload`, using `./.env` and `./dev-data` fixtures. |
| `fixtures` | Generate `./dev-data/*.db`. |
| `hash-password` | Interactive argon2id hash helper. |
| `docker-build` | Local image build. |
| `audit` | Optional: `uv run pip-audit` against the lockfile. |
| `clean` | Remove `.venv`, caches, coverage files, and `dev-data`. |

The required verification after every change is the same as the siblings':
`make lintfix && make lint && make test`.

### 10.3 pyproject.toml highlights

- `requires-python = ">=3.12"`.
- `[tool.uv] package = false` is not used here, because the src-layout package is
  installed into the venv.
- Runtime dependencies: `fastapi`, `uvicorn[standard]`, `jinja2`, `pydantic`,
  `pydantic-settings`, `argon2-cffi`, `itsdangerous` (sessions), `python-multipart` (the
  login form), and `pyyaml` (saved views).
- Dev group: `ruff`, `mypy`, `pylint`, `pytest`, `pytest-cov`, `pytest-watcher`, `httpx`, and
  `types-PyYAML`.

### 10.4 CI workflows

**`ci.yml`** runs on push to `master` and on every PR, with a concurrency group per ref.
1. `lint-and-test` job:
   - `astral-sh/setup-uv` (Python 3.12) and `make venv`,
   - install hadolint and shellcheck,
   - `make lint`, then `make coverage`,
   - `codecov/codecov-action` uploading `coverage.xml` with `CODECOV_TOKEN`.
   - A second matrix leg runs on the Docker base image's Python minor version.
2. `docker-smoke` job (PRs only): `docker/build-push-action` with `push: false`, then run
   the image with fixture DBs and probe `/healthz`.
3. `tag-and-publish` job (push to `master` only, `needs: lint-and-test`):
   - Compute the next **patch** tag (`vX.Y.Z`), retrying on tag collision, as
     wishlist-monitor's workflow does, and push the tag.
   - Then build and push a multi-arch image (`linux/amd64,linux/arm64`) to
     `ghcr.io/<owner>/storm-monitor-explorer`, tagged `latest` and `X.Y.Z` (no `v`).
   - Build args: `REPO_RELEASE_VERSION`, `VCS_REF`, and `BUILD_DATE`, with matching OCI
     labels.
   - **CI creates all version tags. Tags are never created or pushed by hand.** A manual tag
     collides with CI's `prepare-tag` step.

**`codeql.yml`** runs CodeQL "advanced setup":
- Languages `python` and `actions`, default query suite.
- Triggers: push to `master`, PRs, and a weekly schedule.

The workflow is checked in rather than relying on default setup, so the configuration is
reviewable. None of the sibling repos currently has CodeQL configured.

**`dependabot-auto-merge.yml`** is identical to the siblings': `gh pr merge --auto
--squash`, using the `DEPENDABOT_MERGE_TOKEN` PAT so the merge triggers the release
workflow.

**Branch protection / ruleset on `master`:**
- Required checks: `lint-and-test`, `codecov/project`, `codecov/patch`,
  `CodeQL / Analyze (python)`, and `CodeQL / Analyze (actions)`.
- PRs required, squash merge only, conversation resolution required.
- An immutable-tags ruleset, matching wishlist-monitor.

### 10.5 `.github/dependabot.yml`

```yaml
version: 2
updates:
  - package-ecosystem: uv          # updates pyproject.toml + uv.lock
    directory: /
    schedule:
      interval: weekly
    groups:
      python-dependencies:
        patterns: ["*"]
    reviewers:
      - <owner>
  - package-ecosystem: docker
    directory: /
    schedule:
      interval: weekly
    reviewers:
      - <owner>
  - package-ecosystem: github-actions
    directory: /
    schedule:
      interval: weekly
    reviewers:
      - <owner>
```

Notes:
- This uses Dependabot's `uv` ecosystem because the lockfile is `uv.lock` (decision D10).
  On 2026-11-26 `uv` was checked against GitHub's Dependabot documentation for
  github.com. Its supported-ecosystems table lists package manager *uv* with YAML value
  `uv`, marked supported for version updates, security updates, and private repositories.
  Vendoring does not apply. The `pip` ecosystem is not used.
- There are no invalid keys such as `auto-merge`. Auto-merge is done by the workflow above.
- The vendored `htmx.min.js` is not covered by Dependabot. Its version is pinned in
  `static/js/VERSION` with its SHA-256, and it is bumped manually. That task is listed in
  AGENTS.md.

### 10.6 One-time GitHub settings (bootstrap checklist)

These are applied with `gh` after the repo is created, using placeholder owner and repo
names.

```bash
gh api -X PUT repos/<owner>/storm-monitor-explorer/vulnerability-alerts          # Dependabot alerts
gh api -X PUT repos/<owner>/storm-monitor-explorer/automated-security-fixes      # Dependabot security updates
gh api -X PATCH repos/<owner>/storm-monitor-explorer \
  -f 'security_and_analysis[secret_scanning][status]=enabled' \
  -f 'security_and_analysis[secret_scanning_push_protection][status]=enabled'
gh api repos/<owner>/storm-monitor-explorer/vulnerability-alerts -i | head -1  # expect 204
```

Other steps:
- Add the `CODECOV_TOKEN` and `DEPENDABOT_MERGE_TOKEN` secrets.
- Create the `master` ruleset (§10.4).
- Confirm the repo is covered by the owner's Dependabot-alert notifier config.

### 10.7 AGENTS.md contents (planned)

AGENTS.md is the single source of agent guidance. CLAUDE.md contains only `@AGENTS.md`.
Planned sections:
1. Project overview and the read-only invariant: "never write to, migrate, checkpoint, or
   change journal mode of a monitor DB".
2. Required verification: `make lintfix && make lint && make test`.
3. **Test-driven development is mandatory (§9.0).** For every change, red, green,
   refactor: write a failing test first, see it fail for the right reason, write the
   minimum code to pass, then refactor with the tests green.
   - Fixtures from the monitors' real DDL (never real data) come before the code that
     reads them.
   - Each commit or PR includes its tests, and a bug fix starts with a test that
     reproduces the bug.
   - **Never weaken a test to make a change pass**: don't loosen an assertion, delete a
     case, add a skip, or mock out the thing under test.
   - Coverage thresholds are a floor, not a target. Use `make test-fast` or
     `make test-watch` for the inner loop.
4. Code style: Python 3.12+, mypy strict, line length 100, spaces, and all configuration via
   `from .config import settings` with no `os.getenv`.
5. Architecture pointers: the module responsibilities in §10.1.
6. How to support upstream schema changes: update `SchemaSpec`, vendor the new DDL into
   `tests/fixtures/schemas/` with its upstream commit, and add a fixture variant.
7. The no-real-data policy for fixtures, tests, docs, and examples. Use placeholders only.
8. Security rules: no `|safe` on DB data, URL scheme allow-list, new routes are
   authenticated by default, and CSP must stay strict.
9. Git workflow: feature branch, PR, squash merge, watch CI including the Codecov and CodeQL
   checks. Never push tags manually. After merge, deploy the new image (§10.8).
10. Release: CI tags `vX.Y.Z` and publishes `latest` and `X.Y.Z` to GHCR.

### 10.8 Docker image and Compose example

`Dockerfile`, following the trakt pattern:

```dockerfile
FROM python:3.x-slim                       # pinned minor; Dependabot bumps
COPY --from=ghcr.io/astral-sh/uv:<pinned> /uv /usr/local/bin/
WORKDIR /app
COPY pyproject.toml uv.lock ./
RUN uv sync --locked --no-install-project --no-dev
COPY src/ src/
RUN uv sync --locked --no-dev
RUN useradd --system --uid 1001 appuser
USER 1001
ARG REPO_RELEASE_VERSION=""
ENV PYTHONUNBUFFERED=1 \
    PYTHONDONTWRITEBYTECODE=1 \
    PATH="/app/.venv/bin:$PATH" \
    ENV_FILE=/app/.env \
    APP_VERSION=${REPO_RELEASE_VERSION}
EXPOSE 8080
HEALTHCHECK --interval=60s --timeout=5s --start-period=10s --retries=3 \
  CMD ["python", "-c", "import urllib.request,sys; urllib.request.urlopen('http://127.0.0.1:8080/healthz', timeout=4); sys.exit(0)"]
CMD ["python", "-m", "storm_monitor_explorer", "serve"]
```

`docker-compose.yml` (example; every path is a placeholder):

```yaml
services:
  storm-monitor-explorer:
    image: ghcr.io/<owner>/storm-monitor-explorer:latest
    container_name: storm-monitor-explorer
    restart: unless-stopped
    read_only: true
    tmpfs:
      - /tmp
    cap_drop: [ALL]
    security_opt:
      - no-new-privileges:true
    environment:
      PYTHONUNBUFFERED: "1"
      AUTH_PASSWORD_STATE_PATH: /data/auth/password-state.json
      # Real env vars here override values in the mounted .env file.
    volumes:
      # Only app-managed password state is writable; monitor DB mounts stay read-only.
      - /path/to/storm-monitor-explorer/auth:/data/auth:rw
      # Config: bind-mount the .env file read-only (do NOT use env_file:).
      - /path/to/storm-monitor-explorer/.env:/app/.env:ro
      # Rollback-journal DBs: mount the single DB FILE read-only (§3.5). This keeps the
      # monitor's own .env / tokens out of this container.
      - /path/to/wishlist-monitor/wishlist_state.sqlite3:/data/wishlists.sqlite3:ro
      - /path/to/trakt-monitor/data/prices.db:/data/trakt.db:ro
      # WAL DB: mount its DEDICATED DIRECTORY read-only so -wal/-shm are visible (§3.5).
      # A single-file mount of a WAL DB is refused at startup.
      - /path/to/adult-monitor/data/db:/data/adult:ro
      # Optional: wishlist config for list display names only (restart after editing it).
      - /path/to/wishlist-monitor/config.json:/data/wishlist-config.json:ro
    ports:
      # Bind to the proxy's network or loopback only; never expose publicly.
      - "127.0.0.1:8080:8080"
```

The matching `.env` sets these, plus the auth secrets:
- `WISHLIST_DB_PATH=/data/wishlists.sqlite3`
- `WISHLIST_CONFIG_PATH=/data/wishlist-config.json`
- `TRAKT_DB_PATH=/data/trakt.db`
- `ADULT_DB_PATH=/data/adult/<db file>`

Omit any `*_DB_PATH` to hide that tab.

The host file or directory must exist before the container starts. Otherwise Docker
creates an empty *directory* at the host path. After restoring or replacing a
single-file-mounted DB on the host, restart storm-monitor-explorer (§3.5).

**File permissions:** the container UID needs read access to each DB file, and for the WAL
source also to its directory and its `-wal`/`-shm` files. It needs no write access anywhere
on those mounts.

**Deployment after merge:** once CI publishes, update the running deployment to the new
image, following the operator's normal process for `:latest` images. Then verify `/status`
shows every configured source as `ok`.

### 10.9 Health and status endpoints

- `GET /healthz` is unauthenticated liveness. It returns `200 {"status":"ok"}` when the
  process is serving. It does not touch the DBs and reveals nothing else.
- `GET /status` is readiness and detail (HTML, with JSON via `Accept` or `/api/v1/status`);
  authentication applies only in password mode.
  - Overall fields: app version, uptime, and auth mode.
  - Per configured source:
    - `enabled`, plus the configured path's basename only,
    - `status` (`ok`, `ok_unrecognized`, `degraded`, `incompatible`, `unavailable`, or
      `busy`) with a reason,
    - journal mode,
    - schema fingerprint and recognized label,
    - capabilities and missing optional features,
    - the latest data timestamp and freshness verdict,
    - stale sub-collections (lists or sites), with counts,
    - the last query time and its EWMA,
    - the snapshot token age.
  - HTML formats missing-feature lists and stale collection counts for display; JSON keeps
    the structured `missing_features` and `stale_collections` fields unchanged. Wishlist stale
    collections use the resolved list name where available.
  - HTTP status: `503` while any configured source is busy, or if every configured source is
    `incompatible` or `unavailable`; otherwise `200`.
  - An operator can point uptime monitoring at it using a session or the proxy identity.

### 10.10 JSON API and export

- Each HTML view has a JSON twin under `/api/v1/<tab>/<view>` with identical query params.
  The response is `{ "items": [...], "total": N, "page": p, "per_page": n, "sort": {...},
  "facets": {...}, "source_status": {...} }`.
- API and export responses report whether a fallback result is stale (`stale` in JSON and
  `X-Result-Stale` in CSV). When a source is busy
  and no cached result is available, API and export routes return a retryable `503` JSON error;
  HTML routes show the busy panel and retry affordance.
- `/<tab>/<view>.csv` and `.json` export the **current filtered and sorted view** (all
  pages, capped at `EXPORT_MAX_ROWS`).

### 10.11 Saved and shareable views

- **Shareable:** the canonical URL holds every non-default param, with default values
  omitted to keep URLs short. A "Copy link" button copies `location.href`, and the URL
  stays in sync with HTMX navigation.
- **Saved presets (read-only):** `SAVED_VIEWS_PATH` points to a YAML list of `{tab, name,
  query}` entries, shown as quick links above each tab's filters. There is no server-side
  write path, which keeps the app stateless.
- Browser bookmarks cover personal views. Client-side saved views in `localStorage` are a
  possible later enhancement (D11).

---

## 11. Phased implementation plan

Every phase follows the test-driven rule in §9.0: red, green, refactor. Each phase lists its
**tests first** below. They are written, and seen failing, before the implementation they
cover. Each phase ends green on `make lintfix && make lint && make test`, with coverage
above the 80% floor, and is one reviewable PR or a few. Each phase heading names its blocking tasks from §0.
Phases 0–3 and 6 have none, so the whole wishlists tab can ship before any upstream
change.

**Phase 0 — Bootstrap.** No blockers.
- Deliverables:
  - repo skeleton per §10.1,
  - `pyproject.toml` and `uv.lock`,
  - Makefile,
  - lint configs,
  - `Settings` with validation,
  - `create_app` with `/healthz`,
  - security-headers middleware,
  - auth (password mode, password changes, and optional no-auth mode) with tests,
  - Dockerfile, Compose example, `.env.example`,
  - CI, CodeQL, Dependabot, codecov.yml,
  - AGENTS.md, CLAUDE.md, README.
- **Tests first (§9.0):**
  - Settings: env over `.env` precedence, a missing `.env` is fine, fail-fast on missing
    required values, and the auth-mode guard rails (`none` requires explicit opt-ins for
    non-loopback binds; `proxy` is rejected).
  - Auth flow: wrong and right password, password changes and session invalidation, optional
    no-auth mode, session cookie flags, CSRF rejection, login rate limiting, logout, and
    protected-route behavior.
  - Security headers (CSP and the rest) on every response, and `/healthz` open but
    detail-free.
  - CI smoke: the built image answers `/healthz`.
- Acceptance:
  - CI publishes an image that serves the password-protected default shell.
  - The bootstrap checklist in §10.6 is done.

**Phase 1 — Data-access core.** No blockers.
- Deliverables:
  - `ReadOnlyDatabase` (§3.1–3.2) with the WAL fallback,
  - the mount check (§3.5), including single-file versus directory detection and the
    shared-directory warning,
  - snapshot token and cache,
  - `SchemaSpec` and fingerprinting,
  - query builder with SortSpec,
  - fixture schemas and builders for all three sources,
  - concurrency and read-only-guarantee integration tests,
  - `/status`.
- **Tests first (§9.0):**
  - **Step 0, before any data-access code:** the vendored real-DDL fixture schemas for
    all three sources (current, migrated, legacy and broken variants) and their
    synthetic-row builders (§9.2).
  - Query builder: every filter's SQL and parameters, sort whitelisting, NULLs last in
    both directions, the primary-key tiebreaker, and `LIKE` escaping.
  - Schema classifier: order-independent fingerprint, capability groups that are all or
    nothing, and the status for each fixture variant.
  - Mount-shape detection: recorded `/proc/self/mountinfo` fixtures and the WAL header
    check.
  - `ReadOnlyDatabase`: the read-only guarantee (no file or directory changes), the query
    timeout cap, the rollback busy and hot-journal cases, and the WAL live-writer, clean
    close and single-file cases.
  - Snapshot token and cache invalidation, then `/status` for each variant.
- Acceptance: every §9.4 concurrency case passes, and `/status` reports the correct status
  for each fixture variant.

**Phase 2 — Wishlists: Items view (CLI parity and beyond).** No blockers.
- Deliverables:
  - name resolution (config, overrides, fallback),
  - the Items view with the text, platform, list, `price_below`, availability, and format
    filters,
  - age on list (§5.1.3) with the `age_min`/`age_max` dropdowns, the long-standing badge,
    and the `age desc` default sort,
  - sorting and pagination,
  - URL state and HTMX partials,
  - freshness badges, with stale rows always shown.
- **Tests first (§9.0):**
  - Wishlist name resolution: overrides, config, fallback label, and the exact and
    normalized-key matching.
  - Filter-state parsing: the URL round trip, invalid values dropped with a notice, and
    the `price_below` and `age_min`/`age_max` values accepted.
  - The age calculation, against an injected clock: earliest `added` event versus
    `first_seen`, the "since tracking began" lower bound, the fallback without
    `events`, and the long-standing badge at exactly `LONG_STANDING_DAYS`.
  - Text search (CLI parity), sort keys with the `age desc` default, pagination bounds,
    and stale-row badges.
- Acceptance:
  - every query the CLI supports can be expressed, and the results show the wishlist name,
    wishlist URL, item URL, and name;
  - "on a list for more than a year, oldest first" works against fixtures that include
    re-added items.

**Phase 3 — Wishlists: sale logic, Changes, Lists, Item detail.** No blockers.
- Deliverables:
  - reference-price derivation and caching,
  - the `discount_min` dropdown and `sale_basis` filters,
  - the Changes feed,
  - the Lists view (including orphaned and never-stored lists),
  - item detail with the SVG history chart.
- **Tests first (§9.0):**
  - Sale-basis rules: `list_price`, `price_drop` and `last_change`, with insufficient
    history, unavailable items, and the `available=yes` default while `discount_min` is
    set.
  - `discount_min` validation (only `0` and multiples of 5 from 5 to 90) and its exact
    boundaries, plus strict `price_below`.
  - Reference-price derivation and cache invalidation on a changed snapshot.
  - Changes-feed filters, Lists-view statuses (fresh, stale, never stored, orphaned),
    and deterministic SVG chart output.
- Acceptance:
  - the example queries in §1 ("on sale in list X", "on sale for Throne user Y", "≥ 20%
    off and below $25") work against fixtures;
  - the performance targets in §6 are met on `--scale 10x` fixtures.

**Phase 4 — Trakt tab.** **Blocked by odoo task 671** (§0): it starts only after
trakt-watchlist-monitor ships `watchlist_items`.
- Deliverables:
  - the vendored DDL for `watchlist_items`, copied from the merged upstream change,
  - the row-set join, the current-offer and superseded derivation, and watchlist status,
  - discount, the monitor sale flag (verbatim with `sale_state`, approximated without),
    `price_below`, and age on watchlist,
  - the Watchlist and Alerts views,
  - the `incompatible` panel when the table is missing.
- **Tests first (§9.0):**
  - A DB without `watchlist_items` is `incompatible` and shows the prerequisite message.
  - The row-set join: titles with and without an offer, superseded quality rows, and
    watchlist status from `in_watchlist` and `in_collection`.
  - Sale flag and discount: verbatim with the `sale_state` columns, approximated
    without, and `original_price = 0.0` alerts.
  - Age on watchlist: `listed_at` with the `first_seen_at` fallback. The Alerts view's
    own discount filter and sorts.
- Acceptance: the tab works with and without the optional sale-state columns, and refuses
  cleanly without `watchlist_items`.

**Phase 5a — Adult tab (core).** It can be built against fixtures at any time. **Deploying
it is blocked by odoo task 676** (§0), the dedicated DB directory.
- Deliverables:
  - the `pricing` facet (per-video purchase / subscription),
  - JSON facets for tags and performers, with typeahead,
  - duration and price parsing,
  - the delivery capability,
  - thumbnails off by default,
  - the configurable label and slug,
  - `price_below` and the age filters,
  - the discount controls rendered **disabled / "unavailable"** while the `pricing` cap is
    absent.
- **Tests first (§9.0):**
  - Mount rule: a single-file mount of the WAL DB is refused.
  - The `pricing` facet and its fallback classification (a price means per-video;
    that fallback never enables discounts).
  - Tag and performer JSON facets, with malformed JSON treated as an empty list.
  - Duration (`MM:SS` and `H:MM:SS`) and price parsing.
  - Today's schema: the discount control is disabled, and a `discount_min` URL param is
    ignored with a notice.
  - Thumbnails off by default, the configurable label and slug, and the default sort
    `first_seen desc`.
- Acceptance:
  - every non-discount filter in §5.3.2 is covered;
  - malformed JSON is handled;
  - a single-file mount of the WAL DB is refused;
  - against today's schema, the discount UI shows as unavailable and a `discount_min` URL
    param is ignored with a notice.

**Phase 5b — Adult tab discounts.** **Blocked by odoo task 678**, which is itself blocked by odoo task 590
(§0).
- Deliverables:
  - detection of the `pricing` and `price_history` capabilities, including the partial
    column-set case,
  - the `discount_min` and `sale_basis` filters,
  - the Reference and Discount % columns, with "N/A (subscription)" handling,
  - the three sale bases and their precedence (§5.3.3),
  - the price-staleness badge,
  - the price step chart in row expansion,
  - grouping by `(site_name, video_id)`.
- **Tests first (§9.0):**
  - Capability detection for the four pricing fixture variants, including the partial
    column set (treated as absent and reported `degraded`).
  - Sale-basis precedence: `list_price`, then `price_drop`, then `below_first`, with
    only observations inside `ADULT_SALE_LOOKBACK_DAYS`.
  - Subscription rows: never matched by `discount_min`, "N/A (subscription)", sorted
    last in both directions, with an exact excluded-row count in the notice.
  - Stale `price_checked_at` badge, and a duplicate-slug pair sharing one price history.
- Acceptance:
  - every row of the §5.3.3 degradation table behaves as specified against fixtures;
  - subscription rows never match `discount_min`;
  - the DDL is re-vendored from the merged upstream change.

**Phase 6 — Export, API, presets, polish.** No blockers.
- Deliverables:
  - the JSON API,
  - CSV and JSON export with formula escaping,
  - saved-view presets,
  - an accessibility pass: keyboard-sortable headers, `aria-sort`, focus states, and
    visible focus states, and a dark-only interface whose normal text meets the WCAG AA
    contrast ratio of 4.5:1,
  - empty and error states,
  - README screenshots taken against fixture data only.
- **Tests first (§9.0):**
  - CSV formula escaping, the export row cap, and the JSON API returning the same rows
    and totals as the HTML view for identical params.
  - Saved-view presets: YAML parsing and invalid entries.
  - Rendered-HTML checks for `aria-sort` and keyboard-reachable sort headers.
  - The full-route read-only sweep over read-only fixture files (§9.4).

**Phase U — Upstream changes.** These are separate PRs in the sibling repos. Blocking
items are listed in §0.
- **odoo task 671 (blocks Phase 4).** trakt-watchlist-monitor adds the `watchlist_items` table
  (§5.2.4), optionally persisting each cycle's `on_sale` decision and reference price.
- **odoo task 676 (blocks deploying Phase 5a).** adult-sub-monitor moves its DB into a dedicated
  subdirectory, apart from session state. It includes a guard against silently starting a
  fresh DB at the new path.
- **odoo task 678 (blocks Phase 5b), after odoo task 590.** adult-sub-monitor adds per-video price tracking
  (§5.3.1). Subscription rows stay out of all price logic.
- odoo task 677: completed; schema v3 removes duplicate legacy adult `site_name` rows.
- Recommended, not yet tracked:
  - all monitors set `PRAGMA user_version` on migration (D9);
  - wishlist-monitor captures list or strike-through prices for Amazon (and Throne, if it
    exposes one) into `compare_at_price_cents`;
  - wishlist-monitor indexes `events (platform, wishlist_id, item_id, id)` if the Changes
    view ever needs per-item filtering at scale.

---

## 12. Decisions

Every open question is closed. **Owner** means the owner decided it explicitly.
**Default** means the earlier default was kept because the owner raised no objection; it
can be revisited in review.

| # | Topic | Decision | Basis | Where |
|---|---|---|---|---|
| D1 | Repo name | `storm-monitor-explorer`, with Python package `storm_monitor_explorer`, GHCR image `ghcr.io/<owner>/storm-monitor-explorer`, and Compose service `storm-monitor-explorer`. Config env vars have no app prefix; they are grouped by source (`WISHLIST_*`, `TRAKT_*`, `ADULT_*`). | Owner | throughout |
| D2 | Auth | The built-in single-user login (`password`) is the default. `none` is available by explicit opt-in for deployments whose restricted proxy is the sole access boundary. A trusted-header `proxy` mode is optional future work, and its config names are reserved. | Owner | §8.3 |
| D3 | Trakt titles | trakt-watchlist-monitor adds `watchlist_items` first (odoo task 671). It is a hard prerequisite for the Trakt tab. **There is no IDs-only interim tab.** Persisting the per-cycle sale decision is optional in the same change, and is used when present. | Owner (prerequisite), design (no interim tab) | §0, §5.2, §5.2.4 |
| D4 | Sale and deal filters | There is no fixed sale threshold. A `discount_min` dropdown in 5% steps, a `price_below` filter, and age filters (`age_min`/`age_max`, a sortable age column, and a long-standing badge on wishlists and trakt) apply on every tab where the data supports them. The reference window is 90 days. | Owner | §5 (shared), §5.1.2–5.1.4, §5.2.3, §5.3.2–5.3.3 |
| D5 | Stale data | Always shown, with a badge, and never hidden by default. This includes stale adult per-video prices. | Owner | §5 (shared), §5.3.3 |
| D6 | Mount scope | The rollback-journal DBs (wishlists, trakt) use single-file mounts. The WAL DB (adult) uses a dedicated directory mount once upstream has moved it (odoo task 676). | Owner question, answered by testing | §0, §3.5, §8.6, §10.8 |
| D7 | Thumbnails | Hot-linked with `no-referrer` on wishlists and trakt, and off by default on the adult tab. No image proxy in v1. | Default | §8.5 |
| D8 | API auth | Session cookie in password mode; `none` mode has no app auth. Token auth is a later option. | Default | §8.3 |
| D9 | Schema versions | Recommend `PRAGMA user_version` upstream (odoo task 678 adopts it for adult-sub-monitor). Detection stays column-based. | Default | §4 |
| D10 | Dependabot | The `uv` ecosystem, confirmed and verified against GitHub's documentation. | Owner, verified | §10.5 |
| D11 | Client-side saved views | Not in v1. URLs and the read-only YAML presets file only. | Default | §10.11 |
| D12 | Adult tab label and slug | `Videos` / `videos`, configurable. | Default | §5.3 |
| D13 | Switching the rollback-journal monitors to WAL | No change. If one ever switches, its mount must change to a dedicated directory (§3.5), which the startup check enforces. | Default | §3.2, §3.5 |
| D14 | Adult discounts | The adult tab gets the shared `discount_min` dropdown and a `sale_basis` (`list_price` / `price_drop` / `below_first`) for **per-video purchase rows only**. Subscription rows are excluded while a discount filter is active, and the UI says so. They show "N/A (subscription)" in the Discount column. Everything degrades to "unavailable" until upstream odoo task 678 adds the price-tracking columns and table. | Owner | §0, §5.3.1–5.3.3 |
| D15 | Development approach | Test-driven development (red, green, refactor) for every phase and task. Fixtures built from the monitors' real DDL (no real data) come first, each PR carries its tests, tests are never weakened to pass, Codecov's 80% is a floor, and `make test-fast` / `make test-watch` give the inner loop. The rule is in AGENTS.md. | Owner | §9.0, §10.2, §10.7, §11 |
