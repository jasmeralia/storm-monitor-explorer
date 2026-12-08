"""Read-only YAML saved-view preset loading and shared parameter validation."""

from __future__ import annotations

import logging
from collections.abc import Mapping, Sequence
from decimal import Decimal, InvalidOperation
from functools import lru_cache
from pathlib import Path
from urllib.parse import urlencode

import yaml

from storm_monitor_explorer.web.params import (
    TRAKT_SORT_DEFAULTS,
    TraktFilterState,
    encode_adult_state,
    encode_state,
    parse_adult_state,
    parse_discount_min,
    parse_wishlist_state,
)

LOGGER = logging.getLogger(__name__)


@lru_cache(maxsize=128)
def _read_yaml(path: str, mtime_ns: int, size: int) -> object:
    """Read and parse one saved-view file identity."""
    del mtime_ns, size
    return yaml.safe_load(Path(path).read_text(encoding="utf-8"))


def _valid_params(tab: str, params: dict[str, object]) -> dict[str, str | list[str]] | None:
    """Validate supported preset parameters with the URL parsers used by the views."""
    # pylint: disable=too-many-return-statements
    values: dict[str, list[str]] = {}
    for key, value in params.items():
        if not isinstance(key, str) or not isinstance(value, str | int | float | bool | list):
            return None
        sequence = value if isinstance(value, list) else [value]
        if not all(isinstance(item, str | int | float | bool) for item in sequence):
            return None
        values[key] = [str(item) for item in sequence]
    if tab == "wishlists":
        wishlist_state = parse_wishlist_state(
            values, default_page_size=50, max_page_size=250, long_standing_days=180
        )
        if wishlist_state.notices:
            return None
        return encode_state(wishlist_state)
    if tab == "adult":
        adult_state = parse_adult_state(values, 50, 250)
        if adult_state.notices:
            return None
        return encode_adult_state(adult_state, 50)
    if tab == "trakt":
        state = parse_trakt_state(values, 50, 250)
        if state.notices:
            return None
        return encode_trakt_state(state, 50)
    if tab != "trakt":
        return None
    return None


def parse_trakt_state(
    query: Mapping[str, Sequence[str] | str],
    default_page_size: int = 50,
    max_page_size: int = 250,
) -> TraktFilterState:
    """Parse and validate the Trakt filter contract shared by routes and presets."""
    # pylint: disable=too-many-branches,too-many-statements,too-many-boolean-expressions

    state = TraktFilterState(per_page=default_page_size)
    state.q = _preset_first(query, "q").strip()
    for field_name, allowed in (("type", {"movie", "show"}), ("quality", {"UHD", "HD", "SD"})):
        requested = list(dict.fromkeys(_preset_values(query, field_name)))
        setattr(state, field_name, [value for value in requested if value in allowed])
        if len(getattr(state, field_name)) != len(requested):
            state.notices.append(f"Invalid {field_name} value was ignored.")
    state.discount_min, invalid = parse_discount_min(_preset_first(query, "discount_min"))
    if invalid:
        state.notices.append("Invalid discount_min value was ignored.")
    for key in ("price_below", "price_min"):
        value = _preset_first(query, key)
        if value:
            try:
                amount = Decimal(value)
                if (
                    not amount.is_finite()
                    or amount < 0
                    or amount > Decimal("1000000000")
                    or (key == "price_below" and amount == 0)
                ):
                    raise ValueError
                setattr(state, key, format(amount.normalize(), "f"))
            except (ValueError, ArithmeticError, InvalidOperation):
                state.notices.append(f"Invalid {key} value was ignored.")
    for key, allowed in (
        ("buyable", {"any", "yes", "no"}),
        ("monitor_sale", {"any", "yes", "no"}),
        ("status", {"current", "collected", "removed", "all"}),
    ):
        value = _preset_first(query, key, "any" if key != "status" else "current")
        if value not in allowed:
            state.notices.append(f"Invalid {key} value was ignored.")
        else:
            setattr(state, key, value)
    for key in ("age_min", "age_max", "year_min", "year_max", "alerted_within"):
        value = _preset_first(query, key)
        if value:
            try:
                number = int(value)
                if (
                    number < 0
                    or (key.startswith("year_") and (len(value) != 4 or not 1000 <= number <= 9999))
                    or (key.startswith("age_") and number not in {7, 14, 30, 60, 90, 180, 365, 730})
                    or (key == "alerted_within" and number > 3650)
                ):
                    raise ValueError
                setattr(state, key, number)
            except ValueError:
                state.notices.append(f"Invalid {key} value was ignored.")
    for key in ("show_superseded",):
        value = _preset_first(query, key, "0")
        if value not in {"0", "1"}:
            state.notices.append(f"Invalid {key} value was ignored.")
        else:
            setattr(state, key, value == "1")
    state.sort = _preset_first(
        query, "sort", "discount" if state.discount_min is not None else "age"
    )
    if state.sort not in {
        "title",
        "year",
        "type",
        "quality",
        "price",
        "reference",
        "discount",
        "age",
        "last_seen",
        "monitor_sale",
        "last_alert",
    }:
        state.sort = "age"
        state.notices.append("Invalid sort value was ignored.")
    default_direction = TRAKT_SORT_DEFAULTS[state.sort]
    state.direction = _preset_first(query, "dir", default_direction)
    if state.direction not in {"asc", "desc"}:
        state.direction = "desc"
        state.notices.append("Invalid dir value was ignored.")
    for key in ("page", "per_page"):
        value = _preset_first(query, key)
        if value:
            try:
                number = int(value)
                valid = (
                    1 <= number <= 1_000_000
                    if key == "page"
                    else number in {25, 50, 100, 250} and number <= max_page_size
                )
                if not valid:
                    raise ValueError
                setattr(state, key, number)
            except ValueError:
                state.notices.append(f"Invalid {key} value was ignored.")
    unknown = set(query) - {
        "q",
        "type",
        "quality",
        "discount_min",
        "price_below",
        "price_min",
        "buyable",
        "monitor_sale",
        "status",
        "age_min",
        "age_max",
        "year_min",
        "year_max",
        "alerted_within",
        "show_superseded",
        "sort",
        "dir",
        "page",
        "per_page",
    }
    if unknown:
        state.notices.append("Unknown Trakt parameters were ignored.")
    return state


