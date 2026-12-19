"""Format service: the use-cases behind the formatter MCP server (T23, ADR-0003).

Thin orchestration over the pure formatter (T22) and the local store (T20): create a draft, read
what it still needs, apply the user's answers, and promote a complete draft to a formatted goal.
It owns the one thing the pure formatter cannot: the per-draft question-round counter.
"""

from __future__ import annotations

import threading
import unicodedata
from collections import OrderedDict
from collections.abc import Callable, Mapping
from datetime import date
from typing import Any

from lifecoach.dto import (
    AnswerOut,
    DraftListOut,
    DraftOut,
    FormatOut,
    GapOut,
    GoalOut,
    RejectionOut,
    goal_out,
)
from lifecoach.errors import (
    ConflictError,
    NotFoundError,
    StoreNotConfiguredError,
    ValidationFailedError,
)
from lifecoach.frameworks.formatter import MAX_ROUNDS, apply_answers, finalize
from lifecoach.frameworks.gaps import analyze_gaps
from lifecoach.ids import new_ulid
from lifecoach.localfile import DRAFT_CONTENT_FIELDS, DraftGoal
from lifecoach.models import Goal, GoalState
from lifecoach.storage.base import Repository
from lifecoach.storage.local_store import LocalGoalStore

MAX_ANSWERS = len(DRAFT_CONTENT_FIELDS)
MAX_NOTES_LENGTH = 2000
_BAD_CATEGORIES = frozenset({"Cc", "Cs", "Co", "Cn"})  # Cf (ZWJ, RTL marks) stays allowed
MAX_TRACKED_DRAFTS = 1000
MAX_OPEN_DRAFTS = 20


class RoundCounter:
    """Question rounds used per (user, draft), kept in memory for the life of the process.

    Drafts have no counter field (T22), so the server tracks it. The cap stops a model from
    looping on one draft within a session; a restart gives a fresh budget, which is the accepted
    limit of keeping the draft file schema unchanged. Bounded: the least recently used draft is
    forgotten past ``MAX_TRACKED_DRAFTS``.
    """

    def __init__(self) -> None:
        """Start with no rounds used."""
        self._used: OrderedDict[tuple[str, str], int] = OrderedDict()
        self._lock = threading.Lock()

    def used(self, user_id: str, goal_id: str) -> int:
        """Rounds already used for this draft (reading counts as recent use)."""
        key = (user_id, goal_id)
        with self._lock:
            if key in self._used:
                self._used.move_to_end(key)
            return self._used.get(key, 0)

    def refund(self, user_id: str, goal_id: str) -> None:
        """Give back the last round, for a call that saved nothing."""
        key = (user_id, goal_id)
        with self._lock:
            if self._used.get(key, 0) > 0:
                self._used[key] -= 1

    def take(self, user_id: str, goal_id: str) -> int:
        """Use one round and return its 1-based number; stays at ``MAX_ROUNDS + 1`` once spent."""
        key = (user_id, goal_id)
        with self._lock:
            number = min(self._used.get(key, 0) + 1, MAX_ROUNDS + 1)
            self._used[key] = number
            self._used.move_to_end(key)
            while len(self._used) > MAX_TRACKED_DRAFTS:
                self._used.popitem(last=False)
            return number


def as_draft(document: Goal | DraftGoal) -> DraftGoal:
    """The draft form of a stored document in the ``draft`` state (a complete one reads as Goal)."""
    if isinstance(document, DraftGoal):
        return document
    return DraftGoal(
        id=document.id,
        domain=document.domain,
        title=document.title,
        unit=document.unit,
        start_value=document.start_value,
        target_value=document.target_value,
        start_date=document.start_date,
        deadline=document.deadline,
        why=document.why,
        status=document.status,
        source=document.source,
        schema_version=document.schema_version,
        origin_id=document.origin_id,
        updated_at=document.updated_at,
    )


