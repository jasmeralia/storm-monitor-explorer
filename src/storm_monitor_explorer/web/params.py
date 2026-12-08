"""Validated, shareable wishlist filter state."""

from __future__ import annotations

from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from datetime import date
from decimal import Decimal, InvalidOperation
from urllib.parse import urlencode

AGE_OPTIONS = {7, 14, 30, 60, 90, 180, 365, 730}
PAGE_OPTIONS = {25, 50, 100, 250}
SORT_KEYS = {
    "name",
    "wishlist",
    "platform",
    "format",
    "price",
    "available",
    "age",
    "last_seen",
    "reference",
    "discount",
}
SORT_DEFAULTS = {
    "name": "asc",
    "wishlist": "asc",
    "platform": "asc",
    "format": "asc",
    "price": "desc",
    "available": "asc",
    "age": "desc",
    "last_seen": "desc",
    "reference": "desc",
    "discount": "desc",
}

TRAKT_SORT_DEFAULTS = {
    "title": "asc",
    "year": "desc",
    "type": "asc",
    "quality": "asc",
    "price": "desc",
    "reference": "desc",
    "discount": "desc",
    "age": "desc",
    "last_seen": "desc",
    "monitor_sale": "desc",
    "last_alert": "desc",
}

SORT_DEFAULTS_BY_TAB = {"wishlists": SORT_DEFAULTS, "trakt": TRAKT_SORT_DEFAULTS}

ADULT_SORT_DEFAULTS = {
    "title": "asc",
    "site": "asc",
    "people": "asc",
    "type": "asc",
    "duration": "desc",
    "price": "desc",
    "reference": "desc",
    "discount": "desc",
    "first_seen": "desc",
    "notified": "desc",
}


@dataclass
class AdultFilterState:  # pylint: disable=too-many-instance-attributes
    """Normalized query parameters for the adult videos page."""

    q: str = ""
    q_in: str = "title"
    site: list[str] = field(default_factory=list)
    pricing: str = "all"
    creator: list[str] = field(default_factory=list)
    performer: list[str] = field(default_factory=list)
    tag: list[str] = field(default_factory=list)
    tag_mode: str = "any"
    type: list[str] = field(default_factory=list)
    notified: str = "any"
    dur_min: int | None = None
    dur_max: int | None = None
    age_min: int | None = None
    age_max: int | None = None
    seen_after: str = ""
    seen_before: str = ""
    price_below: str = ""
    price_min: str = ""
    discount_min: int | None = None
    sale_basis: list[str] = field(default_factory=list)
    delivery_failing: bool = False
    sort: str = "first_seen"
    direction: str = "desc"
    page: int = 1
    per_page: int = 50
    notices: list[str] = field(default_factory=list)


