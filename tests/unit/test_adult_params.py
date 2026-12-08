"""Adult and shared parameter parsing regressions."""

import pytest

from storm_monitor_explorer.web.params import (
    encode_adult_state,
    encode_state,
    parse_adult_state,
    parse_wishlist_state,
)


def test_long_standing_round_trip_does_not_notice_custom_threshold() -> None:
    state = parse_wishlist_state({"long_standing": "1"}, long_standing_days=200)
    serialized = {key: [value] for key, value in encode_state(state).items()}
    reparsed = parse_wishlist_state(serialized, long_standing_days=200)
    assert reparsed.notices == []


def test_invalid_wishlist_sort_with_discount_uses_discount_default() -> None:
    state = parse_wishlist_state({"sort": "invalid", "discount_min": "25"})
    assert state.sort == "discount"


def test_adult_discount_first_seen_sort_survives_canonical_round_trip() -> None:
    state = parse_adult_state({"discount_min": "25", "sort": "first_seen"})
    serialized = encode_adult_state(state)
    assert serialized["sort"] == "first_seen"
    reparsed = parse_adult_state(serialized)
    assert reparsed.sort == "first_seen"


def test_adult_tab_label_requires_bounded_non_control_text() -> None:
    from pydantic import ValidationError

    from storm_monitor_explorer.config import Settings

    common = {
        "_env_file": None,
        "auth_mode": "none",
        "allow_unauthenticated": True,
        "host": "127.0.0.1",
        "wishlist_db_path": "synthetic-placeholder.db",
    }
    assert Settings(**common, adult_tab_label="Media catalog").adult_tab_label == "Media catalog"
    for value in ("", "x" * 81):
        try:
            Settings(**common, adult_tab_label=value)
        except ValidationError:
            pass
        else:
            raise AssertionError(f"accepted invalid adult label {value!r}")
    with pytest.raises(ValidationError, match="control characters"):
        Settings(**common, adult_tab_label="Bad\nLabel")
    with pytest.raises(ValidationError, match="control characters"):
        Settings(**common, adult_tab_label="Bad\x7fLabel")
