"""LocalGoalStore: the file-backed repository for the local (stdio, CLI) store.

Layout under ``<root>/users/<user_id>/`` (git-ignored user data, owner-only permissions):

* ``goals.json``: a list of goal documents. A formatted or archived goal is a ``goal.v1``
  document; an unfinished goal is a ``draft.v1`` document (``docs/LOCAL_GOAL_FILE.md``).
* ``checkins.json``: the check-ins.
* ``idempotency.json``: one record per idempotency key (fingerprint, reserved ref, response).
* ``<name>.bak.1`` .. ``<name>.bak.3``: the previous contents, newest first.
* ``.lock``: held while a write is in progress.

Guarantees:

* **Atomic**: a file is written to a temporary file in the same folder, flushed to disk and
  renamed over the old one, so a crash leaves the old or the new contents, never half of each.
* **Locked**: every write is one read-modify-write under an inter-process lock, so two processes
  (CLI and stdio server) cannot lose each other's updates. Reads take no lock.
* **Backed up**: each write first keeps the contents it replaces.
* **Never overwrites what it cannot read**: a corrupt file fails the call and is left alone,
  with the backups beside it for recovery.
"""

from __future__ import annotations

import json
import os
import shutil
import tempfile
import threading
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import replace
from datetime import date, datetime
from pathlib import Path
from typing import Any, TypeVar

from filelock import FileLock, Timeout

from lifecoach.errors import (
    CoachError,
    ConflictError,
    GoalNotFormattedError,
    NotFoundError,
    ValidationFailedError,
)
from lifecoach.localfile import DRAFT_CONTENT_FIELDS, DraftGoal, validate_draft_goal
from lifecoach.models import CheckIn, Goal, GoalSource, GoalState
from lifecoach.storage.base import (
    Attempt,
    DataExport,
    DeletionReport,
    GoalPage,
    GoalQuery,
    IdempotentOperation,
    Repository,
    check_version,
    next_version,
    page_of,
    utc_now,
    validate_user_id,
)

LOCAL_USER_ID = "local"
GOALS_FILE = "goals.json"
CHECKINS_FILE = "checkins.json"
IDEMPOTENCY_FILE = "idempotency.json"
REMINDERS_FILE = "reminders.json"
_SHARED_FILES = frozenset({REMINDERS_FILE})
BACKUPS_KEPT = 3
LOCK_TIMEOUT_SECONDS = 10.0

GoalDocument = Goal | DraftGoal
_D = TypeVar("_D", Goal, DraftGoal)


