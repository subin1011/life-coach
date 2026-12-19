"""Storage contract. Implement this for Postgres without touching business logic."""

from __future__ import annotations

import re
from abc import ABC, abstractmethod
from collections.abc import Callable
from dataclasses import dataclass
from datetime import datetime, timedelta, timezone
from typing import Any

from lifecoach.errors import ConflictError, NotFoundError, ValidationFailedError
from lifecoach.models import CheckIn, Goal, GoalState, GoalStatus

_SAFE_USER_ID = re.compile(r"[A-Za-z0-9][A-Za-z0-9_-]{0,127}")


def validate_user_id(user_id: str) -> str:
    """Return ``user_id`` if it is safe to use in a path or key, else raise.

    Raises :class:`ValidationFailedError` for anything that is not 1-128 letters, digits,
    ``_`` or ``-`` (so it can never escape its folder).
    """
    if not _SAFE_USER_ID.fullmatch(user_id):
        raise ValidationFailedError(["user_id must be 1-128 letters, digits, '_' or '-'."])
    return user_id


def utc_now() -> datetime:
    """Current time as an aware UTC datetime (the default repository clock)."""
    return datetime.now(timezone.utc)


def next_version(previous: datetime | None, now: datetime) -> datetime:
    """Version token for a write made at ``now`` over a row last written at ``previous``.

    Strictly greater than ``previous`` even when the clock is coarse or frozen, so two writes can
    never share a token and a stale writer is always detectable. Microsecond resolution is what
    both PostgreSQL and ISO-8601 round-trip.
    """
    if previous is None or now > previous:
        return now
    return previous + timedelta(microseconds=1)


def check_version(
    goal_id: str, *, exists: bool, stored: datetime | None, expected: datetime | None
) -> None:
    """Enforce the optimistic-concurrency contract of :meth:`Repository.save_goal`.

    ``expected`` is the ``updated_at`` the caller last read (``None`` when creating). Raises
    :class:`NotFoundError` when updating a goal that does not exist and :class:`ConflictError`
    when the stored version differs (a stale update, or creating an id that is taken).
    """
    if not exists:
        if expected is not None:
            raise NotFoundError(f"No goal with id '{goal_id}'")
        return
    if stored != expected:
        raise ConflictError(f"Goal '{goal_id}' was changed or already exists; reload and retry.")


@dataclass(frozen=True)
class GoalQuery:
    """Filters and keyset position for :meth:`Repository.query_goals`.

    ``after`` is the id of the last goal of the previous page (``None`` for the first page).
    Archived goals are left out unless ``include_archived`` is true.
    """

    status: GoalStatus | None = None
    domain: str | None = None
    include_archived: bool = False
    after: str | None = None
    limit: int = 50

    def matches(self, goal: Goal) -> bool:
        """Whether ``goal`` passes the filters (the keyset position is applied separately)."""
        return (
            goal.state is not GoalState.DRAFT
            and (self.include_archived or goal.state is not GoalState.ARCHIVED)
            and self.status in (None, goal.status)
            and self.domain in (None, goal.domain)
        )


@dataclass(frozen=True)
class GoalPage:
    """One page of goals in id order; ``more`` says whether a later page exists."""

    items: tuple[Goal, ...]
    more: bool


def page_of(ordered: list[Goal], limit: int) -> GoalPage:
    """Cut ``ordered`` (fetched with one extra row, ``limit + 1``) down to a page."""
    return GoalPage(items=tuple(ordered[:limit]), more=len(ordered) > limit)


@dataclass(frozen=True)
class Attempt:
    """Context for an idempotent operation.

    ``ref`` is an id the caller reserved with the key (for example the id of the goal to create),
    so a retry after a crash reuses it. ``resumed`` is true when an earlier attempt with this key
    started but may not have finished (file store only): the operation must then check what it
    already wrote before writing again.
    """

    ref: str | None = None
    resumed: bool = False


IdempotentOperation = Callable[["Repository", Attempt], dict[str, Any]]


@dataclass(frozen=True)
class DataExport:
    """Everything a store holds for one user, as one consistent snapshot.

    ``goals`` includes archived goals. ``drafts`` are the file store's unfinished goals as stored
    documents (they hold user text but are not yet valid goals); the cloud store has none.
    """

    goals: tuple[Goal, ...]
    check_ins: tuple[CheckIn, ...]
    drafts: tuple[dict[str, Any], ...] = ()


@dataclass(frozen=True)
class DeletionReport:
    """What :meth:`Repository.delete_all_data` removed (counts only, never content)."""

    goals: int
    check_ins: int
    drafts: int = 0


class Repository(ABC):
    """Persistence port, scoped to one user.

    Each store stamps its own provenance: a goal read back reports the ``source`` of the store
    it lives in, and ``updated_at`` is the store-assigned version token.
    """

    @abstractmethod
    def save_goal(self, goal: Goal) -> Goal:
        """Create or update a goal and return it as stored (new ``updated_at``, own ``source``).

        ``goal.updated_at`` is the version the caller last read, or ``None`` to create. Raises
        :class:`NotFoundError` when it names a goal that does not exist and
        :class:`ConflictError` when the stored version differs (stale update, id already taken).
        """

    @abstractmethod
    def list_goals(self) -> list[Goal]:
        """All goals, oldest first (creation order; ULID ids sort by creation time)."""

    @abstractmethod
    def add_check_in(self, check_in: CheckIn) -> None:
        """Append a check-in. Raises :class:`NotFoundError` when the goal does not exist.

        The local store also raises :class:`GoalNotFormattedError` for a draft; the service layer
        gates on state for every store.
        """

    @abstractmethod
    def list_check_ins(self, goal_id: str | None = None) -> list[CheckIn]:
        """Check-ins in chronological order, optionally for one goal."""

    @abstractmethod
    def get_goal(self, goal_id: str) -> Goal | None:
        """One goal by id, or ``None`` when it does not exist for this user."""

    def is_draft(self, goal_id: str) -> bool:
        """Whether ``goal_id`` is a draft that ``get_goal`` hides (default: none are)."""
        return False

    @abstractmethod
    def query_goals(self, query: GoalQuery) -> GoalPage:
        """A page of goals matching ``query``, ordered by id (code-point order), after the cursor.

        Filters are applied by the store, not after loading everything. Ids sort by creation time
        for ULIDs, so a goal created between two page requests appears on a later page only when
        its id sorts after the cursor; legacy ids that sort before it are not revisited.
        """

    @abstractmethod
    def export_data(self) -> DataExport:
        """All of the user's data (archived goals and check-ins included) in one snapshot."""

    @abstractmethod
    def delete_all_data(self) -> DeletionReport:
        """Permanently erase everything the store holds for this user, backups included.

        Irreversible. Other users' data is never touched. Safe to repeat: erasing an empty store
        reports zero counts. Returns what was removed, as counts.
        """

    @abstractmethod
    def run_idempotent(
        self,
        tool: str,
        key: str,
        fingerprint: str,
        operation: IdempotentOperation,
        ref: str | None = None,
    ) -> dict[str, Any]:
        """Run ``operation`` at most once per ``(tool, key)`` and return its JSON response.

        A repeat with the same ``fingerprint`` returns the stored response and writes nothing; a
        different fingerprint raises :class:`ConflictError`. ``operation`` receives a repository
        for the unit of work and an :class:`Attempt`. If it raises, the key is not consumed.
        Stores differ in atomicity: PostgreSQL commits the operation's writes and the key
        together; the file store reserves the key first, so a crash is retry-safe, but it is
        single-process and unlocked.
        """
