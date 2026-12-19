"""T18: lookups, paging, idempotency keys and optimistic concurrency through the service."""

from __future__ import annotations

import json
import threading
from dataclasses import replace
from datetime import date, datetime, timedelta, timezone
from pathlib import Path

import pytest

from lifecoach.domains import DomainRegistry
from lifecoach.errors import (
    ConflictError,
    ErrorCode,
    GoalNotFormattedError,
    NotFoundError,
    ValidationFailedError,
)
from lifecoach.models import GoalState, GoalStatus
from lifecoach.paging import decode_cursor, encode_cursor
from lifecoach.service import CoachService, GoalChanges, GoalSpec
from lifecoach.storage import JsonFileRepository
from lifecoach.storage.base import GoalQuery

DEADLINE = date(2026, 4, 15)


def spec(title: str = "Ship it", **over: object) -> GoalSpec:
    fields: dict[str, object] = {
        "domain": "career",
        "title": title,
        "unit": "pages",
        "target_value": 10,
        "deadline": DEADLINE,
        "why": "Because",
    }
    fields.update(over)
    return GoalSpec(**fields)  # type: ignore[arg-type]


class SpyRepository:
    """Forwards to a real repository and records which port methods the service called."""

    def __init__(self, inner: JsonFileRepository) -> None:
        self._inner = inner
        self.calls: list[str] = []

    def __getattr__(self, name: str):  # type: ignore[no-untyped-def]
        target = getattr(self._inner, name)

        def recorded(*args, **kwargs):  # type: ignore[no-untyped-def]
            self.calls.append(name)
            return target(*args, **kwargs)

        return recorded


def test_single_goal_reads_use_get_goal_not_a_scan(tmp_path: Path) -> None:
    repo = SpyRepository(JsonFileRepository(tmp_path))
    ids = iter(f"id{n}" for n in range(50))
    service = CoachService(
        repo,
        DomainRegistry(tmp_path / "d"),
        today=lambda: date(2026, 1, 15),
        new_id=lambda: next(ids),
    )
    goal = service.add_goal(spec())
    repo.calls.clear()
    service.get_goal(goal.id)
    service.update_goal(goal.id, GoalChanges(title="New"))
    service.check_in(goal.id, 1)
    service.progress(goal.id)
    service.plan_milestones(goal.id)
    service.archive_goal(goal.id)
    assert "list_goals" not in repo.calls
    assert repo.calls.count("get_goal") >= 6


# --- pagination ---------------------------------------------------------------------------------


def seed(service: CoachService, count: int, **over: object) -> list[str]:
    return [service.add_goal(spec(f"Goal {n:02d}", **over)).id for n in range(count)]


def walk(service: CoachService, limit: int, **filters: object) -> list[list[str]]:
    pages, cursor = [], None
    while True:
        page = service.list_goals(limit=limit, cursor=cursor, **filters)  # type: ignore[arg-type]
        pages.append([g.id for g in page.items])
        cursor = page.next_cursor
        if cursor is None:
            return pages


def test_paging_visits_every_goal_once_oldest_first(service: CoachService) -> None:
    ids = seed(service, 7)
    assert walk(service, 3) == [ids[0:3], ids[3:6], ids[6:7]]
    assert walk(service, 7) == [ids]  # an exactly full last page has no next cursor
    assert walk(service, 100) == [ids]


def test_the_default_page_is_fifty_and_the_cursor_is_opaque(service: CoachService) -> None:
    seed(service, 51)
    first = service.list_goals()
    assert len(first.items) == 50
    assert first.next_cursor is not None
    assert decode_cursor(first.next_cursor) == first.items[-1].id
    assert len(service.list_goals(cursor=first.next_cursor).items) == 1


def test_an_empty_listing_has_no_cursor(service: CoachService) -> None:
    page = service.list_goals()
    assert (page.items, page.next_cursor) == ((), None)