class LocalGoalStore(Repository):
    """Stores one user's goals, drafts and check-ins as files; see the module docstring."""

    def __init__(
        self,
        root: Path,
        user_id: str = LOCAL_USER_ID,
        clock: Callable[[], datetime] = utc_now,
        lock_timeout: float = LOCK_TIMEOUT_SECONDS,
    ) -> None:
        """Create the store for one user under ``root``.

        ``clock`` stamps version tokens; ``lock_timeout`` is how long a write waits for another
        process. Raises :class:`ValidationFailedError` when ``user_id`` could escape its folder.
        """
        validate_user_id(user_id)
        self._dir = root / "users" / user_id
        self._clock = clock
        self._lock_timeout = lock_timeout
        self._idempotent_lock = threading.RLock()

    # -- Repository port -------------------------------------------------------------------

    def save_goal(self, goal: Goal) -> Goal:
        """Create or update a goal; see :meth:`Repository.save_goal` for the version contract.

        Saving over a draft with the same id replaces it (the formatter promoting a draft).
        """
        with self._locked():
            return self._save(goal)

    def list_goals(self) -> list[Goal]:
        """All complete goals in insertion order; incomplete drafts are not included."""
        return [d for d in self._documents() if isinstance(d, Goal)]

    def get_goal(self, goal_id: str) -> Goal | None:
        """One complete goal by id, or ``None`` (a draft or a miss)."""
        return next((g for g in self.list_goals() if g.id == goal_id), None)

    def is_draft(self, goal_id: str) -> bool:
        """Whether ``goal_id`` is stored in the ``draft`` state (complete or not)."""
        found = self.get(goal_id)
        return found is not None and found.state is GoalState.DRAFT

    def query_goals(self, query: GoalQuery) -> GoalPage:
        """Filter, sort by id (the file is in insertion order) and cut one page."""
        found = sorted((g for g in self.list_goals() if query.matches(g)), key=lambda g: g.id)
        if query.after is not None:
            found = [g for g in found if g.id > query.after]
        return page_of(found, query.limit)

    def run_idempotent(
        self,
        tool: str,
        key: str,
        fingerprint: str,
        operation: IdempotentOperation,
        ref: str | None = None,
    ) -> dict[str, Any]:
        """Reserve the key, run ``operation``, then store its response (in that order).

        Each step is its own locked write; the operation runs outside the file lock because it
        takes it itself. The whole sequence is serialized per store object by an in-process lock
        (separate from the file lock, so no deadlock), so a retry arriving while the first call is
        in flight waits for it and replays its response. Racing *processes* are only guarded
        within the reservation step. A crash after the reservation leaves a record without a
        response; the next call with the same key and fingerprint resumes with the reserved
        ``ref`` and ``Attempt.resumed``. A failed operation (a :class:`CoachError`) releases the
        reservation.
        """
        with self._idempotent_lock:
            return self._run_idempotent(tool, key, fingerprint, operation, ref)

    def _run_idempotent(
        self,
        tool: str,
        key: str,
        fingerprint: str,
        operation: IdempotentOperation,
        ref: str | None,
    ) -> dict[str, Any]:
        record = self._key_record(tool, key)
        if record is None:
            record = {
                "created_at": self._clock().isoformat(),
                "tool": tool,
                "key": key,
                "fingerprint": fingerprint,
                "ref": ref,
            }
            self._save_key_record(record)
            attempt = Attempt(ref=ref)
        else:
            if record["fingerprint"] != fingerprint:
                raise ConflictError("Idempotency key reused with different arguments.")
            if record.get("response") is not None:
                stored: dict[str, Any] = record["response"]
                return stored
            attempt = Attempt(ref=record.get("ref"), resumed=True)
        try:
            response = operation(self, attempt)
        except CoachError:
            self._drop_key_record(tool, key)
            raise
        self._save_key_record({**record, "response": response})
        return response

    def add_check_in(self, check_in: CheckIn) -> None:
        """Append a check-in.

        Raises :class:`NotFoundError` when the goal does not exist and
        :class:`GoalNotFormattedError` when it is still a draft.
        """
        with self._locked():
            found = self.get(check_in.goal_id)
            if found is None:
                raise NotFoundError(f"No goal with id '{check_in.goal_id}'")
            if found.state is GoalState.DRAFT:
                raise GoalNotFormattedError(f"Goal '{check_in.goal_id}' is still a draft.")
            rows = self._read_rows(CHECKINS_FILE)
            rows.append(check_in.to_dict())
            self._write(CHECKINS_FILE, rows)

    def list_check_ins(self, goal_id: str | None = None) -> list[CheckIn]:
        """Check-ins sorted by date, optionally filtered by goal."""
        items = [CheckIn.from_dict(raw) for raw in self._read_rows(CHECKINS_FILE)]
        if goal_id is not None:
            items = [c for c in items if c.goal_id == goal_id]
        return sorted(items, key=lambda c: c.on)

    def export_data(self) -> DataExport:
        """Goals, incomplete drafts and check-ins, read under the lock for a consistent snapshot."""
        with self._locked():
            documents = self._documents()
            check_ins = tuple(
                sorted((CheckIn.from_dict(r) for r in self._read_rows(CHECKINS_FILE)), key=_on)
            )
        return DataExport(
            goals=tuple(d for d in documents if isinstance(d, Goal)),
            check_ins=check_ins,
            drafts=tuple(d.to_dict() for d in documents if isinstance(d, DraftGoal)),
        )

    def delete_all_data(self) -> DeletionReport:
        """Remove everything in the user's folder, backups and leftovers included.

        Counts come from the files; an unreadable (corrupt) file is still deleted, since erasure
        must not depend on the data being valid, and counts as zero. Only the empty ``.lock`` file
        (no content) stays: removing it while another process waits on it would let two writers
        in at once.
        """
        with self._locked():
            report = self._count_for_report()
            for entry in self._dir.iterdir():
                if entry.name == ".lock":
                    continue
                if entry.is_dir() and not entry.is_symlink():
                    shutil.rmtree(entry)
                else:
                    entry.unlink(missing_ok=True)
        return report

    def _count_for_report(self) -> DeletionReport:
        """Counts per file; a file that cannot be read counts as zero but is still deleted."""
        try:
            documents = self._documents()
        except ValidationFailedError:
            documents = []
        try:
            check_ins = len(self._read_rows(CHECKINS_FILE))
        except ValidationFailedError:
            check_ins = 0
        drafts = sum(1 for d in documents if isinstance(d, DraftGoal))
        return DeletionReport(goals=len(documents) - drafts, check_ins=check_ins, drafts=drafts)

    def _key_record(self, tool: str, key: str) -> dict[str, Any] | None:
        return next((r for r in self._read_rows(IDEMPOTENCY_FILE) if _is_key(r, tool, key)), None)

    def _drop_key_record(self, tool: str, key: str) -> None:
        with self._locked():
            rows = [r for r in self._read_rows(IDEMPOTENCY_FILE) if not _is_key(r, tool, key)]
            self._write(IDEMPOTENCY_FILE, rows)

    def _save_key_record(self, record: dict[str, Any]) -> None:
        """Insert or replace the record for its ``(tool, key)``.

        ``created_at`` comes from the reservation; a legacy record without one is stamped now.
        """
        stamped = {"created_at": self._clock().isoformat(), **record}
        with self._locked():
            rows = [
                r
                for r in self._read_rows(IDEMPOTENCY_FILE)
                if not _is_key(r, stamped["tool"], stamped["key"])
            ]
            self._write(IDEMPOTENCY_FILE, [*rows, stamped])

    # -- drafts ----------------------------------------------------------------------------

    def save_draft(self, draft: DraftGoal) -> DraftGoal:
        """Create or update a draft with the same version contract as :meth:`save_goal`.

        Raises :class:`ConflictError` when the id already belongs to a formatted goal: a goal
        never goes back to being a draft.
        """
        with self._locked():
            documents = {d.id: d for d in self._documents()}
            stored = documents.get(draft.id)
            if _is_formatted(stored):
                raise ConflictError(
                    f"Goal '{draft.id}' is already formatted and cannot be a draft."
                )
            saved = self._stamp(draft, stored, draft.updated_at)
            documents[draft.id] = saved
            self._write(GOALS_FILE, [d.to_dict() for d in documents.values()])
            return saved

    def list_drafts(self) -> list[GoalDocument]:
        """Every goal whose state is ``draft``, in insertion order.

        An incomplete one is a :class:`DraftGoal`; a complete one that is still in the ``draft``
        state reads back as a :class:`Goal`. Test ``state``, not the type.
        """
        return [d for d in self._documents() if d.state is GoalState.DRAFT]

    def get(self, goal_id: str) -> Goal | DraftGoal | None:
        """The goal or draft with this id, or ``None``. Lets callers tell a draft from a miss."""
        return next((d for d in self._documents() if d.id == goal_id), None)

    # -- shared file mechanics (used by the local reminder store) -----------------------------

    @contextmanager
    def file_lock(self) -> Iterator[None]:
        """Hold the store's write lock. Not reentrant: do not call a locked method inside it."""
        with self._locked():
            yield

    def read_file_rows(self, name: str) -> list[dict[str, Any]]:
        """Rows of a companion file (``reminders.json`` only); no lock is taken."""
        return self._read_rows(_shared_name(name))

    def write_file_rows(self, name: str, rows: list[dict[str, Any]]) -> None:
        """Atomically replace a companion file with a backup; the caller holds :meth:`file_lock`."""
        self._write(_shared_name(name), rows)

    # -- internals -------------------------------------------------------------------------

    def _save(self, goal: Goal) -> Goal:
        documents = {d.id: d for d in self._documents()}
        stored = documents.get(goal.id)
        saved = self._stamp(goal, stored, goal.updated_at)
        documents[goal.id] = saved
        self._write(GOALS_FILE, [d.to_dict() for d in documents.values()])
        return saved

    def _stamp(self, doc: _D, stored: GoalDocument | None, expected: datetime | None) -> _D:
        previous = stored.updated_at if stored else None
        check_version(doc.id, exists=stored is not None, stored=previous, expected=expected)
        return replace(
            doc, source=GoalSource.LOCAL, updated_at=next_version(previous, self._clock())
        )

    def _documents(self) -> list[GoalDocument]:
        return [_parse(raw) for raw in self._read_rows(GOALS_FILE)]

    def _read_rows(self, name: str) -> list[dict[str, Any]]:
        path = self._dir / name
        if not path.exists():
            return []
        try:
            data = json.loads(path.read_text(encoding="utf-8"))
        except (json.JSONDecodeError, UnicodeDecodeError):
            data = None
        if not isinstance(data, list) or not all(isinstance(row, dict) for row in data):
            raise ValidationFailedError(
                [
                    f"{name} is not a valid local store file; it was left untouched. "
                    f"Backups, if any, are next to it as {name}.bak.1 to {name}.bak.{BACKUPS_KEPT}."
                ]
            )
        return data

    @contextmanager
    def _locked(self) -> Iterator[None]:
        self._ensure_dir()
        lock = FileLock(self._dir / ".lock", timeout=self._lock_timeout, mode=0o600)
        try:
            with lock:
                yield
        except Timeout as error:
            raise ConflictError("The local store is busy; try again in a moment.") from error

    def _ensure_dir(self) -> None:
        self._dir.mkdir(mode=0o700, parents=True, exist_ok=True)
        self._dir.chmod(0o700)  # also tightens a folder an older version created world-readable

    def _write(self, name: str, rows: list[dict[str, Any]]) -> None:
        """Replace the file atomically, then keep what it held as a backup. Caller holds the lock.

        The previous contents are copied aside first and only rotated into the backups once the
        new file is in place, so a failed write never pushes a good backup out.
        """
        target = self._dir / name
        fd, tmp_name = tempfile.mkstemp(dir=self._dir, prefix=f".{name}.", suffix=".tmp")
        tmp = Path(tmp_name)
        keep = self._dir / f".{name}.prev.tmp"
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                handle.write(json.dumps(rows, indent=2))
                handle.flush()
                os.fsync(handle.fileno())
            had_previous = target.exists()
            if had_previous:
                shutil.copy2(target, keep)
            tmp.replace(target)
            if had_previous:
                self._rotate_backups(target, keep)
        finally:
            tmp.unlink(missing_ok=True)
            keep.unlink(missing_ok=True)

    @staticmethod
    def _rotate_backups(target: Path, newest: Path) -> None:
        for n in range(BACKUPS_KEPT - 1, 0, -1):
            older = target.with_name(f"{target.name}.bak.{n}")
            if older.exists():
                older.replace(target.with_name(f"{target.name}.bak.{n + 1}"))
        newest.replace(target.with_name(f"{target.name}.bak.1"))


