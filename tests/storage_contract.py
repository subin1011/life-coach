"""Behavioural contract every ``Repository`` implementation must satisfy.

Subclass :class:`RepositoryContract` and provide the ``make_repo`` fixture: a callable
``(user_key, clock=None) -> Repository``. Different keys are different users. The same tests then
run unchanged against the file store and PostgreSQL.
"""

from __future__ import annotations

from collections.abc import Callable
from dataclasses import replace
from datetime import date, datetime, timezone

import pytest

from lifecoach.errors import ConflictError, NotFoundError
from lifecoach.ids import new_ulid
from lifecoach.models import CheckIn, Goal, GoalSource, GoalState, GoalStatus
from lifecoach.storage import Repository

MakeRepo = Callable[..., Repository]
FIXED = datetime(2026, 1, 1, 12, 0, tzinfo=timezone.utc)


def make_goal(n: int = 1, **overrides: object) -> Goal:
    """A synthetic goal whose ULID sorts by ``n`` (creation order)."""
    fields: dict[str, object] = {
        "id": new_ulid(timestamp_ms=1_700_000_000_000 + n, randomness=bytes(10)),
        "domain": "career",
        "title": f"Synthetic goal {n}",
        "unit": "units",
        "start_value": 0.0,
        "target_value": 10.0,
        "start_date": date(2026, 1, 1),
        "deadline": date(2026, 6, 1),
        "why": "Because",
    }
    fields.update(overrides)
    return Goal(**fields)  # type: ignore[arg-type]


