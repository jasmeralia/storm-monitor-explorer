"""Geometry for accessible, server-rendered price-history SVG charts."""

from __future__ import annotations

import math
from dataclasses import dataclass
from datetime import UTC, datetime
from zoneinfo import ZoneInfo

WIDTH = 640
HEIGHT = 280
LEFT = 60
RIGHT = 16
TOP = 16
BOTTOM = 68
PLOT_RIGHT = WIDTH - RIGHT
PLOT_BOTTOM = HEIGHT - BOTTOM
MAX_POINTS = 120


@dataclass(frozen=True)
# pylint: disable=too-many-instance-attributes
class ChartPoint:
    observed_at: str
    date_label: str
    price_cents: int | None
    price_label: str
    x: float
    y: float
    list_price_cents: int | None
    available: bool | None
    present: bool | None


@dataclass(frozen=True)
# pylint: disable=too-many-instance-attributes
class PriceChart:
    kind: str
    currency: str
    points: tuple[ChartPoint, ...] = ()
    path: str = ""
    compare_path: str = ""
    ticks: tuple[tuple[float, str], ...] = ()
    date_ticks: tuple[tuple[float, str], ...] = ()
    summary: str = ""
    latest_label: str = ""
    show_markers: bool = True
    note: str = ""


def _timestamp(value: object) -> datetime:
    parsed = datetime.fromisoformat(str(value).replace("Z", "+00:00"))
    return parsed.replace(tzinfo=UTC) if parsed.tzinfo is None else parsed.astimezone(UTC)


def _round_step(value: float) -> float:
    if value <= 0:
        return 1
    magnitude = 10 ** math.floor(math.log10(value))
    fraction = value / magnitude
    units = 1 if fraction <= 1 else 2 if fraction <= 2 else 5 if fraction <= 5 else 10
    return float(units * magnitude)


def _integer(value: object) -> int | None:
    if value is None:
        return None
    try:
        return int(str(value))
    except ValueError:
        return None


def _money(cents: int | None, currency: str) -> str:
    return "—" if cents is None else f"{currency} {cents / 100:,.2f}"