def _parse(raw: dict[str, Any]) -> GoalDocument:
    """Read one document by its ``state``.

    A ``draft`` document becomes a :class:`DraftGoal`, except a complete one with no draft-only
    keys (``notes``, ``provenance``): that stays a :class:`Goal`, which the service's draft gate
    expects. Every other document is a :class:`Goal`. A document that breaks its contract raises
    :class:`ValidationFailedError`.
    """
    if raw.get("state") == GoalState.DRAFT.value:
        issues = validate_draft_goal(raw)
        if issues:
            raise ValidationFailedError(
                [f"goal '{raw.get('id', '?')}': {i.message}" for i in issues]
            )
        if not _is_complete(raw):
            return DraftGoal.from_dict(raw)
    try:
        return Goal.from_dict(raw)
    except (KeyError, ValueError, TypeError) as error:
        raise ValidationFailedError(
            [f"goal '{raw.get('id', '?')}' in {GOALS_FILE} is not valid: {error!s}"]
        ) from error


def _shared_name(name: str) -> str:
    if name not in _SHARED_FILES:
        raise ValidationFailedError([f"{name} is not a companion file of the local store."])
    return name


def _is_formatted(stored: GoalDocument | None) -> bool:
    return stored is not None and stored.state is not GoalState.DRAFT


def _is_complete(raw: dict[str, Any]) -> bool:
    """Whether a draft document holds every content field and nothing only a draft has."""
    if "notes" in raw or "provenance" in raw:
        return False
    return all(raw.get(name) is not None for name in DRAFT_CONTENT_FIELDS)


def _on(check_in: CheckIn) -> date:
    return check_in.on


def _is_key(row: dict[str, Any], tool: str, key: str) -> bool:
    return bool(row["tool"] == tool and row["key"] == key)