def test_paging_with_filters_repeats_them_on_every_page(service: CoachService) -> None:
    ids = seed(service, 6)
    for goal_id in ids[::2]:
        service.update_goal(goal_id, GoalChanges(status=GoalStatus.PAUSED))
    service.archive_goal(ids[0])
    assert walk(service, 1, status=GoalStatus.PAUSED) == [[ids[2]], [ids[4]]]
    assert walk(service, 2, status=GoalStatus.PAUSED, include_archived=True) == [
        ids[0:5:2][:2],
        [ids[4]],
    ]
    assert walk(service, 2, domain="fitness") == [[]]


def test_goals_created_between_pages_are_not_skipped_or_repeated(service: CoachService) -> None:
    ids = seed(service, 4)
    first = service.list_goals(limit=2)
    late = service.add_goal(spec("Late")).id  # ids sort by creation, so it sorts last
    rest = service.list_goals(limit=10, cursor=first.next_cursor)
    seen = [g.id for g in first.items] + [g.id for g in rest.items]
    assert seen == [*ids, late]


@pytest.mark.parametrize("limit", [0, -5, 101])
def test_a_limit_out_of_range_is_a_validation_failure(service: CoachService, limit: int) -> None:
    with pytest.raises(ValidationFailedError, match="limit") as caught:
        service.list_goals(limit=limit)
    assert caught.value.code is ErrorCode.VALIDATION_FAILED


def test_a_malformed_cursor_is_a_validation_failure(service: CoachService) -> None:
    with pytest.raises(ValidationFailedError, match="cursor"):
        service.list_goals(cursor="not-a-cursor")


def test_a_cursor_past_the_end_returns_an_empty_last_page(service: CoachService) -> None:
    seed(service, 2)
    page = service.list_goals(cursor=encode_cursor("zzzz"))
    assert (page.items, page.next_cursor) == ((), None)


def test_the_service_hands_the_filters_to_the_repository(service: CoachService) -> None:
    seen: list[GoalQuery] = []
    original = service._repo.query_goals

    def spy(query: GoalQuery):  # type: ignore[no-untyped-def]
        seen.append(query)
        return original(query)

    service._repo.query_goals = spy  # type: ignore[method-assign]
    service.list_goals(GoalStatus.PAUSED, "career", True, 5, None)
    assert seen == [GoalQuery(GoalStatus.PAUSED, "career", True, None, 5)]


# --- idempotency keys: create_goal --------------------------------------------------------------


def test_a_repeated_create_goal_returns_the_original_goal_and_writes_nothing(
    service: CoachService,
) -> None:
    first = service.add_goal(spec(), idempotency_key="k-1")
    service.update_goal(first.id, GoalChanges(title="Renamed since"))
    again = service.add_goal(spec(), idempotency_key="k-1")
    assert again == first  # the original response, even though the goal has changed
    assert [g.title for g in service.list_goals().items] == ["Renamed since"]


def test_create_goal_without_a_key_creates_every_time(service: CoachService) -> None:
    service.add_goal(spec())
    service.add_goal(spec())
    assert len(service.list_goals().items) == 2


def test_create_goal_with_other_arguments_under_the_same_key_is_a_conflict(
    service: CoachService,
) -> None:
    service.add_goal(spec(), idempotency_key="k-1")
    with pytest.raises(ConflictError, match="different arguments") as caught:
        service.add_goal(spec("Another"), idempotency_key="k-1")
    assert caught.value.code is ErrorCode.CONFLICT
    assert len(service.list_goals().items) == 1


def test_the_fingerprint_treats_ints_and_floats_alike(service: CoachService) -> None:
    first = service.add_goal(spec(target_value=10), idempotency_key="k-1")
    assert service.add_goal(spec(target_value=10.0, start_value=0), idempotency_key="k-1") == first


def test_a_failed_create_does_not_consume_the_key(service: CoachService) -> None:
    with pytest.raises(ValidationFailedError):
        service.add_goal(spec(deadline=date(2020, 1, 1)), idempotency_key="k-1")
    with pytest.raises(NotFoundError):
        service.add_goal(spec(domain="nope"), idempotency_key="k-1")
    created = service.add_goal(spec(), idempotency_key="k-1")  # a different request: no conflict
    assert service.get_goal(created.id).title == "Ship it"