def parse_adult_state(
    query: Mapping[str, Sequence[str] | str],
    default_page_size: int = 50,
    max_page_size: int = 250,
    long_standing_days: int = 180,
) -> AdultFilterState:
    """Validate adult query parameters and report each dropped value."""
    # pylint: disable=too-many-branches,too-many-locals,too-many-statements
    state = AdultFilterState(per_page=default_page_size)
    state.q = _first(query, "q").strip()
    state.q_in = _first(query, "q_in", "title")
    if state.q_in not in {"title", "desc"}:
        state.q_in = "title"
        state.notices.append("Invalid q_in value was ignored.")
    for key in ("site", "creator", "performer", "tag", "type"):
        setattr(state, key, list(dict.fromkeys(_values(query, key))))
    state.pricing = _first(query, "pricing", "all")
    if state.pricing not in {"all", "per_video", "subscription"}:
        state.pricing = "all"
        state.notices.append("Invalid pricing value was ignored.")
    state.tag_mode = _first(query, "tag_mode", "any")
    if state.tag_mode not in {"any", "all"}:
        state.tag_mode = "any"
        state.notices.append("Invalid tag_mode value was ignored.")
    state.notified = _first(query, "notified", "any")
    if state.notified not in {"any", "yes", "no"}:
        state.notified = "any"
        state.notices.append("Invalid notified value was ignored.")
    for key in ("dur_min", "dur_max"):
        value = _first(query, key)
        if value:
            try:
                parsed = int(value)
                if parsed < 0 or parsed > 100_000:
                    raise ValueError
                setattr(state, key, parsed)
            except ValueError:
                state.notices.append(f"Invalid {key} value was ignored.")
    for key in ("age_min", "age_max"):
        value = _first(query, key)
        if value:
            try:
                parsed = int(value)
                if parsed not in AGE_OPTIONS and parsed != long_standing_days:
                    raise ValueError
                setattr(state, key, parsed)
            except ValueError:
                state.notices.append(f"Invalid {key} value was ignored.")
    if state.age_min is not None and state.age_max is not None and state.age_min > state.age_max:
        state.age_max = None
        state.notices.append("Invalid age_max value was ignored.")
    for key in ("seen_after", "seen_before"):
        value = _first(query, key)
        if value:
            try:
                date.fromisoformat(value)
            except ValueError:
                state.notices.append(f"Invalid {key} value was ignored.")
            else:
                setattr(state, key, value)
    below = _first(query, "price_below")
    if below:
        try:
            amount = Decimal(below)
            if not amount.is_finite() or amount <= 0 or amount > Decimal("1000000000"):
                raise InvalidOperation
            state.price_below = format(amount.normalize(), "f")
        except (ArithmeticError, ValueError):
            state.notices.append("Invalid price_below value was ignored.")
    minimum_price = _first(query, "price_min")
    if minimum_price:
        try:
            amount = Decimal(minimum_price)
            if not amount.is_finite() or amount < 0 or amount > Decimal("1000000000"):
                raise InvalidOperation
            state.price_min = format(amount.normalize(), "f")
        except (ArithmeticError, ValueError):
            state.notices.append("Invalid price_min value was ignored.")
    discount, invalid = parse_discount_min(_first(query, "discount_min"))
    state.discount_min = discount
    if invalid:
        state.notices.append("Invalid discount_min value was ignored.")
    valid_basis = {"list_price", "price_drop", "below_first"}
    requested_basis = list(dict.fromkeys(_values(query, "sale_basis")))
    state.sale_basis = [value for value in requested_basis if value in valid_basis]
    if len(state.sale_basis) != len(requested_basis):
        state.notices.append("Invalid sale_basis value was ignored.")
    if state.sale_basis and state.discount_min is None:
        state.sale_basis = []
        state.notices.append("sale_basis requires discount_min and was ignored.")
    delivery = _first(query, "delivery_failing")
    if delivery in {"1", "true", "yes"}:
        state.delivery_failing = True
    elif delivery and delivery not in {"0", "false", "no"}:
        state.notices.append("Invalid delivery_failing value was ignored.")
    requested_sort = _first(query, "sort", "discount" if discount is not None else "first_seen")
    if requested_sort in ADULT_SORT_DEFAULTS:
        state.sort = requested_sort
    elif requested_sort:
        state.notices.append("Invalid sort value was ignored.")
    direction = _first(query, "dir", ADULT_SORT_DEFAULTS[state.sort])
    if direction in {"asc", "desc"}:
        state.direction = direction
    elif direction:
        state.notices.append("Invalid dir value was ignored.")
    for key in ("page", "per_page"):
        value = _first(query, key)
        if value:
            try:
                parsed = int(value)
                valid = (
                    1 <= parsed <= 1_000_000
                    if key == "page"
                    else parsed in PAGE_OPTIONS and parsed <= max_page_size
                )
                if not valid:
                    raise ValueError
                setattr(state, key, parsed)
            except ValueError:
                state.notices.append(f"Invalid {key} value was ignored.")
    return state


def parse_discount_min(value: str | None) -> tuple[int | None, bool]:
    """Validate the shared All / Any / 5%-step discount selector value."""
    if not value:
        return None, False
    try:
        parsed = int(value)
    except ValueError:
        return None, True
    if parsed == 0 or (5 <= parsed <= 90 and parsed % 5 == 0):
        return parsed, False
    return None, True


