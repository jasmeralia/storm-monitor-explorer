UV ?= uv
PYTHON ?= python
TESTS ?= tests
K ?=

.PHONY: venv install lint lintfix test test-fast test-watch coverage run fixtures hash-password docker-build audit clean

venv:
	$(UV) sync --group dev

install:
	$(UV) sync --locked --group dev

lint:
	$(UV) run ruff check src tests scripts
	$(UV) run ruff format --check src tests scripts
	$(UV) run mypy --strict src
	$(UV) run pylint src
	@if find . -name '*.sh' -not -path './.venv/*' -print -quit | grep -q .; then shellcheck $$(find . -name '*.sh' -not -path './.venv/*'); fi
	hadolint Dockerfile

lintfix:
	$(UV) run ruff check --fix src tests scripts
	$(UV) run ruff format src tests scripts

test:
	$(UV) run python -m pytest tests -m 'not slow'

test-fast:
	$(UV) run python -m pytest -x -q --ff --no-cov -m 'not slow' $(if $(K),-k '$(K)',) $(TESTS)

test-watch:
	$(UV) run ptw --runner 'python -m pytest -x -q --ff --no-cov -m "not slow" $(TESTS)'

coverage:
	$(UV) run python -m pytest tests -o addopts= --cov=storm_monitor_explorer --cov-report=term-missing --cov-report=xml:coverage.xml --cov-fail-under=80

run:
	$(UV) run python -m storm_monitor_explorer serve --reload

fixtures:
	$(UV) run python scripts/make_fixtures.py

hash-password:
	$(UV) run python -m storm_monitor_explorer hash-password

docker-build:
	docker build -t storm-monitor-explorer:local .

audit:
	$(UV) run pip-audit --locked

clean:
	command rm -rf .venv .pytest_cache .mypy_cache .ruff_cache .coverage coverage.xml dev-data
