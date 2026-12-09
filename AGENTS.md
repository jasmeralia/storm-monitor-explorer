# storm-monitor-explorer

## Invariants

- This app is read-only. Never write to, migrate, checkpoint, or change journal mode on a
  monitor database.
- Tests and fixtures use synthetic data only. Build fixture schemas from the source projects'
  DDL and migrations; never copy real rows, configs, tokens, paths, or host details.
- All monitor database mounts are read-only. Rollback-journal sources are single-file mounts;
  the adult WAL source requires its own dedicated directory mount.
- Keep slow-query logging in `ReadOnlyDatabase._connect`. Log the source key, elapsed time, and
  SQL template. Bind user and database values, including table names used in schema inspection.
  Avoid SQLite trace callbacks, which expose bound values.
- Do not add personal details, real hostnames, account names, list names, or third-party repo
  links to this public project. The sole exception is the owner's GitHub username in
  `.github/CODEOWNERS`.

## Development

- Python 3.12+, src layout, uv lockfile. Use `make venv` to create/update `.venv`.
- Test-driven development is mandatory: red, green, refactor. Write the failing test first,
  run it and confirm it fails for the expected assertion, implement the minimum, then refactor
  with tests green. Never weaken a test to pass.
- Vendored DDL fixtures and synthetic row builders come before data-access code.
- Run `make test-fast` for the inner loop. Before handing off, run `make lintfix`, `make lint`,
  `make test`, and `make coverage`.
- Ruff line length is 100. Mypy is strict. Configuration is loaded through
  `storm_monitor_explorer.config.Settings`; application code must not call `os.getenv`.

## Architecture

- `db/` owns read-only SQLite access, mount checks, schema detection, caching and SQL
  whitelisting. `sources/` adapts each monitor schema. `web/` owns routes, query parsing,
  exports and SVGs. `security/` owns authentication, CSRF, rate limiting and headers.
- On upstream schema changes, update `SchemaSpec`, copy the real DDL and migration order into
  `tests/fixtures/schemas/`, add a fixture variant and tests. Fixture comments carry no
  source paths (see `docs/FIXTURES.md`); record the upstream commit in the commit message that
  adds or updates the fixture.
- Jinja autoescaping stays enabled. Never use `|safe` on database values. Allow only HTTP and
  HTTPS schemes in outbound links. New routes require auth by default. Keep the CSP strict.
- HTMX is vendored under `static/`; update its pinned version and digest deliberately.
- Preserve the read-only YAML behavior of saved presets; there is no server-side write route.

## Git and release

The workspace owner controls Git operations. CI creates release tags and publishes images.
Never create or push a tag manually. Review all required checks, including Codecov and CodeQL,
before merge.
