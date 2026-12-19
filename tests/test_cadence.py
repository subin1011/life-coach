"""Cadence validation, documents and the next-occurrence engine (synthetic data, pure)."""

from __future__ import annotations

from datetime import date, datetime, time, timedelta, timezone
from typing import Any
from zoneinfo import ZoneInfo

import pytest

from lifecoach.errors import ValidationFailedError
from lifecoach.reminders import Cadence, Frequency, next_occurrence, validate_timezone

UTC = timezone.utc


def utc(*args: int) -> datetime:
    return datetime(*args, tzinfo=UTC)


def make(frequency: Frequency = Frequency.DAILY, **overrides: Any) -> Cadence:
    fields: dict[str, Any] = {
        "frequency": frequency,
        "at": time(9, 0),
        "timezone": "UTC",
        "starts_on": date(2026, 1, 5),  # a Monday
    }
    fields.update(overrides)
    return Cadence(**fields)


def local(cadence: Cadence, moment: datetime) -> datetime:
    return moment.astimezone(ZoneInfo(cadence.timezone))


def test_daily_fires_every_day_and_is_strictly_after() -> None:
    cadence = make()
    assert next_occurrence(cadence, utc(2026, 3, 1, 8, 59)) == utc(2026, 3, 1, 9)
    assert next_occurrence(cadence, utc(2026, 3, 1, 9)) == utc(2026, 3, 2, 9)


def test_before_starts_on_returns_the_first_occurrence() -> None:
    assert next_occurrence(make(), utc(2025, 6, 1)) == utc(2026, 1, 5, 9)


@pytest.mark.parametrize(
    ("after", "expected"),
    [
        (utc(2026, 1, 5, 10), utc(2026, 1, 8, 9)),
        (utc(2026, 1, 7, 10), utc(2026, 1, 8, 9)),
        (utc(2026, 1, 8, 10), utc(2026, 1, 11, 9)),
        (utc(2026, 1, 9, 10), utc(2026, 1, 11, 9)),
    ],
)
def test_every_third_day_counts_from_starts_on(after: datetime, expected: datetime) -> None:
    assert next_occurrence(make(interval=3), after) == expected


def test_weekly_multiple_weekdays_are_sorted_and_visited_in_order() -> None:
    cadence = make(Frequency.WEEKLY, weekdays=(4, 0, 2))
    assert cadence.weekdays == (0, 2, 4)
    assert next_occurrence(cadence, utc(2026, 1, 5, 9)) == utc(2026, 1, 7, 9)
    assert next_occurrence(cadence, utc(2026, 1, 9, 9)) == utc(2026, 1, 12, 9)


def test_biweekly_is_anchored_on_the_week_of_starts_on() -> None:
    cadence = make(Frequency.WEEKLY, interval=2, weekdays=(2,), starts_on=date(2026, 1, 7))
    assert next_occurrence(cadence, utc(2026, 1, 7, 9)) == utc(2026, 1, 21, 9)
    assert next_occurrence(cadence, utc(2026, 1, 8)) == utc(2026, 1, 21, 9)
    assert next_occurrence(cadence, utc(2025, 12, 1)) == utc(2026, 1, 7, 9)


@pytest.mark.parametrize(
    ("after", "expected"),
    [
        (utc(2026, 1, 1), utc(2026, 1, 31, 9)),
        (utc(2026, 1, 31, 9), utc(2026, 2, 28, 9)),
        (utc(2028, 1, 31, 9), utc(2028, 2, 29, 9)),
        (utc(2026, 2, 28, 9), utc(2026, 3, 31, 9)),
    ],
)
def test_month_day_31_clamps_to_the_last_day(after: datetime, expected: datetime) -> None:
    assert next_occurrence(make(Frequency.MONTHLY, month_day=31), after) == expected


def test_monthly_interval_two_counts_months_from_starts_on_across_years() -> None:
    cadence = make(Frequency.MONTHLY, interval=2, month_day=10, starts_on=date(2026, 1, 20))
    assert next_occurrence(cadence, utc(2026, 1, 11)) == utc(2026, 3, 10, 9)
    assert next_occurrence(cadence, utc(2026, 11, 11)) == utc(2027, 1, 10, 9)


def test_monthly_skips_a_matching_month_whose_day_is_already_past() -> None:
    cadence = make(Frequency.MONTHLY, month_day=3)
    assert next_occurrence(cadence, utc(2026, 5, 3, 9)) == utc(2026, 6, 3, 9)