def _preset_values(query: Mapping[str, Sequence[str] | str], key: str) -> list[str]:
    value = query.get(key, [])
    return [value] if isinstance(value, str) else list(value)


def _preset_first(query: Mapping[str, Sequence[str] | str], key: str, default: str = "") -> str:
    values = _preset_values(query, key)
    return values[0] if values else default


def encode_trakt_state(
    state: TraktFilterState, default_page_size: int = 50
) -> dict[str, str | list[str]]:
    """Return canonical Trakt query values for a validated preset state."""
    values: dict[str, str | list[str]] = {}
    for name in (
        "q",
        "type",
        "quality",
        "discount_min",
        "price_below",
        "price_min",
        "buyable",
        "monitor_sale",
        "status",
        "age_min",
        "age_max",
        "year_min",
        "year_max",
        "alerted_within",
        "show_superseded",
        "sort",
        "direction",
        "page",
        "per_page",
    ):
        value = getattr(state, name)
        if value in ("", None, [], False):
            continue
        key = "dir" if name == "direction" else name
        if name == "per_page" and value == default_page_size:
            continue
        if name == "page" and value == 1:
            continue
        if name == "status" and value == "current":
            continue
        if (name == "buyable" and value == "any") or (name == "monitor_sale" and value == "any"):
            continue
        values[key] = [str(item) for item in value] if isinstance(value, list) else str(value)
    return values


def load_presets(
    path: str | Path | None,
    tab: str,
    *,
    root_path: str = "",
    adult_slug: str = "videos",
) -> list[dict[str, str]]:
    """Load valid, unique presets for one tab; invalid entries are logged and skipped."""
    # pylint: disable=too-many-locals
    if path is None:
        return []
    try:
        preset_path = Path(path)
        file_stat = preset_path.stat()
        data = _read_yaml(str(preset_path.resolve()), file_stat.st_mtime_ns, file_stat.st_size)
    except (OSError, yaml.YAMLError) as exc:
        LOGGER.warning("Unable to load saved views from %s: %s", path, exc)
        return []
    if not isinstance(data, list):
        LOGGER.warning("Saved views file %s must contain a YAML list", path)
        return []
    root = root_path.rstrip("/")
    base = {"wishlists": "/wishlists", "trakt": "/trakt", "adult": f"/{adult_slug}"}.get(tab)
    if base is None:
        return []
    presets: list[dict[str, str]] = []
    seen: set[tuple[str, str]] = set()
    for index, entry in enumerate(data):
        if not isinstance(entry, dict):
            LOGGER.warning("Ignoring saved view entry %d: expected a mapping", index + 1)
            continue
        entry_tab, name, params = entry.get("tab"), entry.get("name"), entry.get("query")
        if entry_tab not in {"wishlists", "trakt", "adult"}:
            LOGGER.warning("Ignoring saved view entry %d: unknown tab", index + 1)
            continue
        if not isinstance(name, str) or not name.strip():
            LOGGER.warning("Ignoring saved view entry %d: name must not be empty", index + 1)
            continue
        identity = (entry_tab, name.strip().casefold())
        if identity in seen:
            LOGGER.warning("Ignoring saved view entry %d: duplicate name", index + 1)
            continue
        seen.add(identity)
        if not isinstance(params, dict):
            LOGGER.warning("Ignoring saved view entry %d: query must be a mapping", index + 1)
            continue
        validated = _valid_params(entry_tab, params)
        if validated is None:
            LOGGER.warning("Ignoring saved view entry %d: invalid parameters", index + 1)
            continue
        if entry_tab != tab:
            continue
        query = urlencode(validated, doseq=True)
        presets.append({"name": name.strip(), "url": root + base + (f"?{query}" if query else "")})
    return presets
