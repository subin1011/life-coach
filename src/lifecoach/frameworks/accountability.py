"""Accountability rules: where a person stands on weekly check-ins, and what to say about it.

Pure and deterministic: dates come in as arguments and the wording is fixed text written here,
never anything the person typed. Weeks are ISO-style Monday-based weeks, the same ones the streak
uses (:mod:`lifecoach.frameworks.progress`), so the status and the streak always agree.

Status rules, with ``gap`` = whole weeks between the last check-in's week and this week:

* ``NEW``: no check-in yet.
* ``ON_TRACK``: a check-in this week (or dated later, which counts as this week).
* ``DUE``: last check-in was last week; this week is still open, so the streak is at risk.
* ``MISSED``: one full week was skipped (``gap == MISSED_GAP``). Never miss twice.
* ``LAPSED``: two or more full weeks were skipped (``gap >= 3``).
"""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from datetime import date
from enum import Enum

from lifecoach.frameworks.progress import streak_weeks, week_index

MISSED_GAP = 2  # weeks between check-ins: one full week skipped


class AccountabilityStatus(str, Enum):
    """Where the person stands on weekly check-ins."""

    NEW = "new"
    ON_TRACK = "on_track"
    DUE = "due"
    MISSED = "missed"
    LAPSED = "lapsed"


MESSAGES: dict[AccountabilityStatus, str] = {
    AccountabilityStatus.NEW: "No check-in yet. One short check-in starts the streak.",
    AccountabilityStatus.ON_TRACK: "Checked in this week. Keep the streak going.",
    AccountabilityStatus.DUE: (
        "No check-in yet this week. One short check-in keeps the streak alive."
    ),
    AccountabilityStatus.MISSED: (
        "You missed last week. Never miss twice: check in today, even with a small step."
    ),
    AccountabilityStatus.LAPSED: (
        "It has been more than a week. Shrink the target rather than push harder, "
        "and restart with one small check-in."
    ),
}


@dataclass(frozen=True)
class Accountability:
    """The assessment: status, streak, and how long since the last check-in."""

    status: AccountabilityStatus
    streak_weeks: int
    last_check_in_on: date | None
    weeks_since_check_in: int | None


def assess(check_in_dates: Iterable[date], today: date) -> Accountability:
    """Classify the check-in history as of ``today``."""
    dates = list(check_in_dates)
    streak = streak_weeks(dates, today)
    if not dates:
        return Accountability(AccountabilityStatus.NEW, 0, None, None)
    last = max(dates)
    gap = week_index(today) - week_index(last)
    if gap <= 0:
        status = AccountabilityStatus.ON_TRACK
    elif gap == 1:
        status = AccountabilityStatus.DUE
    elif gap == MISSED_GAP:
        status = AccountabilityStatus.MISSED
    else:
        status = AccountabilityStatus.LAPSED
    return Accountability(status, streak, last, max(gap, 0))


def message_for(status: AccountabilityStatus) -> str:
    """The fixed, server-written guidance for a status."""
    return MESSAGES[status]