def test_keys_do_not_leak_across_users(tmp_path: Path) -> None:
    def service_for(user: str) -> CoachService:
        return CoachService(
            JsonFileRepository(tmp_path, user),
            DomainRegistry(tmp_path / "d"),
            today=lambda: date(2026, 1, 15),
        )

    alice, bob = service_for("alice"), service_for("bob")
    first = alice.add_goal(spec(), idempotency_key="shared")
    other = bob.add_goal(spec("Bob's"), idempotency_key="shared")  # same key, other arguments
    assert other.id != first.id
    assert [g.title for g in bob.list_goals().items] == ["Bob's"]


@pytest.mark.parametrize("key", ["", " ", "k" * 129, "a b", "ключ", "k\n"])
def test_a_malformed_key_is_rejected_before_anything_is_written(
    service: CoachService, key: str
) -> None:
    goal = service.add_goal(spec())
    with pytest.raises(ValidationFailedError, match="idempotency_key"):
        service.add_goal(spec(), idempotency_key=key)
    with pytest.raises(ValidationFailedError, match="idempotency_key"):
        service.check_in(goal.id, 1, idempotency_key=key)
    assert len(service.list_goals().items) == 1
    assert service._repo.list_check_ins() == []


def test_a_crash_after_reserving_a_create_is_retry_safe(service: CoachService) -> None:
    """The key is reserved, then the goal written, then the response stored (file store)."""
    repo = service._repo
    original = repo.save_goal
    state = {"crash": True}

    def crashing_save(goal):  # type: ignore[no-untyped-def]
        saved = original(goal)
        if state.pop("crash", False):
            raise OSError("crashed after writing the goal, before storing the response")
        return saved

    repo.save_goal = crashing_save  # type: ignore[method-assign]
    with pytest.raises(OSError, match="crashed"):
        service.add_goal(spec(), idempotency_key="k-1")
    retried = service.add_goal(spec(), idempotency_key="k-1")
    assert [g.id for g in service.list_goals().items] == [retried.id]  # no duplicate
    assert service.add_goal(spec(), idempotency_key="k-1") == retried


def test_a_crash_before_the_goal_is_written_still_creates_it_once(service: CoachService) -> None:
    repo = service._repo
    original = repo.save_goal
    state = {"crash": True}

    def crashing_save(goal):  # type: ignore[no-untyped-def]
        if state.pop("crash", False):
            raise OSError("crashed before writing")
        return original(goal)

    repo.save_goal = crashing_save  # type: ignore[method-assign]
    with pytest.raises(OSError, match="before"):
        service.add_goal(spec(), idempotency_key="k-1")
    assert service.list_goals().items == ()
    retried = service.add_goal(spec(), idempotency_key="k-1")
    assert [g.id for g in service.list_goals().items] == [retried.id]


# --- idempotency keys: check_in -----------------------------------------------------------------


def test_a_repeated_check_in_returns_the_original_and_records_once(service: CoachService) -> None:
    goal = service.add_goal(spec())
    first = service.check_in(goal.id, 4, "first", idempotency_key="c-1")
    again = service.check_in(goal.id, 4, "first", idempotency_key="c-1")
    assert again == first
    assert [c.value for c in service._repo.list_check_ins()] == [4.0]
    assert service._repo.list_check_ins()[0].idempotency_key == "c-1"


def test_a_check_in_replay_is_answered_even_after_the_goal_was_archived(
    service: CoachService,
) -> None:
    goal = service.add_goal(spec())
    first = service.check_in(goal.id, 4, idempotency_key="c-1")
    service.archive_goal(goal.id)
    assert service.check_in(goal.id, 4, idempotency_key="c-1") == first
    with pytest.raises(ConflictError, match="archived"):
        service.check_in(goal.id, 4, idempotency_key="c-2")


