"""Central Time conversion at UI boundaries; DB datetimes stay UTC."""

from datetime import UTC, datetime
from zoneinfo import ZoneInfo

CENTRAL_TIME_ZONE = "America/Chicago"
CENTRAL = ZoneInfo(CENTRAL_TIME_ZONE)


def central_to_utc(value: datetime) -> datetime:
    """Convert naive America/Chicago datetime to aware UTC, rejecting DST gaps/folds."""
    naive = value.replace(tzinfo=None)
    candidates: set[datetime] = set()
    for fold in (0, 1):
        try:
            utc_dt = naive.replace(tzinfo=CENTRAL, fold=fold).astimezone(UTC)
        except OverflowError as exc:
            raise ValueError(
                "This date and time is outside the supported UTC range."
            ) from exc
        if utc_dt.astimezone(CENTRAL).replace(tzinfo=None) == naive:
            candidates.add(utc_dt)
    if not candidates:
        raise ValueError(
            "This Central Time does not exist because of daylight saving. "
            "Choose a time outside the skipped hour."
        )
    if len(candidates) != 1:
        raise ValueError(
            "This Central Time occurs twice because of daylight saving. "
            "Choose a time outside the repeated hour."
        )
    return candidates.pop()


def utc_to_central(value: datetime) -> datetime:
    """Convert UTC datetime (aware or naive) to naive America/Chicago datetime."""
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    return value.astimezone(CENTRAL).replace(tzinfo=None)


def format_central(value: datetime | None, fmt: str = "%Y-%m-%d %I:%M %p %Z") -> str:
    """Format a UTC datetime for display in Central Time."""
    if value is None:
        return ""
    if value.tzinfo is None:
        value = value.replace(tzinfo=UTC)
    return value.astimezone(CENTRAL).strftime(fmt)