@dataclass
class WishlistFilterState:
    """Normalized query string state for the wishlist Items view."""

    # pylint: disable=too-many-instance-attributes

    q: str = ""
    q_in_url: bool = False
    platform: list[str] = field(default_factory=list)
    lists: list[str] = field(default_factory=list)
    owner: str = ""
    price_below: str = ""
    price_min: str = ""
    price_known: str = "any"
    discount_min: int | None = None
    sale_basis: list[str] = field(default_factory=list)
    available: str = "any"
    formats: list[str] = field(default_factory=list)
    age_min: int | None = None
    age_max: int | None = None
    long_standing: bool = False
    freshness: str = "all"
    added_after: str = ""
    added_before: str = ""
    seen_after: str = ""
    changed_within: int | None = None
    sort: str = "age"
    direction: str = "desc"
    page: int = 1
    per_page: int = 50
    notices: list[str] = field(default_factory=list)


@dataclass  # pylint: disable=too-many-instance-attributes
class TraktFilterState:  # pylint: disable=too-many-instance-attributes
    """Normalized Trakt item filter state shared by routes and saved presets."""

    q: str = ""
    type: list[str] = field(default_factory=list)
    quality: list[str] = field(default_factory=list)
    discount_min: int | None = None
    price_below: str = ""
    price_min: str = ""
    buyable: str = "any"
    monitor_sale: str = "any"
    status: str = "current"
    age_min: int | None = None
    age_max: int | None = None
    year_min: int | None = None
    year_max: int | None = None
    alerted_within: int | None = None
    show_superseded: bool = False
    sort: str = "age"
    direction: str = "desc"
    page: int = 1
    per_page: int = 50
    notices: list[str] = field(default_factory=list)


def _values(query: Mapping[str, Sequence[str] | str], key: str) -> list[str]:
    value = query.get(key, [])
    return [value] if isinstance(value, str) else list(value)


def _first(query: Mapping[str, Sequence[str] | str], key: str, default: str = "") -> str:
    values = _values(query, key)
    return values[0] if values else default


