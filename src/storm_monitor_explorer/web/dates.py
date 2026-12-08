"""Display-timezone date boundaries for timestamps stored in UTC."""

from datetime import UTC, date, datetime, time, timedelta
from zoneinfo import ZoneInfo


def date_range_bounds(value: str, timezone_name: str) -> tuple[str, str]:
    """Return inclusive local-day start and exclusive next-day start as UTC timestamps."""
    local_day = date.fromisoformat(value)
    zone = ZoneInfo(timezone_name)
    start = datetime.combine(local_day, time.min, tzinfo=zone).astimezone(UTC)
    end = datetime.combine(local_day + timedelta(days=1), time.min, tzinfo=zone).astimezone(UTC)
    return start.isoformat(), end.isoformat()