def test_check_in_with_other_arguments_under_one_key_is_a_conflict(service: CoachService) -> None:
    goal = service.add_goal(spec())
    other = service.add_goal(spec("Other"))
    service.check_in(goal.id, 4, idempotency_key="c-1")
    for args in ((goal.id, 5, ""), (goal.id, 4, "note"), (other.id, 4, "")):
        with pytest.raises(ConflictError, match="different arguments"):
            service.check_in(*args, idempotency_key="c-1")
    assert len(service._repo.list_check_ins()) == 1


def test_the_same_key_may_be_used_by_different_tools(service: CoachService) -> None:
    goal = service.add_goal(spec(), idempotency_key="same")
    service.check_in(goal.id, 1, idempotency_key="same")
    assert len(service._repo.list_check_ins()) == 1


def test_failed_check_ins_do_not_consume_a_key(service: CoachService) -> None:
    goal = service.add_goal(spec())
    for bad in (float("nan"), float("inf")):
        with pytest.raises(ValidationFailedError):
            service.check_in(goal.id, bad, idempotency_key="c-1")
    with pytest.raises(ValidationFailedError):
        service.check_in(goal.id, 1, "n" * 2001, idempotency_key="c-1")
    with pytest.raises(NotFoundError):
        service.check_in("missing", 1, idempotency_key="c-1")
    service.archive_goal(goal.id)
    with pytest.raises(ConflictError, match="archived"):
        service.check_in(goal.id, 1, idempotency_key="c-1")
    draft = replace(service._repo.get_goal(goal.id), state=GoalState.DRAFT)
    service._repo.save_goal(replace(draft, id="draft1", updated_at=None))
    with pytest.raises(GoalNotFormattedError):
        service.check_in("draft1", 1, idempotency_key="c-1")
    assert service._repo.list_check_ins() == []
    other = service.add_goal(spec("Open"))
    assert service.check_in(other.id, 2, idempotency_key="c-1").value == 2.0


def test_a_keyed_check_in_marks_the_goal_done_as_part_of_the_same_call(
    service: CoachService,
) -> None:
    goal = service.add_goal(spec())
    service.check_in(goal.id, 10, idempotency_key="c-1")
    assert service.get_goal(goal.id).status is GoalStatus.DONE
    service.check_in(goal.id, 10, idempotency_key="c-1")  # replay: nothing more is written
    assert len(service._repo.list_check_ins()) == 1


def test_a_keyed_check_in_survives_a_concurrent_goal_change(service: CoachService) -> None:
    goal = service.add_goal(spec())
    repo = service._repo
    original = repo.save_goal
    state = {"raced": False}

    def racing_save(g):  # type: ignore[no-untyped-def]
        if not state["raced"]:
            state["raced"] = True
            original(replace(repo.get_goal(goal.id), why="Edited elsewhere"))
        return original(g)

    repo.save_goal = racing_save  # type: ignore[method-assign]
    service.check_in(goal.id, 10, idempotency_key="c-1")
    assert repo.get_goal(goal.id).status is GoalStatus.DONE


def _crash_once(repo: JsonFileRepository, method: str) -> None:
    original = getattr(repo, method)
    state = {"crash": True}

    def crashing(*args, **kwargs):  # type: ignore[no-untyped-def]
        if state.pop("crash", False):
            raise OSError(f"crashed in {method}")
        return original(*args, **kwargs)

    setattr(repo, method, crashing)


def test_a_crash_before_the_check_in_is_written_records_it_once_on_retry(
    service: CoachService,
) -> None:
    goal = service.add_goal(spec())
    _crash_once(service._repo, "add_check_in")
    with pytest.raises(OSError, match="add_check_in"):
        service.check_in(goal.id, 3, idempotency_key="c-1")
    assert service._repo.list_check_ins() == []
    service.check_in(goal.id, 3, idempotency_key="c-1")
    assert len(service._repo.list_check_ins()) == 1