def compute_price_chart(
    rows: list[dict[str, object]],
    *,
    currency: str,
    display_timezone: str,
    source: str = "wishlist",
    price_checked_at: str | None = None,
    note: str = "",
) -> PriceChart:
    """Return chart geometry after retaining only meaningful observations."""
    # pylint: disable=too-many-arguments,too-many-branches,too-many-locals,too-many-statements
    ordered = sorted(
        rows,
        key=lambda row: (_timestamp(row["observed_at"]), _integer(row.get("id")) or 0),
    )
    if not ordered:
        return PriceChart("empty", currency, note=note)

    def price(row: dict[str, object]) -> int | None:
        if row.get("present") is not None and not bool(row.get("present")):
            return None
        value = row.get("price_cents")
        if value is None:
            return None
        cents = _integer(value)
        if cents is None:
            return None
        if source == "wishlist" and cents <= 0:
            return None
        return cents

    keep = [0]
    previous = ordered[0]
    for index in range(1, len(ordered)):
        row = ordered[index]
        keys = ("price_cents", "list_price_cents", "compare_at_price_cents", "available", "present")
        if any(row.get(key) != previous.get(key) for key in keys):
            keep.append(index)
        previous = row
    if len(ordered) > 1 and keep[-1] != len(ordered) - 1:
        keep.append(len(ordered) - 1)
    selected = [ordered[index] for index in keep]
    priced = [price(row) for row in selected]
    if not any(value is not None for value in priced):
        return PriceChart("empty", currency, note=note)
    if len(selected) == 1:
        stamp = _timestamp(selected[0]["observed_at"]).astimezone(ZoneInfo(display_timezone))
        value = priced[0]
        label = stamp.strftime("%Y-%m-%d %H:%M")
        point = ChartPoint(
            str(selected[0]["observed_at"]),
            label,
            value,
            _money(value, currency),
            float(LEFT),
            float(PLOT_BOTTOM),
            None,
            None if selected[0].get("available") is None else bool(selected[0].get("available")),
            None if selected[0].get("present") is None else bool(selected[0].get("present")),
        )
        return PriceChart(
            "single",
            currency,
            points=(point,),
            summary=f"{_money(value, currency)} on {label}",
            latest_label=_money(value, currency),
            note=note,
        )

    if price_checked_at:
        last = selected[-1]
        if _timestamp(price_checked_at) > _timestamp(last["observed_at"]):
            selected.append(
                {
                    **last,
                    "observed_at": price_checked_at,
                    "id": (_integer(last.get("id")) or 0) + 1,
                }
            )
            priced.append(priced[-1])

    timestamps = [_timestamp(row["observed_at"]) for row in selected]
    start, end = timestamps[0], timestamps[-1]
    duration = max((end - start).total_seconds(), 1)
    comparison_values: list[int] = []
    for row, value in zip(selected, priced, strict=True):
        list_value = row.get("list_price_cents", row.get("compare_at_price_cents"))
        list_cents = _integer(list_value)
        if value is not None and list_cents is not None and list_cents > value:
            comparison_values.append(list_cents)
    max_cents = max([value for value in priced if value is not None] + comparison_values)
    step = _round_step(max_cents / 4)
    maximum = step * 4
    tick_values = [step * index for index in range(5)]
    points: list[ChartPoint] = []
    for index, (row, value, stamp) in enumerate(zip(selected, priced, timestamps, strict=True)):
        x = LEFT + (stamp - start).total_seconds() / duration * (PLOT_RIGHT - LEFT)
        if end == start:
            x = LEFT + index / max(1, len(selected) - 1) * (PLOT_RIGHT - LEFT)
        y = PLOT_BOTTOM if value is None else PLOT_BOTTOM - value / maximum * (PLOT_BOTTOM - TOP)
        localized = stamp.astimezone(ZoneInfo(display_timezone))
        list_value = row.get("list_price_cents", row.get("compare_at_price_cents"))
        list_cents = _integer(list_value)
        if value is None or list_cents is None or list_cents <= value:
            list_cents = None
        points.append(
            ChartPoint(
                str(row["observed_at"]),
                localized.strftime("%Y-%m-%d %H:%M"),
                value,
                _money(value, currency),
                round(x, 2),
                round(y, 2),
                list_cents,
                None if row.get("available") is None else bool(row.get("available")),
                None if row.get("present") is None else bool(row.get("present")),
            )
        )

    def make_path(list_price: bool = False) -> str:
        pieces: list[str] = []
        drawing = False
        for point in points:
            if list_price:
                cents = point.list_price_cents
                current_y = (
                    PLOT_BOTTOM - cents / maximum * (PLOT_BOTTOM - TOP)
                    if cents is not None
                    else None
                )
            else:
                cents, current_y = point.price_cents, point.y
            if cents is None or current_y is None or (not list_price and point.present is False):
                drawing = False
                continue
            if not drawing:
                pieces.append(f"M{point.x:.2f},{current_y:.2f}")
                drawing = True
            else:
                pieces.append(f"H{point.x:.2f} V{current_y:.2f}")
        return " ".join(pieces)

    target_count = min(6, len(points))
    target_times = [
        start + (end - start) * index / max(1, target_count - 1) for index in range(target_count)
    ]
    indices: list[int] = []
    for target in target_times:

        def distance(index: int, target_time: datetime = target) -> float:
            return abs((timestamps[index] - target_time).total_seconds())

        nearest = min(range(len(timestamps)), key=distance)
        if nearest not in indices:
            indices.append(nearest)
    indices.sort()
    date_ticks = tuple((points[index].x, points[index].date_label[:10]) for index in indices)
    prices_only = [value for value in priced if value is not None]
    summary = (
        f"Current {_money(priced[-1], currency)}; lowest {_money(min(prices_only), currency)}; "
        f"highest {_money(max(prices_only), currency)}; "
        f"{points[0].date_label} to {points[-1].date_label}."
    )
    ticks = tuple(
        (PLOT_BOTTOM - value / maximum * (PLOT_BOTTOM - TOP), _money(int(value), currency))
        for value in tick_values
    )
    return PriceChart(
        "chart",
        currency,
        tuple(points),
        make_path(),
        make_path(True),
        ticks,
        date_ticks,
        summary,
        _money(priced[-1], currency),
        len(points) <= MAX_POINTS,
        note,
    )