def test_a_zone_without_dst_keeps_its_offset() -> None:
    cadence = make(timezone="Asia/Kolkata")
    assert next_occurrence(cadence, utc(2026, 6, 1, 0)) == utc(2026, 6, 1, 3, 30)


def test_wall_clock_time_survives_a_dst_change() -> None:
    cadence = make(timezone="America/New_York")
    winter = next_occurrence(cadence, utc(2026, 3, 7, 15))  # EST: 9:00 = 14:00 UTC
    summer = next_occurrence(cadence, utc(2026, 3, 8, 15))  # EDT: 9:00 = 13:00 UTC
    assert (winter, summer) == (utc(2026, 3, 8, 13), utc(2026, 3, 9, 13))
    assert local(cadence, summer).hour == 9


def test_a_wall_time_inside_the_spring_forward_gap_fires_just_after_it() -> None:
    cadence = make(at=time(2, 30), timezone="America/New_York")
    fired = next_occurrence(cadence, utc(2026, 3, 8, 0))
    assert fired == utc(2026, 3, 8, 7, 30)
    assert local(cadence, fired).strftime("%H:%M") == "03:30"


def test_an_ambiguous_wall_time_fires_once_at_its_first_occurrence() -> None:
    cadence = make(at=time(1, 30), timezone="America/New_York")
    first = next_occurrence(cadence, utc(2026, 11, 1, 0))
    assert first == utc(2026, 11, 1, 5, 30)  # EDT, the first 01:30
    assert next_occurrence(cadence, first) == utc(2026, 11, 2, 6, 30)  # not the second 01:30


def test_half_hour_dst_zone() -> None:
    cadence = make(at=time(12, 0), timezone="Australia/Lord_Howe")
    summer = next_occurrence(cadence, utc(2026, 4, 1))
    winter = next_occurrence(cadence, utc(2026, 4, 6))
    assert summer == utc(2026, 4, 1, 1, 0)  # +11:00 until the April change
    assert winter == utc(2026, 4, 6, 1, 30)  # +10:30 afterwards


def test_moving_timezone_changes_the_utc_instant() -> None:
    after = utc(2026, 6, 1)
    assert next_occurrence(make(timezone="Europe/London"), after) == utc(2026, 6, 1, 8)
    assert next_occurrence(make(timezone="Asia/Tokyo"), after) == utc(2026, 6, 2, 0)
    assert next_occurrence(make(timezone="Asia/Tokyo"), utc(2026, 5, 31, 23)) == utc(2026, 6, 1, 0)


def test_after_in_another_offset_is_normalised() -> None:
    plus_five = datetime(2026, 3, 1, 14, 0, tzinfo=timezone(timedelta(hours=5)))  # 09:00 UTC
    assert next_occurrence(make(), plus_five) == utc(2026, 3, 2, 9)


def test_a_naive_after_is_rejected() -> None:
    with pytest.raises(ValidationFailedError, match="timezone"):
        next_occurrence(make(), datetime(2026, 1, 1))


@pytest.mark.parametrize(
    "cadence",
    [
        make(timezone="America/New_York"),
        make(Frequency.WEEKLY, weekdays=(0, 6), interval=2, timezone="Asia/Kolkata"),
        make(Frequency.MONTHLY, month_day=31, interval=3, timezone="Europe/London"),
    ],
)
def test_occurrences_are_strictly_increasing_over_a_long_run(cadence: Cadence) -> None:
    moment = utc(2026, 1, 1)
    for _ in range(400):
        following = next_occurrence(cadence, moment)
        assert following > moment
        moment = following


@pytest.mark.parametrize(
    "cadence",
    [
        make(timezone="America/New_York"),
        make(Frequency.WEEKLY, weekdays=(1, 3), interval=2),
        make(Frequency.MONTHLY, month_day=15, at=time(23, 45)),
    ],
)
def test_the_document_round_trips(cadence: Cadence) -> None:
    document = cadence.to_document()
    assert document["v"] == 1
    assert Cadence.from_document(document) == cadence


def valid_document() -> dict[str, Any]:
    return make(Frequency.WEEKLY, weekdays=(1,)).to_document()


