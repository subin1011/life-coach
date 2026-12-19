"""Cadence: when a reminder repeats, and the deterministic engine that finds the next occurrence.

An occurrence is a wall-clock time in the cadence's own IANA timezone, so "9:00" stays 9:00 for the
person across daylight-saving changes. Everything is pure: time is passed in, never read.

DST rules (both come from ``zoneinfo`` with ``fold=0``, asserted in the tests):
- a wall time that does not exist (spring forward) is shifted forward by the gap (02:30 -> 03:30);
- an ambiguous wall time (fall back) fires once, at its first occurrence.

Interval anchoring is done on the intended local calendar date, never on the DST-shifted one:
daily counts local days from ``starts_on``, weekly counts Monday-based weeks, monthly counts
calendar months. A ``month_day`` beyond the month's length clamps to the last day.
"""

from __future__ import annotations

import calendar
import re
from collections.abc import Iterator, Mapping
from dataclasses import dataclass
from datetime import date, datetime, time, timedelta, timezone
from enum import Enum
from functools import lru_cache
from typing import Any
from zoneinfo import ZoneInfo, ZoneInfoNotFoundError, available_timezones

from lifecoach.errors import ValidationFailedError

DOCUMENT_VERSION = 1
MAX_INTERVAL = 52
LAST_WEEKDAY = 6
MAX_MONTH_DAY = 31
_HHMM = re.compile(r"(?:[01]\d|2[0-3]):[0-5]\d", re.ASCII)
_NOT_PLACES = frozenset({"localtime", "Factory"})  # listed by tzdata but host-dependent or fake
_KEYS = frozenset(
    {"v", "frequency", "interval", "at", "timezone", "weekdays", "month_day", "starts_on"}
)


class Frequency(str, Enum):
    """The base repeat unit; biweekly is ``WEEKLY`` with ``interval=2``."""

    DAILY = "daily"
    WEEKLY = "weekly"
    MONTHLY = "monthly"


@lru_cache(maxsize=1)
def _known_zones() -> frozenset[str]:
    """Real place names only: excludes host-dependent keys like ``localtime`` or ``posix/...``."""
    return frozenset(available_timezones()) - _NOT_PLACES


def load_timezone(name: str) -> ZoneInfo:
    """The IANA zone called ``name``, or :class:`ValidationFailedError` if it is unknown."""
    try:
        if name not in _known_zones():
            raise ValueError(name)
        return ZoneInfo(name)
    except (ZoneInfoNotFoundError, ValueError, OSError):
        raise ValidationFailedError([f"Unknown timezone '{name[:64]}'."]) from None


def validate_timezone(name: str) -> str:
    """Return ``name`` if it is a known IANA timezone, else raise."""
    load_timezone(name)
    return name


@dataclass(frozen=True)
class Cadence:
    """A repeat rule; invalid combinations cannot be constructed."""

    frequency: Frequency
    at: time
    timezone: str
    starts_on: date
    interval: int = 1
    weekdays: tuple[int, ...] = ()
    month_day: int | None = None

    def __post_init__(self) -> None:
        """Sort the weekdays, then reject any combination with no well-defined occurrences."""
        object.__setattr__(self, "weekdays", tuple(sorted(self.weekdays)))
        problems = _problems(self)
        if problems:
            raise ValidationFailedError(problems)

    def to_document(self) -> dict[str, Any]:
        """The JSON document stored in ``reminders.cadence``."""
        return {
            "v": DOCUMENT_VERSION,
            "frequency": self.frequency.value,
            "interval": self.interval,
            "at": self.at.strftime("%H:%M"),
            "timezone": self.timezone,
            "weekdays": list(self.weekdays),
            "month_day": self.month_day,
            "starts_on": self.starts_on.isoformat(),
        }

    @classmethod
    def from_document(cls, document: Mapping[str, Any]) -> Cadence:
        """Parse a stored document strictly: unknown keys, wrong types or versions are rejected."""
        if not isinstance(document, Mapping) or set(document) != _KEYS:
            raise ValidationFailedError(["Cadence document has missing or unknown keys."])
        if type(document["v"]) is not int or document["v"] != DOCUMENT_VERSION:
            raise ValidationFailedError(["Unsupported cadence document version."])
        weekdays = document["weekdays"]
        if not isinstance(weekdays, list):
            raise ValidationFailedError(["weekdays must be a list."])
        return cls(
            frequency=_parse(Frequency, document["frequency"], "frequency"),
            at=_parse_time(document["at"]),
            timezone=_text(document["timezone"], "timezone"),
            starts_on=_parse_date(document["starts_on"]),
            interval=_int(document["interval"], "interval"),
            weekdays=tuple(_int(day, "weekdays") for day in weekdays),
            month_day=None
            if document["month_day"] is None
            else _int(document["month_day"], "month_day"),
        )


