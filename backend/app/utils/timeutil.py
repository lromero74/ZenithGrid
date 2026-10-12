"""Time helpers.

`datetime.utcnow()` is deprecated as of Python 3.12. `utcnow()` is a drop-in
replacement that returns the SAME value it always did — a *naive* UTC timestamp
— using the non-deprecated timezone-aware API.

Naive UTC is preserved deliberately: the ORM models and the comparisons spread
throughout this codebase assume naive UTC datetimes. Returning an aware datetime
here would raise "can't compare offset-naive and offset-aware datetimes" at
runtime. Anywhere you would have written ``datetime.utcnow()`` (or passed
``datetime.utcnow`` as a callable default), use ``utcnow`` instead.
"""

from datetime import datetime, timezone
from typing import Annotated, Optional

from pydantic import AfterValidator


def utcnow() -> datetime:
    """Return the current UTC time as a naive ``datetime`` (tzinfo stripped)."""
    return datetime.now(timezone.utc).replace(tzinfo=None)


def utcfromtimestamp(ts: float) -> datetime:
    """Naive UTC ``datetime`` from a POSIX timestamp.

    Drop-in for the deprecated ``datetime.utcfromtimestamp(ts)`` — same naive
    UTC value, using the non-deprecated timezone-aware API.
    """
    return datetime.fromtimestamp(ts, timezone.utc).replace(tzinfo=None)


def to_naive_utc(value: Optional[datetime]) -> Optional[datetime]:
    """Normalize an aware datetime to naive UTC; naive values pass through.

    pydantic parses "...Z", "+02:00" and bare Unix timestamps as AWARE
    datetimes. This codebase is naive UTC, so aware inputs must be converted
    at the boundary (comparing them with naive values raises TypeError, and
    asyncpg rejects them for ``timestamp without time zone`` columns).
    """
    if value is None or value.tzinfo is None:
        return value
    return value.astimezone(timezone.utc).replace(tzinfo=None)


#: Use for every datetime that arrives from a client (query params, request
#: bodies): accepts anything pydantic accepts, always yields naive UTC.
NaiveUtcDatetime = Annotated[datetime, AfterValidator(to_naive_utc)]


def utc_epoch(dt: datetime) -> float:
    """POSIX epoch seconds for ``dt``, treating a NAIVE value as UTC.

    ``naive.timestamp()`` interprets the value as *host-local* time, so on a
    host that is not on UTC it is off by the UTC offset for this codebase's
    naive-UTC datetimes. Aware values are honoured as-is.
    """
    if dt.tzinfo is None:
        dt = dt.replace(tzinfo=timezone.utc)
    return dt.timestamp()


def utcnow_epoch() -> float:
    """Current POSIX epoch seconds (true UTC epoch, independent of host TZ)."""
    return utc_epoch(utcnow())