@pytest.mark.parametrize(
    "change",
    [
        {"extra": 1},
        {"v": 2},
        {"v": True},
        {"frequency": "yearly"},
        {"interval": True},
        {"interval": "2"},
        {"interval": 0},
        {"interval": 53},
        {"at": "9:00"},
        {"at": "25:00"},
        {"at": "ab:cd"},
        {"at": 900},
        {"timezone": "Mars/Base"},
        {"timezone": "../etc/passwd"},
        {"timezone": ""},
        {"timezone": 5},
        {"weekdays": "1"},
        {"weekdays": []},
        {"weekdays": [1, 1]},
        {"weekdays": [7]},
        {"weekdays": [1.5]},
        {"month_day": 5},
        {"starts_on": "tomorrow"},
        {"starts_on": 20260105},
    ],
)
def test_invalid_documents_are_rejected(change: dict[str, Any]) -> None:
    document = {**valid_document(), **change}
    with pytest.raises(ValidationFailedError):
        Cadence.from_document(document)


def test_a_document_missing_a_key_or_not_a_mapping_is_rejected() -> None:
    document = valid_document()
    del document["at"]
    with pytest.raises(ValidationFailedError):
        Cadence.from_document(document)
    with pytest.raises(ValidationFailedError):
        Cadence.from_document([])  # type: ignore[arg-type]


@pytest.mark.parametrize(
    "overrides",
    [
        {"weekdays": (1,)},  # daily with weekdays
        {"month_day": 3},  # daily with month_day
        {"at": time(9, 0, 30)},
        {"at": time(9, 0, tzinfo=UTC)},
        {"at": time(9, 0, 0, 5)},
    ],
)
def test_invalid_combinations_cannot_be_constructed(overrides: dict[str, Any]) -> None:
    with pytest.raises(ValidationFailedError):
        make(**overrides)


@pytest.mark.parametrize(
    "overrides",
    [{"month_day": None}, {"month_day": 0}, {"month_day": 32}, {"weekdays": (1,)}],
)
def test_monthly_needs_a_valid_month_day_and_no_weekdays(overrides: dict[str, Any]) -> None:
    with pytest.raises(ValidationFailedError):
        make(Frequency.MONTHLY, **{"month_day": 5, **overrides})


def test_validate_timezone() -> None:
    assert validate_timezone("Asia/Kolkata") == "Asia/Kolkata"
    with pytest.raises(ValidationFailedError, match="Unknown timezone"):
        validate_timezone("Nowhere/Land")


@pytest.mark.parametrize(
    "change",
    [
        {"at": "+9:00"},
        {"at": " 9:00"},
        {"at": "٠٩:00"},
        {"at": "09:60"},
        {"starts_on": "20260105"},
        {"v": 1.0},
    ],
)
def test_lax_but_parseable_forms_are_rejected_so_documents_round_trip(
    change: dict[str, Any],
) -> None:
    with pytest.raises(ValidationFailedError):
        Cadence.from_document({**valid_document(), **change})


@pytest.mark.parametrize(
    "overrides",
    [{"interval": True}, {"frequency": "weekly"}, {"interval": 1.0}],
)
def test_wrong_field_types_cannot_be_constructed(overrides: dict[str, Any]) -> None:
    with pytest.raises(ValidationFailedError):
        make(**overrides)


def test_wrong_weekday_and_month_day_types_cannot_be_constructed() -> None:
    with pytest.raises(ValidationFailedError):
        make(Frequency.WEEKLY, weekdays=(True,))
    with pytest.raises(ValidationFailedError):
        make(Frequency.MONTHLY, month_day=True)


@pytest.mark.parametrize(
    "name", ["localtime", "Factory", "posixrules", "posix/Europe/London", "right/UTC"]
)
def test_host_dependent_timezone_names_are_rejected(name: str) -> None:
    with pytest.raises(ValidationFailedError):
        validate_timezone(name)


@pytest.mark.parametrize("name", ["Pacific/Apia", "Africa/Casablanca", "Pacific/Kiritimati"])
def test_unusual_zones_stay_strictly_increasing(name: str) -> None:
    cadence = make(at=time(0, 30), timezone=name)
    moment = utc(2011, 12, 20)
    for _ in range(400):
        following = next_occurrence(cadence, moment)
        assert following > moment
        moment = following


def test_the_end_of_representable_time_is_a_validation_error() -> None:
    with pytest.raises(ValidationFailedError, match="represented"):
        next_occurrence(make(), datetime(9999, 12, 31, 23, 59, tzinfo=UTC))