class RepositoryContract:
    """Tests shared by every repository; ``make_repo`` is supplied by the subclass."""

    store_source: GoalSource  # the provenance this store stamps on its goals

    def test_a_new_user_has_nothing(self, make_repo: MakeRepo) -> None:
        repo = make_repo("alice")
        assert repo.list_goals() == []
        assert repo.list_check_ins() == []

    def test_saving_a_new_goal_returns_it_stamped_and_it_round_trips(
        self, make_repo: MakeRepo
    ) -> None:
        repo = make_repo("alice", clock=lambda: FIXED)
        saved = repo.save_goal(make_goal())
        assert saved.updated_at == FIXED
        assert saved == replace(make_goal(), updated_at=FIXED, source=saved.source)
        assert repo.list_goals() == [saved]

    def test_every_field_survives_a_round_trip(self, make_repo: MakeRepo) -> None:
        repo = make_repo("alice")
        goal = make_goal(
            status=GoalStatus.PAUSED,
            state=GoalState.DRAFT,
            origin_id="origin-1",
            why="",
            start_value=2.5,
        )
        saved = repo.save_goal(goal)
        assert repo.list_goals() == [saved]
        assert (saved.status, saved.state, saved.origin_id) == (
            GoalStatus.PAUSED,
            GoalState.DRAFT,
            "origin-1",
        )

    def test_the_store_stamps_its_own_source(self, make_repo: MakeRepo) -> None:
        other = GoalSource.CLOUD if self.store_source is GoalSource.LOCAL else GoalSource.LOCAL
        repo = make_repo("alice")
        assert repo.save_goal(make_goal(source=other)).source is self.store_source
        assert repo.list_goals()[0].source is self.store_source

    def test_updating_with_the_returned_version_succeeds_and_advances_it(
        self, make_repo: MakeRepo
    ) -> None:
        repo = make_repo("alice")
        first = repo.save_goal(make_goal())
        second = repo.save_goal(replace(first, title="Renamed"))
        assert second.title == "Renamed"
        assert first.updated_at is not None
        assert second.updated_at is not None
        assert second.updated_at > first.updated_at
        assert [g.title for g in repo.list_goals()] == ["Renamed"]

    def test_versions_advance_even_when_the_clock_is_frozen(self, make_repo: MakeRepo) -> None:
        repo = make_repo("alice", clock=lambda: FIXED)
        first = repo.save_goal(make_goal())
        second = repo.save_goal(first)
        assert first.updated_at is not None
        assert second.updated_at is not None
        assert second.updated_at > first.updated_at

    def test_a_stale_update_is_a_conflict_and_changes_nothing(self, make_repo: MakeRepo) -> None:
        repo = make_repo("alice")
        first = repo.save_goal(make_goal())
        repo.save_goal(replace(first, title="Winner"))
        with pytest.raises(ConflictError):
            repo.save_goal(replace(first, title="Loser"))
        assert [g.title for g in repo.list_goals()] == ["Winner"]

    def test_creating_an_id_that_exists_is_a_conflict(self, make_repo: MakeRepo) -> None:
        repo = make_repo("alice")
        repo.save_goal(make_goal())
        with pytest.raises(ConflictError):
            repo.save_goal(make_goal())

    def test_updating_a_goal_that_does_not_exist_is_not_found(self, make_repo: MakeRepo) -> None:
        with pytest.raises(NotFoundError):
            make_repo("alice").save_goal(make_goal(updated_at=FIXED))

    def test_goals_come_back_oldest_first(self, make_repo: MakeRepo) -> None:
        repo = make_repo("alice")
        for n in (1, 2, 3):
            repo.save_goal(make_goal(n))
        first = repo.list_goals()[0]
        repo.save_goal(replace(first, title="Touched last"))
        assert [g.title for g in repo.list_goals()] == [
            "Touched last",
            "Synthetic goal 2",
            "Synthetic goal 3",
        ]

    def test_check_ins_are_chronological_and_filterable(self, make_repo: MakeRepo) -> None:
        repo = make_repo("alice")
        a, b = repo.save_goal(make_goal(1)), repo.save_goal(make_goal(2))
        repo.add_check_in(CheckIn(a.id, date(2026, 1, 5), 2.0, "late"))
        repo.add_check_in(CheckIn(b.id, date(2026, 1, 1), 1.0))
        repo.add_check_in(CheckIn(a.id, date(2026, 1, 2), 1.5))
        assert [c.on.day for c in repo.list_check_ins()] == [1, 2, 5]
        assert repo.list_check_ins(a.id) == [
            CheckIn(a.id, date(2026, 1, 2), 1.5),
            CheckIn(a.id, date(2026, 1, 5), 2.0, "late"),
        ]
        assert repo.list_check_ins("no-such-goal") == []

    def test_same_day_check_ins_keep_arrival_order(self, make_repo: MakeRepo) -> None:
        repo = make_repo("alice")
        goal = repo.save_goal(make_goal())
        for value in (3.0, 1.0, 2.0):
            repo.add_check_in(CheckIn(goal.id, date(2026, 1, 2), value))
        assert [c.value for c in repo.list_check_ins(goal.id)] == [3.0, 1.0, 2.0]

    def test_a_check_in_for_an_unknown_goal_is_not_found(self, make_repo: MakeRepo) -> None:
        with pytest.raises(NotFoundError):
            make_repo("alice").add_check_in(CheckIn("missing", date(2026, 1, 2), 1.0))

    def test_users_cannot_see_or_touch_each_others_data(self, make_repo: MakeRepo) -> None:
        alice, bob = make_repo("alice"), make_repo("bob")
        goal = alice.save_goal(make_goal())
        alice.add_check_in(CheckIn(goal.id, date(2026, 1, 2), 1.0))
        assert bob.list_goals() == []
        assert bob.list_check_ins() == []
        assert bob.list_check_ins(goal.id) == []
        with pytest.raises(NotFoundError):
            bob.add_check_in(CheckIn(goal.id, date(2026, 1, 3), 1.0))
        with pytest.raises(NotFoundError):
            bob.save_goal(replace(goal, title="Hijacked"))
        assert [g.title for g in alice.list_goals()] == ["Synthetic goal 1"]