def _problems(cadence: Cadence) -> list[str]:  # noqa: C901
    problems: list[str] = []
    if not isinstance(cadence.frequency, Frequency):
        return ["frequency must be a Frequency."]
    ints = (
        cadence.interval,
        *cadence.weekdays,
        *([cadence.month_day] * (cadence.month_day is not None)),
    )
    if any(type(number) is not int for number in ints):
        return ["interval, weekdays and month_day must be integers."]
    if not 1 <= cadence.interval <= MAX_INTERVAL:
        problems.append(f"interval must be 1..{MAX_INTERVAL}.")
    if cadence.at.second or cadence.at.microsecond or cadence.at.tzinfo is not None:
        problems.append("at must be a plain HH:MM wall time.")
    try:
        load_timezone(cadence.timezone)
    except ValidationFailedError as error:
        problems.extend(error.issues)
    if cadence.frequency is Frequency.WEEKLY:
        days = cadence.weekdays
        if not days or len(set(days)) != len(days) or any(not 0 <= d <= LAST_WEEKDAY for d in days):
            problems.append("weekly needs unique weekdays 0 (Mon) to 6 (Sun).")
    elif cadence.weekdays:
        problems.append("weekdays only apply to a weekly cadence.")
    if cadence.frequency is Frequency.MONTHLY:
        if cadence.month_day is None or not 1 <= cadence.month_day <= MAX_MONTH_DAY:
            problems.append("monthly needs month_day 1..31.")
    elif cadence.month_day is not None:
        problems.append("month_day only applies to a monthly cadence.")
    return problems


def _parse(kind: Any, value: Any, field: str) -> Any:
    try:
        return kind(value)
    except ValueError:
        raise ValidationFailedError([f"Invalid {field}."]) from None


def _text(value: Any, field: str) -> str:
    if not isinstance(value, str):
        raise ValidationFailedError([f"{field} must be text."])
    return value


def _int(value: Any, field: str) -> int:
    if not isinstance(value, int) or isinstance(value, bool):
        raise ValidationFailedError([f"{field} must be an integer."])
    return value


def _parse_time(value: Any) -> time:
    try:
        return _hhmm(value)
    except ValueError:
        raise ValidationFailedError(["at must look like HH:MM."]) from None


def _hhmm(value: Any) -> time:
    text = _text(value, "at")
    if not _HHMM.fullmatch(text):
        raise ValueError(text)
    return time(int(text[:2]), int(text[3:]))


def _parse_date(value: Any) -> date:
    try:
        text = _text(value, "starts_on")
        parsed = date.fromisoformat(text)
        if parsed.isoformat() != text:
            raise ValueError(text)
        return parsed
    except ValueError:
        raise ValidationFailedError(["starts_on must be an ISO date."]) from None


def next_occurrence(cadence: Cadence, after: datetime) -> datetime:
    """The first occurrence strictly later than ``after``, as an aware UTC datetime."""
    if after.tzinfo is None or after.utcoffset() is None:
        raise ValidationFailedError(["after must include a timezone."])
    zone = load_timezone(cadence.timezone)
    try:
        local_day = after.astimezone(zone).date() - timedelta(days=1)
        for day in _matching_days(cadence, max(local_day, cadence.starts_on)):
            instant = _instant(day, cadence.at, zone)
            if instant > after:
                return instant
    except OverflowError:
        raise ValidationFailedError(["No later occurrence can be represented."]) from None
    raise AssertionError("unreachable: _matching_days is infinite")  # pragma: no cover


def _instant(day: date, at: time, zone: ZoneInfo) -> datetime:
    """UTC instant of ``day`` at wall time ``at``; ``fold=0`` gives the DST rules above."""
    return datetime.combine(day, at, tzinfo=zone).astimezone(timezone.utc)


def _matching_days(cadence: Cadence, start: date) -> Iterator[date]:
    """Local dates on or after ``start`` (and ``starts_on``) that the cadence selects, ascending."""
    if cadence.frequency is Frequency.DAILY:
        offset = (start - cadence.starts_on).days % cadence.interval
        day = start if offset == 0 else start + timedelta(days=cadence.interval - offset)
        while True:
            yield day
            day += timedelta(days=cadence.interval)
    elif cadence.frequency is Frequency.WEEKLY:
        yield from _weekly(cadence, start)
    else:
        yield from _monthly(cadence, start)


def _weekly(cadence: Cadence, start: date) -> Iterator[date]:
    anchor = cadence.starts_on - timedelta(days=cadence.starts_on.weekday())
    monday = start - timedelta(days=start.weekday())
    while True:
        if ((monday - anchor).days // 7) % cadence.interval == 0:
            for weekday in cadence.weekdays:
                day = monday + timedelta(days=weekday)
                if day >= start:
                    yield day
        monday += timedelta(days=7)


def _monthly(cadence: Cadence, start: date) -> Iterator[date]:
    assert cadence.month_day is not None  # noqa: S101  (validated in __post_init__)
    index = start.year * 12 + start.month - 1
    anchor = cadence.starts_on.year * 12 + cadence.starts_on.month - 1
    while True:
        if (index - anchor) % cadence.interval == 0:
            year, month = divmod(index, 12)
            month += 1
            day = date(year, month, min(cadence.month_day, calendar.monthrange(year, month)[1]))
            if day >= start:
                yield day
        index += 1
