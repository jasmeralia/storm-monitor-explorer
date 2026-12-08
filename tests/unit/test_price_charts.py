"""Server-rendered price chart geometry and detail rendering regressions."""

from __future__ import annotations

from datetime import UTC, datetime, timedelta
from pathlib import Path

from storm_monitor_explorer.web.svg import compute_price_chart


def _row(minutes: int, price: int | None, **values: object) -> dict[str, object]:
    return {
        "observed_at": (datetime(2026, 1, 1, tzinfo=UTC) + timedelta(minutes=minutes)).isoformat(),
        "price_cents": price,
        "currency": "USD",
        "present": 1,
        "available": 1,
        **values,
    }


def test_chart_geometry_orders_points_oldest_to_newest_and_uses_real_time() -> None:
    chart = compute_price_chart(
        [_row(60, 2000), _row(0, 1000)], currency="USD", display_timezone="UTC"
    )

    assert chart.kind == "chart"
    assert [point.observed_at for point in chart.points] == [
        "2026-01-01T00:00:00+00:00",
        "2026-01-01T01:00:00+00:00",
    ]
    assert chart.points[0].x < chart.points[1].x
    assert chart.path.startswith("M") and " H" in chart.path


def test_chart_geometry_keeps_first_changes_and_last_and_breaks_unpriced_gaps() -> None:
    rows = [
        _row(0, 1000),
        _row(1, 1000),
        _row(2, 1200),
        _row(3, None),
        _row(4, 1500, present=0),
        _row(5, 800),
    ]

    chart = compute_price_chart(rows, currency="USD", display_timezone="UTC")

    assert [point.price_cents for point in chart.points] == [1000, 1200, None, None, 800]
    assert chart.path.count("M") == 2


def test_chart_geometry_reports_empty_single_flat_and_video_zero_cases() -> None:
    assert compute_price_chart([], currency="USD", display_timezone="UTC").kind == "empty"
    single = compute_price_chart([_row(0, 1250)], currency="USD", display_timezone="UTC")
    assert single.kind == "single"
    assert single.points[0].price_cents == 1250

    flat = compute_price_chart(
        [_row(0, 1250), _row(60, 1250)], currency="USD", display_timezone="UTC"
    )
    assert flat.kind == "chart"
    assert flat.points[0].y == flat.points[1].y

    video_zero = compute_price_chart(
        [_row(0, 0), _row(60, 1000)], currency="USD", display_timezone="UTC", source="video"
    )
    assert [point.price_cents for point in video_zero.points] == [0, 1000]


def test_chart_geometry_uses_bounded_change_points_and_checked_time() -> None:
    rows = [_row(index, 1000 + index) for index in range(142)]
    checked_at = "2026-01-02T00:00:00+00:00"

    chart = compute_price_chart(
        rows,
        currency="USD",
        display_timezone="UTC",
        source="video",
        price_checked_at=checked_at,
    )

    assert len(chart.points) == 143
    assert chart.points[-1].observed_at == checked_at
    assert chart.show_markers is False


def test_wishlist_zero_null_and_absent_observations_are_gaps() -> None:
    rows = [
        _row(0, 1000, compare_at_price_cents=1500),
        _row(1, 0),
        _row(2, None),
        _row(3, 2000, present=0),
        _row(4, 1200, available=0, compare_at_price_cents=1800),
    ]
    chart = compute_price_chart(rows, currency="USD", display_timezone="UTC")

    assert chart.kind == "chart"
    assert chart.path.count("M") == 2
    assert chart.compare_path
    assert chart.points[3].price_cents is None
    assert chart.points[4].available is False
    assert compute_price_chart([_row(0, 0)], currency="USD", display_timezone="UTC").kind == "empty"


def test_chart_geometry_formats_dates_in_requested_timezone_and_mixed_currency_note() -> None:
    chart = compute_price_chart(
        [_row(0, 1000), _row(60, 1100)],
        currency="CAD",
        display_timezone="America/Los_Angeles",
        note="Values are shown as CAD; retained history includes multiple currencies.",
    )

    assert chart.points[0].date_label == "2025-12-31 16:00"
    assert "CAD 11.00" in chart.summary
    assert "multiple currencies" in chart.note


def test_price_chart_scroll_box_and_svg_have_the_fixed_responsive_size() -> None:
    project_root = Path(__file__).parents[2]
    css = (project_root / "src/storm_monitor_explorer/static/css/app.css").read_text(
        encoding="utf-8"
    )
    partial = (
        project_root / "src/storm_monitor_explorer/templates/partials/price_chart.html"
    ).read_text(encoding="utf-8")

    assert ".price-chart-scroll { max-width: 100%; overflow-x: auto;" in css
    assert "width: 100%; min-width: 640px; max-width: 800px;" in css
    assert 'viewBox="0 0 640 280"' in partial