class FormatService:
    """Formatter use-cases for one user's local store."""

    def __init__(
        self,
        store: LocalGoalStore,
        user_id: str,
        rounds: RoundCounter,
        today: Callable[[], date] = date.today,
        new_id: Callable[[], str] = new_ulid,
    ) -> None:
        """Wire collaborators; the clock and id source are injected for determinism."""
        self._store = store
        self._user_id = user_id
        self._rounds = rounds
        self._today = today
        self._new_id = new_id

    def start_draft(self, notes: str | None = None) -> DraftOut:
        """Create an empty draft (with the user's own words as ``notes``, if any).

        Raises :class:`ValidationFailedError` for over-long or control-character notes.
        """
        text = _clean_notes(notes)
        if len(self._store.list_drafts()) >= MAX_OPEN_DRAFTS:
            raise ConflictError(
                f"There are already {MAX_OPEN_DRAFTS} unfinished drafts; finish one or resume it."
            )
        saved = self._store.save_draft(DraftGoal(id=self._new_id(), notes=text))
        return self._view(saved)

    def list_drafts(self) -> DraftListOut:
        """Every unfinished draft in insertion order."""
        return DraftListOut(
            drafts=tuple(self._view(as_draft(d)) for d in self._store.list_drafts())
        )

    def get_draft(self, goal_id: str) -> DraftOut:
        """The draft's answers and the questions it still needs answered.

        Raises :class:`NotFoundError` or :class:`ConflictError` (already formatted).
        """
        return self._view(self._draft(goal_id))

    def answer(self, goal_id: str, answers: Mapping[str, Any]) -> FormatOut:
        """Apply one round of answers and save the draft when anything was accepted.

        Each call uses one question round, even if every answer is rejected. Empty or oversized
        answers raise :class:`ValidationFailedError` and use none.
        """
        if not answers or len(answers) > MAX_ANSWERS:
            raise ValidationFailedError([f"send between 1 and {MAX_ANSWERS} answers"])
        draft = self._draft(goal_id)
        number = self._rounds.take(self._user_id, goal_id)
        result = apply_answers(draft, answers, self._today(), number)
        try:
            saved = self._store.save_draft(result.draft) if result.applied else draft
        except ConflictError:
            self._rounds.refund(self._user_id, goal_id)  # nothing was saved: keep the round
            raise
        return FormatOut(
            applied=result.applied,
            rejected=tuple(
                RejectionOut(field=r.field, code=r.code.value, message=r.message)
                for r in result.rejected
            ),
            draft=self._view(saved, number),
        )

    def finish(self, goal_id: str) -> GoalOut:
        """Promote a complete draft to a formatted goal and save it under the same id.

        Raises :class:`ValidationFailedError` listing the gaps while any remain.
        """
        goal = finalize(self._draft(goal_id), self._today())
        return goal_out(self._store.save_goal(goal))

    def _draft(self, goal_id: str) -> DraftGoal:
        found = self._store.get(goal_id)
        if found is None:
            raise NotFoundError(f"No goal with id '{goal_id}'")
        if found.state is not GoalState.DRAFT:
            raise ConflictError(f"Goal '{goal_id}' is already formatted.")
        return as_draft(found)

    def _view(self, draft: DraftGoal, used: int | None = None) -> DraftOut:
        report = analyze_gaps(draft, self._today())
        spent = self._rounds.used(self._user_id, draft.id) if used is None else used
        return DraftOut(
            goal_id=draft.id,
            answers=tuple(
                AnswerOut(field=name, value=_as_text(getattr(draft, name)))
                for name in DRAFT_CONTENT_FIELDS
                if getattr(draft, name) is not None
            ),
            notes=draft.notes or "",
            ready=report.ready,
            gaps=tuple(
                GapOut(code=g.code.value, field=g.field, kind=g.kind.value, question=g.question)
                for g in report.gaps
            ),
            rounds_used=min(spent, MAX_ROUNDS),
            rounds_left=max(0, MAX_ROUNDS - spent),
            exhausted=spent >= MAX_ROUNDS and not report.ready,
        )


def _as_text(value: object) -> str:
    return value.isoformat() if isinstance(value, date) else str(value)


def _clean_notes(notes: str | None) -> str | None:
    if notes is None or not notes.strip():
        return None
    text = unicodedata.normalize("NFC", notes.replace("\r\n", "\n")).strip()
    controls = any(unicodedata.category(c) in _BAD_CATEGORIES and c not in "\n\t" for c in text)
    if len(text) > MAX_NOTES_LENGTH or controls:
        raise ValidationFailedError(
            [f"notes must be at most {MAX_NOTES_LENGTH} characters without control characters"]
        )
    return text


def local_store_of(repository: Repository) -> LocalGoalStore:
    """The file-backed store behind ``repository``; the formatter works on local drafts only."""
    if not isinstance(repository, LocalGoalStore):
        raise StoreNotConfiguredError("The formatter needs the local store.")
    return repository
