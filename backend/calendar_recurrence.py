from datetime import date, datetime, timedelta, timezone, tzinfo
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError


def validate_iana_time_zone(value: str | None) -> str | None:
    if value is None:
        return None
    try:
        ZoneInfo(value)
    except (ValueError, ZoneInfoNotFoundError):
        raise ValueError("Time zone must be a valid IANA time zone.") from None
    return value


def recurrence_time_zone(
    starts_at: datetime,
    time_zone: str | None,
) -> tzinfo:
    if time_zone:
        return ZoneInfo(time_zone)
    if starts_at.tzinfo is None or starts_at.utcoffset() is None:
        raise ValueError("Recurring event timestamps must include a time zone.")
    return starts_at.tzinfo


def recurrence_local_start(starts_at: datetime, time_zone: str | None) -> datetime:
    return starts_at.astimezone(recurrence_time_zone(starts_at, time_zone))


def recurrence_occurrence_start(
    starts_at: datetime,
    time_zone: str | None,
    occurrence_date: date,
) -> datetime:
    local_start = recurrence_local_start(starts_at, time_zone)
    return datetime.combine(
        occurrence_date,
        local_start.timetz().replace(tzinfo=None),
        tzinfo=local_start.tzinfo,
    )


def recurrence_occurrence_end(
    occurrence_start: datetime,
    duration: timedelta,
) -> datetime:
    return (
        occurrence_start.astimezone(timezone.utc) + duration
    ).astimezone(occurrence_start.tzinfo)
