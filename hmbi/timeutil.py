"""Instants and wall clocks.

Every column that holds an instant is `UTCDateTime`. SQLite has no datetime
type: SQLAlchemy's DateTime writes whatever wall clock it is handed and drops
the zone, so a Berlin 18:00 was stored as "18:00" and read back naive. Code
then compared it with an aware `now()` and raised, or treated it as UTC and
was an hour or two off (review 2026-09-23). This type is the one place that
decides: aware values are converted to UTC before they are written, and every
value read comes back aware in UTC.

A naive value on write is taken as UTC, which is what the old column did with
it too. Producers are expected to hand aware values; `to_utc` is how a local
wall clock with its IANA zone becomes one.
"""

from datetime import date, datetime, time, timezone
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError

from sqlalchemy import DateTime
from sqlalchemy.types import TypeDecorator

UTC = timezone.utc


def utcnow() -> datetime:
    return datetime.now(UTC)


def as_utc(dt: datetime | None) -> datetime | None:
    """Aware UTC for an instant; a naive value is taken as UTC already."""
    if dt is None:
        return None
    if dt.tzinfo is None:
        return dt.replace(tzinfo=UTC)
    return dt.astimezone(UTC)


def zone(name: str | None, fallback: str | None = None) -> ZoneInfo:
    if fallback is None:
        from hmbi.config import settings  # late: config must not import this module's users
        fallback = settings.tz
    try:
        return ZoneInfo(name or fallback)
    except (ZoneInfoNotFoundError, ValueError):
        return ZoneInfo(fallback)


def valid_zone(name: str) -> bool:
    try:
        ZoneInfo(name)
        return True
    except (ZoneInfoNotFoundError, ValueError):
        return False


def to_utc(value: datetime | date, tz: str | None) -> datetime:
    """A wall clock in zone `tz` as a UTC instant. An aware value keeps its own
    offset; a bare date means local midnight."""
    if not isinstance(value, datetime):
        value = datetime.combine(value, time.min)
    if value.tzinfo is None:
        value = value.replace(tzinfo=zone(tz))
    return value.astimezone(UTC)


def to_local(dt: datetime, tz: str | None) -> datetime:
    return as_utc(dt).astimezone(zone(tz))


class UTCDateTime(TypeDecorator):
    """DATETIME column holding a UTC instant (see module docstring)."""

    impl = DateTime
    cache_ok = True

    def process_bind_param(self, value, dialect):
        if value is None:
            return None
        return as_utc(value).replace(tzinfo=None)

    def process_result_value(self, value, dialect):
        if value is None:
            return None
        return value.replace(tzinfo=UTC)