def parse_wishlist_state(
    query: Mapping[str, Sequence[str] | str],
    default_page_size: int = 50,
    max_page_size: int = 250,
    long_standing_days: int = 180,
) -> WishlistFilterState:
    """Parse valid filter fields and turn stale or invalid URL values into notices."""
    # Centralized validation makes malformed URL behavior consistent.
    # pylint: disable=too-many-branches,too-many-statements,too-many-locals
    state = WishlistFilterState(per_page=default_page_size)
    state.q = _first(query, "q").strip()
    state.q_in_url = _first(query, "q_in") == "url"
    state.platform = list(dict.fromkeys(_values(query, "platform")))
    state.lists = list(dict.fromkeys(_values(query, "list")))
    state.owner = _first(query, "owner").strip()
    state.formats = list(dict.fromkeys(_values(query, "format")))
    price_value = _first(query, "price_below")
    if price_value:
        try:
            amount = Decimal(price_value)
            if (
                not amount.is_finite()
                or amount <= 0
                or amount > Decimal("1000000000")
                or amount != amount.quantize(Decimal("0.01"))
            ):
                raise InvalidOperation
            state.price_below = format(amount.normalize(), "f")
        except (ArithmeticError, ValueError):
            state.notices.append("Invalid price_below value was ignored.")
    price_min_value = _first(query, "price_min")
    if price_min_value:
        try:
            amount = Decimal(price_min_value)
            if not amount.is_finite() or amount < 0 or amount > Decimal("1000000000"):
                raise InvalidOperation
            state.price_min = format(amount.normalize(), "f")
        except (ArithmeticError, ValueError):
            state.notices.append("Invalid price_min value was ignored.")
    discount_value = _first(query, "discount_min")
    if discount_value:
        try:
            parsed_discount = int(discount_value)
            if parsed_discount != 0 and (
                parsed_discount < 5 or parsed_discount > 90 or parsed_discount % 5
            ):
                raise ValueError
            state.discount_min = parsed_discount
        except ValueError:
            state.notices.append("Invalid discount_min value was ignored.")
    state.sale_basis = [
        value
        for value in dict.fromkeys(_values(query, "sale_basis"))
        if value in {"list_price", "price_drop", "last_change"}
    ]
    requested_basis = list(dict.fromkeys(_values(query, "sale_basis")))
    if len(state.sale_basis) != len(requested_basis):
        state.notices.append("Invalid sale_basis value was ignored.")
    if state.sale_basis and state.discount_min is None:
        state.sale_basis = []
        state.notices.append("sale_basis requires discount_min and was ignored.")
    state.price_known = _first(query, "price_known", "any")
    if state.price_known not in {"any", "known", "unknown"}:
        state.price_known = "any"
        state.notices.append("Invalid price_known value was ignored.")
    state.available = _first(query, "available", "any")
    if state.available not in {"any", "yes", "no"}:
        state.available = "any"
        state.notices.append("Invalid availability value was ignored.")
    elif state.discount_min is not None and not _values(query, "available"):
        state.available = "yes"
    for key in ("age_min", "age_max"):
        value = _first(query, key)
        if not value:
            continue
        try:
            parsed = int(value)
        except ValueError:
            state.notices.append(f"Invalid {key} value was ignored.")
            continue
        if parsed not in AGE_OPTIONS and parsed != long_standing_days:
            state.notices.append(f"Invalid {key} value was ignored.")
            continue
        setattr(state, key, parsed)
    state.long_standing = _first(query, "long_standing") in {"1", "true", "yes"}
    if state.long_standing and state.age_min is None:
        state.age_min = long_standing_days
    if state.age_min is not None and state.age_max is not None and state.age_min > state.age_max:
        state.age_max = None
        state.notices.append("age_max below age_min was ignored.")
    requested_sort = _first(query, "sort", "discount" if state.discount_min is not None else "age")
    if requested_sort in SORT_KEYS:
        state.sort = requested_sort
    elif requested_sort:
        state.sort = "discount" if state.discount_min is not None else "age"
        state.notices.append("Invalid sort value was ignored.")
    requested_direction = _first(query, "dir", SORT_DEFAULTS.get(state.sort, "asc"))
    if requested_direction in {"asc", "desc"}:
        state.direction = requested_direction
    elif requested_direction:
        state.notices.append("Invalid sort direction was ignored.")
    state.freshness = _first(query, "freshness", "all")
    if state.freshness not in {"all", "fresh", "stale"}:
        state.freshness = "all"
        state.notices.append("Invalid freshness value was ignored.")
    for key in ("added_after", "added_before", "seen_after"):
        value = _first(query, key)
        if value:
            try:
                date.fromisoformat(value)
            except ValueError:
                state.notices.append(f"Invalid {key} date was ignored.")
            else:
                setattr(state, key, value)
    changed_value = _first(query, "changed_within")
    if changed_value:
        try:
            changed_days = int(changed_value)
            if not 1 <= changed_days <= 3650:
                raise ValueError
            state.changed_within = changed_days
        except ValueError:
            state.notices.append("Invalid changed_within value was ignored.")
    for key, _default in (("page", 1), ("per_page", default_page_size)):
        value = _first(query, key)
        if not value:
            continue
        try:
            parsed = int(value)
        except ValueError:
            state.notices.append(f"Invalid {key} value was ignored.")
            continue
        valid = (
            1 <= parsed <= 1_000_000
            if key == "page"
            else parsed in PAGE_OPTIONS and parsed <= max_page_size
        )
        if not valid:
            state.notices.append(f"Invalid {key} value was ignored.")
            continue
        setattr(state, key, parsed)
    return state