def test_a_crash_between_the_check_in_and_the_done_mark_completes_on_retry(
    service: CoachService,
) -> None:
    goal = service.add_goal(spec())
    _crash_once(service._repo, "save_goal")
    with pytest.raises(OSError, match="save_goal"):
        service.check_in(goal.id, 10, idempotency_key="c-1")
    assert len(service._repo.list_check_ins()) == 1
    assert service.get_goal(goal.id).status is GoalStatus.ACTIVE
    retried = service.check_in(goal.id, 10, idempotency_key="c-1")
    assert len(service._repo.list_check_ins()) == 1  # found by its key, not written again
    assert service.get_goal(goal.id).status is GoalStatus.DONE
    assert service.check_in(goal.id, 10, idempotency_key="c-1") == retried


def test_a_resumed_check_in_leaves_an_archived_goal_alone(service: CoachService) -> None:
    goal = service.add_goal(spec())
    _crash_once(service._repo, "save_goal")
    with pytest.raises(OSError, match="save_goal"):
        service.check_in(goal.id, 10, idempotency_key="c-1")
    service.archive_goal(goal.id)
    service.check_in(goal.id, 10, idempotency_key="c-1")
    stored = service.get_goal(goal.id)
    assert (stored.state, stored.status) == (GoalState.ARCHIVED, GoalStatus.ACTIVE)
    assert len(service._repo.list_check_ins()) == 1


def test_idempotency_records_are_written_in_the_user_folder(
    service: CoachService, tmp_path: Path
) -> None:
    service.add_goal(spec(), idempotency_key="k-1")
    rows = json.loads((tmp_path / "users" / "local" / "idempotency.json").read_text("utf-8"))
    assert [(r["tool"], r["key"]) for r in rows] == [("create_goal", "k-1")]


# --- optimistic concurrency ---------------------------------------------------------------------


def _goal(service: CoachService):  # type: ignore[no-untyped-def]
    return service.add_goal(spec())


def test_update_with_the_current_version_succeeds(service: CoachService) -> None:
    goal = _goal(service)
    updated = service.update_goal(goal.id, GoalChanges(title="New"), goal.updated_at)
    assert updated.title == "New"


def test_a_version_in_another_timezone_is_the_same_instant(service: CoachService) -> None:
    goal = _goal(service)
    assert goal.updated_at is not None
    shifted = goal.updated_at.astimezone(timezone(timedelta(hours=5, minutes=30)))
    assert service.update_goal(goal.id, GoalChanges(title="New"), shifted).title == "New"
    assert (
        service.archive_goal(goal.id, service.get_goal(goal.id).updated_at).state.value
        == "archived"
    )


def test_a_stale_update_is_a_conflict_that_writes_nothing(service: CoachService) -> None:
    goal = _goal(service)
    service.update_goal(goal.id, GoalChanges(title="Winner"))
    with pytest.raises(ConflictError, match="reload") as caught:
        service.update_goal(goal.id, GoalChanges(title="Loser"), goal.updated_at)
    assert caught.value.code is ErrorCode.CONFLICT
    assert service.get_goal(goal.id).title == "Winner"


def test_a_stale_archive_is_a_conflict_that_writes_nothing(service: CoachService) -> None:
    goal = _goal(service)
    service.update_goal(goal.id, GoalChanges(title="Changed"))
    with pytest.raises(ConflictError, match="reload"):
        service.archive_goal(goal.id, goal.updated_at)
    assert service.get_goal(goal.id).state is GoalState.FORMATTED


def test_archiving_an_archived_goal_ignores_a_stale_version(service: CoachService) -> None:
    goal = _goal(service)
    archived = service.archive_goal(goal.id)
    assert service.archive_goal(goal.id, goal.updated_at) == archived


def test_a_naive_expected_updated_at_is_a_validation_failure(service: CoachService) -> None:
    goal = _goal(service)
    naive = datetime(2026, 1, 1, 12, 0)
    with pytest.raises(ValidationFailedError, match="timezone") as update:
        service.update_goal(goal.id, GoalChanges(title="New"), naive)
    with pytest.raises(ValidationFailedError, match="timezone"):
        service.archive_goal(goal.id, naive)
    assert update.value.code is ErrorCode.VALIDATION_FAILED
    assert service.get_goal(goal.id) == goal


