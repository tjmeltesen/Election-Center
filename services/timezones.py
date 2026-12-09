"""Central Time at UI boundaries; model datetimes remain naive UTC."""

from datetime import UTC, datetime
from zoneinfo import ZoneInfo

CENTRAL_TIME_ZONE = "America/Chicago"
CENTRAL = ZoneInfo(CENTRAL_TIME_ZONE)


def central_to_utc(value: datetime) -> datetime:
    candidates: set[datetime] = set()
    for fold in (0, 1):
        try:
            utc = value.replace(tzinfo=CENTRAL, fold=fold).astimezone(UTC)
        except OverflowError as error:
            raise ValueError(
                "This date and time is outside the supported UTC range"
            ) from error
        if utc.astimezone(CENTRAL).replace(tzinfo=None) == value:
            candidates.add(utc.replace(tzinfo=None))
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
    return value.replace(tzinfo=UTC).astimezone(CENTRAL).replace(tzinfo=None)