def encode_state(
    state: WishlistFilterState, default_page_size: int = 50
) -> dict[str, str | list[str]]:
    """Return non-default parameters suitable for a canonical query string."""
    # Serialization explicitly omits every default field from shareable URLs.
    # pylint: disable=too-many-branches
    result: dict[str, str | list[str]] = {}
    if state.q:
        result["q"] = state.q
    if state.q_in_url:
        result["q_in"] = "url"
    if state.platform:
        result["platform"] = state.platform
    if state.lists:
        result["list"] = state.lists
    if state.owner:
        result["owner"] = state.owner
    if state.price_below:
        result["price_below"] = state.price_below
    if state.price_min:
        result["price_min"] = state.price_min
    if state.price_known != "any":
        result["price_known"] = state.price_known
    if state.discount_min is not None:
        result["discount_min"] = str(state.discount_min)
    if state.sale_basis:
        result["sale_basis"] = state.sale_basis
    if state.available != "any":
        result["available"] = state.available
    if state.formats:
        result["format"] = state.formats
    if state.age_min is not None:
        result["age_min"] = str(state.age_min)
    if state.age_max is not None:
        result["age_max"] = str(state.age_max)
    if state.long_standing:
        result["long_standing"] = "1"
    if state.freshness != "all":
        result["freshness"] = state.freshness
    for key in ("added_after", "added_before", "seen_after"):
        value = getattr(state, key)
        if value:
            result[key] = value
    if state.changed_within is not None:
        result["changed_within"] = str(state.changed_within)
    default_sort = "discount" if state.discount_min is not None else "age"
    default_direction = SORT_DEFAULTS[default_sort]
    if state.sort != default_sort or state.direction != default_direction:
        result["sort"] = state.sort
        result["dir"] = state.direction
    if state.page != 1:
        result["page"] = str(state.page)
    if state.per_page != default_page_size:
        result["per_page"] = str(state.per_page)
    return result


def encode_adult_state(
    state: AdultFilterState, default_page_size: int = 50
) -> dict[str, str | list[str]]:
    """Serialize normalized adult filters, omitting defaults for canonical share URLs."""
    values: dict[str, str | list[str]] = {}
    scalars = {
        "q": state.q,
        "q_in": state.q_in if state.q_in != "title" else "",
        "pricing": state.pricing if state.pricing != "all" else "",
        "tag_mode": state.tag_mode if state.tag_mode != "any" else "",
        "notified": state.notified if state.notified != "any" else "",
        "seen_after": state.seen_after,
        "seen_before": state.seen_before,
        "price_below": state.price_below,
        "price_min": state.price_min,
    }
    for key, value in scalars.items():
        if value:
            values[key] = value
    for key in ("site", "creator", "performer", "tag", "type", "sale_basis"):
        items = getattr(state, key)
        if items:
            values[key] = list(dict.fromkeys(items))
    for key in ("dur_min", "dur_max", "age_min", "age_max", "discount_min"):
        value = getattr(state, key)
        if value is not None:
            values[key] = str(value)
    if state.delivery_failing:
        values["delivery_failing"] = "1"
    default_sort = "discount" if state.discount_min is not None else "first_seen"
    natural = ADULT_SORT_DEFAULTS.get(state.sort, "asc")
    if state.sort != default_sort:
        values["sort"] = state.sort
    if state.direction != natural:
        values["dir"] = state.direction
    if state.page != 1:
        values["page"] = str(state.page)
    if state.per_page != default_page_size:
        values["per_page"] = str(state.per_page)
    return dict(sorted(values.items()))


def canonical_query(values: Mapping[str, str | Sequence[str] | None]) -> str:
    """Encode a validated parameter set in stable key order without duplicate pairs."""
    pairs: list[tuple[str, str]] = []
    for key in sorted(values):
        value = values[key]
        if value is None:
            continue
        items = [value] if isinstance(value, str) else list(value)
        for item in dict.fromkeys(str(item) for item in items if str(item) != ""):
            pairs.append((key, item))
    return urlencode(pairs)