def test_an_unknown_goal_is_not_found_before_the_version_is_looked_at(
    service: CoachService,
) -> None:
    with pytest.raises(NotFoundError):
        service.update_goal(
            "missing", GoalChanges(title="x"), datetime(2000, 1, 1, tzinfo=timezone.utc)
        )
    with pytest.raises(NotFoundError):
        service.archive_goal("missing", datetime(2000, 1, 1, tzinfo=timezone.utc))


def test_stale_beats_smart_validation_and_draft_beats_stale(service: CoachService) -> None:
    stale = datetime(2000, 1, 1, tzinfo=timezone.utc)
    goal = _goal(service)
    with pytest.raises(ConflictError, match="reload"):
        service.update_goal(goal.id, GoalChanges(deadline=date(2020, 1, 1)), stale)
    with pytest.raises(ValidationFailedError, match="Time-bound"):
        service.update_goal(goal.id, GoalChanges(deadline=date(2020, 1, 1)), goal.updated_at)
    draft = service._repo.save_goal(
        replace(service._repo.get_goal(goal.id), id="d1", state=GoalState.DRAFT, updated_at=None)
    )
    with pytest.raises(GoalNotFormattedError):
        service.update_goal(draft.id, GoalChanges(title="x"), stale)
    service.archive_goal(goal.id)
    with pytest.raises(ConflictError, match="archived"):
        service.update_goal(goal.id, GoalChanges(title="x"), stale)


def test_a_goal_without_a_version_conflicts_with_any_expected_version(
    service: CoachService,
) -> None:
    service._repo.save_goal(
        replace(service._repo.get_goal(_goal(service).id))
    )  # keep a versioned goal
    legacy_path = service._repo._dir / "goals.json"
    rows = json.loads(legacy_path.read_text("utf-8"))
    rows[0]["updated_at"] = None
    legacy_path.write_text(json.dumps(rows), "utf-8")
    legacy = service._repo.list_goals()[0]
    with pytest.raises(ConflictError, match="reload"):
        service.update_goal(
            legacy.id, GoalChanges(title="x"), datetime(2026, 1, 1, tzinfo=timezone.utc)
        )


def test_a_check_in_whose_done_mark_conflicts_is_not_duplicated_on_retry(
    service: CoachService, monkeypatch: pytest.MonkeyPatch
) -> None:
    goal = service.add_goal(spec(target_value=5))
    real = service._mark_done

    def failing(repo, goal):  # type: ignore[no-untyped-def]
        raise ConflictError("lost the race")

    monkeypatch.setattr(service, "_mark_done", failing)
    with pytest.raises(ConflictError):
        service.check_in(goal.id, 5, idempotency_key="c-1")  # stored, then the done-mark fails
    monkeypatch.setattr(service, "_mark_done", real)
    service.check_in(goal.id, 5, idempotency_key="c-1")
    assert [c.value for c in service._repo.list_check_ins()] == [5.0]
    assert service.get_goal(goal.id).status is GoalStatus.DONE


def test_unkeyed_check_ins_never_match_each_other(service: CoachService) -> None:
    goal = service.add_goal(spec())
    service.check_in(goal.id, 1)
    service.check_in(goal.id, 2)
    assert len(service._repo.list_check_ins()) == 2


def test_a_same_key_retry_during_an_in_flight_call_waits_and_replays(tmp_path: Path) -> None:
    repo = JsonFileRepository(tmp_path)
    started, release = threading.Event(), threading.Event()
    runs: list[int] = []

    def slow(unit, attempt):  # type: ignore[no-untyped-def]
        runs.append(1)
        started.set()
        release.wait(5)
        return {"v": 1}

    results: list[dict] = []
    first = threading.Thread(
        target=lambda: results.append(repo.run_idempotent("t", "k", "fp", slow))
    )
    first.start()
    assert started.wait(5)
    second = threading.Thread(
        target=lambda: results.append(repo.run_idempotent("t", "k", "fp", slow))
    )
    second.start()
    release.set()
    first.join(5)
    second.join(5)
    assert runs == [1]
    assert results == [{"v": 1}, {"v": 1}]
