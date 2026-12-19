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
from lifecoach.storage.base import Attempt, GoalQuery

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

    def test_queries_never_return_drafts_and_hide_archived_by_default(
        self, make_repo: MakeRepo
    ) -> None:
        repo = make_repo("alice")
        formatted = repo.save_goal(make_goal(1))
        repo.save_goal(make_goal(2, state=GoalState.DRAFT))
        archived = repo.save_goal(make_goal(3, state=GoalState.ARCHIVED))
        assert repo.query_goals(GoalQuery()).items == (formatted,)
        both = repo.query_goals(GoalQuery(include_archived=True)).items
        assert both == (formatted, archived)

    def test_is_draft_is_false_for_formatted_and_missing_goals(self, make_repo: MakeRepo) -> None:
        repo = make_repo("alice")
        formatted = repo.save_goal(make_goal(2))
        assert not repo.is_draft(formatted.id)
        assert not repo.is_draft("missing")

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

    # --- get_goal ---------------------------------------------------------------------------

    def test_get_goal_returns_one_goal_or_none(self, make_repo: MakeRepo) -> None:
        repo = make_repo("alice")
        saved = repo.save_goal(make_goal(1))
        repo.save_goal(make_goal(2))
        assert repo.get_goal(saved.id) == saved
        assert repo.get_goal("missing") is None

    def test_get_goal_does_not_cross_users(self, make_repo: MakeRepo) -> None:
        goal = make_repo("alice").save_goal(make_goal())
        assert make_repo("bob").get_goal(goal.id) is None

    # --- query_goals ------------------------------------------------------------------------

    def test_query_pages_walk_every_goal_once_in_id_order(self, make_repo: MakeRepo) -> None:
        repo = make_repo("alice")
        ids = [repo.save_goal(make_goal(n)).id for n in (3, 1, 5, 2, 4)]  # saved out of order
        seen: list[str] = []
        after = None
        while True:
            page = repo.query_goals(GoalQuery(after=after, limit=2))
            seen += [g.id for g in page.items]
            if not page.more:
                break
            after = page.items[-1].id
        assert seen == sorted(ids)

    def test_the_last_page_is_not_flagged_as_having_more(self, make_repo: MakeRepo) -> None:
        repo = make_repo("alice")
        for n in (1, 2):
            repo.save_goal(make_goal(n))
        exact = repo.query_goals(GoalQuery(limit=2))
        assert (len(exact.items), exact.more) == (2, False)
        short = repo.query_goals(GoalQuery(limit=1))
        assert (len(short.items), short.more) == (1, True)

    def test_query_applies_filters_before_paging(self, make_repo: MakeRepo) -> None:
        repo = make_repo("alice")
        repo.save_goal(make_goal(1, domain="fitness"))
        repo.save_goal(make_goal(2, status=GoalStatus.PAUSED))
        repo.save_goal(make_goal(3, state=GoalState.ARCHIVED))
        repo.save_goal(make_goal(4))
        repo.save_goal(make_goal(5, domain="fitness", status=GoalStatus.PAUSED))

        def titles(**kw: object) -> list[str]:
            return [g.title[-1] for g in repo.query_goals(GoalQuery(limit=10, **kw)).items]  # type: ignore[arg-type]

        assert titles() == ["1", "2", "4", "5"]
        assert titles(include_archived=True) == ["1", "2", "3", "4", "5"]
        assert titles(domain="fitness") == ["1", "5"]
        assert titles(status=GoalStatus.PAUSED) == ["2", "5"]
        assert titles(domain="fitness", status=GoalStatus.PAUSED) == ["5"]
        page = repo.query_goals(GoalQuery(domain="fitness", limit=1))
        assert ([g.title[-1] for g in page.items], page.more) == (["1"], True)

    def test_query_orders_by_code_point_and_accepts_legacy_ids(self, make_repo: MakeRepo) -> None:
        repo = make_repo("alice")
        for goal_id in ("b", "B", "a1b2c3d4", "Z", "_"):
            repo.save_goal(make_goal(id=goal_id))
        page = repo.query_goals(GoalQuery(limit=10))
        assert [g.id for g in page.items] == ["B", "Z", "_", "a1b2c3d4", "b"]
        after = repo.query_goals(GoalQuery(after="Z", limit=10))
        assert [g.id for g in after.items] == ["_", "a1b2c3d4", "b"]

    def test_a_goal_inserted_between_pages_appears_if_it_sorts_after_the_cursor(
        self, make_repo: MakeRepo
    ) -> None:
        repo = make_repo("alice")
        for n in (1, 2, 4):
            repo.save_goal(make_goal(n))
        first = repo.query_goals(GoalQuery(limit=2))
        repo.save_goal(make_goal(3))  # sorts after the cursor: shows up, no gap
        repo.save_goal(make_goal(0))  # sorts before it: not revisited, nothing is repeated
        rest = repo.query_goals(GoalQuery(after=first.items[-1].id, limit=10))
        assert [g.title[-1] for g in first.items + rest.items] == ["1", "2", "3", "4"]

    def test_query_is_scoped_to_the_user(self, make_repo: MakeRepo) -> None:
        make_repo("alice").save_goal(make_goal())
        assert make_repo("bob").query_goals(GoalQuery()).items == ()

    # --- check-in idempotency_key -----------------------------------------------------------

    def test_a_check_in_keeps_its_idempotency_key(self, make_repo: MakeRepo) -> None:
        repo = make_repo("alice")
        goal = repo.save_goal(make_goal())
        repo.add_check_in(CheckIn(goal.id, date(2026, 1, 2), 1.0, "n", "key-1"))
        repo.add_check_in(CheckIn(goal.id, date(2026, 1, 3), 2.0))
        assert [c.idempotency_key for c in repo.list_check_ins(goal.id)] == ["key-1", None]

    # --- run_idempotent ---------------------------------------------------------------------

    def test_a_repeated_key_returns_the_first_response_and_runs_nothing(
        self, make_repo: MakeRepo
    ) -> None:
        repo = make_repo("alice")
        calls: list[Attempt] = []

        def operation(unit: Repository, attempt: Attempt) -> dict[str, object]:
            calls.append(attempt)
            unit.save_goal(make_goal())
            return {"n": len(calls), "nested": {"x": [1, 2.5, "t", None]}}

        first = repo.run_idempotent("create_goal", "k1", "fp", operation, ref="reserved")
        again = repo.run_idempotent("create_goal", "k1", "fp", operation, ref="other")
        assert first == again == {"n": 1, "nested": {"x": [1, 2.5, "t", None]}}
        assert calls == [Attempt(ref="reserved", resumed=False)]
        assert len(repo.list_goals()) == 1

    def test_the_operation_writes_through_the_unit_it_is_given(self, make_repo: MakeRepo) -> None:
        repo = make_repo("alice")

        def operation(unit: Repository, attempt: Attempt) -> dict[str, object]:
            goal = unit.save_goal(make_goal())
            unit.add_check_in(CheckIn(goal.id, date(2026, 1, 2), 1.0, "", "k1"))
            return {"id": goal.id}

        repo.run_idempotent("check_in", "k1", "fp", operation)
        assert len(repo.list_goals()) == 1
        assert len(repo.list_check_ins()) == 1

    def test_the_same_key_with_another_fingerprint_is_a_conflict(self, make_repo: MakeRepo) -> None:
        repo = make_repo("alice")
        repo.run_idempotent("create_goal", "k1", "fp-a", lambda u, a: {"v": 1})
        with pytest.raises(ConflictError, match="different arguments"):
            repo.run_idempotent("create_goal", "k1", "fp-b", lambda u, a: {"v": 2})

    def test_a_failed_operation_does_not_consume_the_key(self, make_repo: MakeRepo) -> None:
        repo = make_repo("alice")

        def failing(unit: Repository, attempt: Attempt) -> dict[str, object]:
            raise NotFoundError("boom")

        with pytest.raises(NotFoundError):
            repo.run_idempotent("create_goal", "k1", "fp", failing)
        retry = repo.run_idempotent("create_goal", "k1", "other-fp", lambda u, a: {"ok": True})
        assert retry == {"ok": True}

    def test_keys_are_scoped_per_tool_and_per_user(self, make_repo: MakeRepo) -> None:
        alice, bob = make_repo("alice"), make_repo("bob")
        assert alice.run_idempotent("create_goal", "k", "fp", lambda u, a: {"who": "alice"}) == {
            "who": "alice"
        }
        assert alice.run_idempotent("check_in", "k", "fp", lambda u, a: {"who": "tool"}) == {
            "who": "tool"
        }
        assert bob.run_idempotent("create_goal", "k", "other", lambda u, a: {"who": "bob"}) == {
            "who": "bob"
        }
        assert alice.run_idempotent("create_goal", "k", "fp", lambda u, a: {}) == {"who": "alice"}

    # -- data portability and deletion (T51) -----------------------------------------------

    def test_export_returns_every_goal_and_check_in_including_archived(
        self, make_repo: MakeRepo
    ) -> None:
        repo = make_repo("alice")
        first = repo.save_goal(make_goal(1))
        second = repo.save_goal(make_goal(2, state=GoalState.ARCHIVED))
        later = CheckIn(first.id, date(2026, 2, 1), 5.0, "later")
        earlier = CheckIn(second.id, date(2026, 1, 5), 1.0, "earlier", idempotency_key="k1")
        repo.add_check_in(later)
        repo.add_check_in(earlier)
        data = repo.export_data()
        assert data.goals == (first, second)
        assert data.check_ins == (earlier, later)
        assert data.drafts == ()

    def test_export_of_a_new_user_is_empty_and_never_includes_other_users(
        self, make_repo: MakeRepo
    ) -> None:
        alice, bob = make_repo("alice"), make_repo("bob")
        bob.save_goal(make_goal(1))
        data = alice.export_data()
        assert (data.goals, data.check_ins) == ((), ())

    def test_delete_removes_everything_of_that_user_and_reports_counts(
        self, make_repo: MakeRepo
    ) -> None:
        alice, bob = make_repo("alice"), make_repo("bob")
        goal = alice.save_goal(make_goal(1))
        alice.save_goal(make_goal(2))
        alice.add_check_in(CheckIn(goal.id, date(2026, 1, 5), 1.0))
        alice.run_idempotent("create_goal", "k", "fp", lambda u, a: {"v": 1})
        kept = bob.save_goal(make_goal(3))
        bob.add_check_in(CheckIn(kept.id, date(2026, 1, 5), 2.0))
        report = alice.delete_all_data()
        assert (report.goals, report.check_ins, report.drafts) == (2, 1, 0)
        assert alice.list_goals() == []
        assert alice.list_check_ins() == []
        assert alice.get_goal(goal.id) is None
        assert bob.list_goals() == [kept]
        assert len(bob.list_check_ins()) == 1

    def test_deleting_is_repeatable(self, make_repo: MakeRepo) -> None:
        repo = make_repo("alice")
        repo.save_goal(make_goal(1))
        repo.delete_all_data()
        again = repo.delete_all_data()
        assert (again.goals, again.check_ins) == (0, 0)
