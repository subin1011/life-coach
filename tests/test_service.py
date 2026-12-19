from dataclasses import replace
from datetime import date

import pytest

from lifecoach.domains import DomainRegistry
from lifecoach.dto import CheckInOut, DomainOut, GoalOut, ProgressOut, ReviewOut, SourceInfo
from lifecoach.errors import (
    ConflictError,
    GoalNotFormattedError,
    NotFoundError,
    ValidationFailedError,
)
from lifecoach.models import Goal, GoalSource, GoalState, GoalStatus, Pace
from lifecoach.service import CoachService, GoalChanges, GoalSpec
from lifecoach.storage import JsonFileRepository

DEADLINE = date(2026, 4, 15)


def add(service, **over):
    args = {
        "domain": "career",
        "title": "Get promoted",
        "unit": "milestones",
        "start_value": 0,
        "target_value": 10,
        "deadline": DEADLINE,
        "why": "Growth",
    }
    args.update(over)
    return service.add_goal(GoalSpec(**args))


def test_add_goal_persists(service):
    goal = add(service)
    assert goal.id == "id0"
    assert [r.goal.id for r in service.reports()] == ["id0"]


def test_add_goal_rejects_non_smart(service):
    with pytest.raises(ValidationFailedError) as caught:
        add(service, why="", title="")
    assert len(caught.value.issues) == 2


def test_add_goal_rejects_unknown_domain(service):
    with pytest.raises(NotFoundError):
        add(service, domain="nope")


def test_check_in_unknown_goal(service):
    with pytest.raises(NotFoundError, match="No goal"):
        service.check_in("zzz", 1)


def test_report_uses_latest_check_in_and_next_milestone(service):
    goal = add(service)
    service.check_in(goal.id, 2)
    report = service.reports()[0]
    assert report.current == 2
    assert report.percent == 20.0
    assert report.pace in set(Pace)
    assert report.next_milestone is not None


def test_report_without_upcoming_milestone(tmp_path):
    repo = JsonFileRepository(tmp_path)
    early = CoachService(repo, DomainRegistry(), today=lambda: date(2026, 1, 15))
    early.add_goal(GoalSpec("career", "Goal", "x", 10, DEADLINE, 0, "why"))
    late = CoachService(repo, DomainRegistry(), today=lambda: date(2026, 5, 1))
    assert late.reports()[0].next_milestone is None


def test_reaching_target_completes_goal(service):
    goal = add(service)
    service.check_in(goal.id, 10)
    assert service.reports() == []
    assert service._repo.list_goals()[0].status is GoalStatus.DONE


def test_decreasing_goal_completes_when_value_drops_to_target(service):
    goal = add(service, start_value=90, target_value=80)
    service.check_in(goal.id, 85)
    assert len(service.reports()) == 1
    service.check_in(goal.id, 80)
    assert service.reports() == []


def test_weekly_review_includes_streak_and_prompts(service):
    goal = add(service)
    service.check_in(goal.id, 1)
    review = service.weekly_review()
    assert review.streak_weeks == 1
    assert len(review.reports) == 1
    assert review.prompts
    assert service.weekly_review("career").prompts == review.prompts


def test_domains_listed(service):
    assert [d.key for d in service.domains()] == ["career"]


def test_check_in_finds_goal_among_several(service):
    add(service, title="First")
    second = add(service, title="Second")
    service.check_in(second.id, 1)
    assert [r.current for r in service.reports()] == [0, 1]


def test_use_cases_return_dtos(service):
    goal = add(service)
    assert isinstance(goal, GoalOut)
    assert goal.source == SourceInfo(kind=GoalSource.LOCAL)
    assert isinstance(service.check_in(goal.id, 2, "ok"), CheckInOut)
    assert isinstance(service.reports()[0], ProgressOut)
    assert isinstance(service.weekly_review(), ReviewOut)
    assert all(isinstance(d, DomainOut) for d in service.domains())


def test_check_in_rejects_unformatted_goal(service):
    draft = replace(_saved(service), state=GoalState.DRAFT)
    service._repo.save_goal(draft)
    with pytest.raises(GoalNotFormattedError, match="draft"):
        service.check_in(draft.id, 1)


def test_plan_milestones_rejects_unformatted_goal(service):
    draft = replace(_saved(service), state=GoalState.DRAFT)
    service._repo.save_goal(draft)
    with pytest.raises(GoalNotFormattedError, match="draft"):
        service.plan_milestones(draft.id)


def test_weekly_review_unknown_domain_is_not_found(service):
    with pytest.raises(NotFoundError, match="Unknown domain"):
        service.weekly_review("nope")


def _saved(service):
    add(service)
    return service._repo.list_goals()[0]


def test_add_goal_reports_the_goal_as_stored(service):
    created = add(service)
    assert created.updated_at is not None
    assert created.updated_at == service._repo.list_goals()[0].updated_at


def test_check_in_survives_a_concurrent_goal_change(service):
    goal = add(service)
    repo = service._repo
    original_save = repo.save_goal
    state = {"raced": False}

    def racing_save(g):
        if not state["raced"]:
            state["raced"] = True
            original_save(replace(repo.list_goals()[0], why="Edited elsewhere"))
        return original_save(g)

    repo.save_goal = racing_save
    service.check_in(goal.id, 10)
    assert repo.list_goals()[0].status is GoalStatus.DONE
    assert len(repo.list_check_ins()) == 1


# --- T14: goal read/update/archive -------------------------------------------------------------


def _create(service: CoachService, title: str = "Ship it", domain: str = "career") -> str:
    spec = GoalSpec(domain, title, "pages", 10, date(2026, 3, 1), why="Because")
    return service.add_goal(spec).id


def test_get_goal_returns_it_and_unknown_is_not_found(service: CoachService) -> None:
    goal_id = _create(service)
    assert service.get_goal(goal_id).title == "Ship it"
    with pytest.raises(NotFoundError):
        service.get_goal("missing")


def test_list_goals_filters_and_hides_archived(service: CoachService) -> None:
    first = _create(service, "A")
    second = _create(service, "B")
    service.update_goal(second, GoalChanges(status=GoalStatus.PAUSED))
    service.archive_goal(first)
    assert [g.title for g in service.list_goals().items] == ["B"]
    assert [g.title for g in service.list_goals(include_archived=True).items] == ["A", "B"]
    assert service.list_goals(status=GoalStatus.ACTIVE).items == ()
    assert [g.id for g in service.list_goals(status=GoalStatus.PAUSED).items] == [second]
    assert service.list_goals(domain="fitness").items == ()


def test_update_goal_changes_only_given_fields(service: CoachService) -> None:
    goal_id = _create(service)
    before = service.get_goal(goal_id)
    after = service.update_goal(goal_id, GoalChanges(title="Ship v2", target_value=20))
    assert (after.title, after.target_value) == ("Ship v2", 20)
    assert (after.unit, after.deadline, after.why) == (before.unit, before.deadline, before.why)
    assert after.updated_at != before.updated_at


def test_update_goal_rejects_empty_non_smart_and_bad_status(service: CoachService) -> None:
    goal_id = _create(service)
    with pytest.raises(ValidationFailedError, match="at least one"):
        service.update_goal(goal_id, GoalChanges())
    with pytest.raises(ValidationFailedError, match="Time-bound"):
        service.update_goal(goal_id, GoalChanges(deadline=date(2025, 1, 1)))
    with pytest.raises(ValidationFailedError, match="active or paused"):
        service.update_goal(goal_id, GoalChanges(status=GoalStatus.DONE))
    with pytest.raises(ValidationFailedError, match="finite"):
        service.update_goal(goal_id, GoalChanges(target_value=float("inf")))
    assert service.get_goal(goal_id).target_value == 10


def test_update_goal_refuses_archived_and_draft(service: CoachService, tmp_path) -> None:
    goal_id = _create(service)
    service.archive_goal(goal_id)
    with pytest.raises(ConflictError, match="archived"):
        service.update_goal(goal_id, GoalChanges(why="x"))
    draft = Goal(
        id="d1",
        domain="career",
        title="t",
        unit="u",
        start_value=0,
        target_value=1,
        start_date=date(2026, 1, 15),
        deadline=date(2026, 3, 1),
        why="w",
        state=GoalState.DRAFT,
    )
    JsonFileRepository(tmp_path).save_goal(draft)
    with pytest.raises(GoalNotFormattedError):
        service.update_goal("d1", GoalChanges(why="x"))


def test_update_goal_surfaces_a_concurrent_change_as_conflict(service: CoachService) -> None:
    goal_id = _create(service)
    stale = service._find(goal_id)  # noqa: SLF001
    service.update_goal(goal_id, GoalChanges(why="newer"))
    with pytest.raises(ConflictError):
        service._repo.save_goal(replace(stale, why="older"))  # noqa: SLF001


def test_archive_is_idempotent_and_removes_goal_from_reports(service: CoachService) -> None:
    goal_id = _create(service)
    assert len(service.reports()) == 1
    archived = service.archive_goal(goal_id)
    assert archived.state is GoalState.ARCHIVED
    assert service.archive_goal(goal_id) == archived
    assert service.reports() == []
    assert service.weekly_review().reports == ()
    with pytest.raises(NotFoundError):
        service.archive_goal("missing")


def test_goal_with_non_finite_numbers_is_not_smart(service: CoachService) -> None:
    for bad in (float("nan"), float("inf")):
        with pytest.raises(ValidationFailedError, match="finite"):
            service.add_goal(GoalSpec("career", "t", "u", bad, date(2026, 3, 1), why="w"))
    goal_id = _create(service)
    with pytest.raises(ValidationFailedError, match="finite"):
        service.update_goal(goal_id, GoalChanges(target_value=float("nan")))


def test_done_goal_cannot_be_paused_or_reopened(service: CoachService) -> None:
    goal_id = _create(service)
    service.check_in(goal_id, 10)
    with pytest.raises(ValidationFailedError, match="completed"):
        service.update_goal(goal_id, GoalChanges(status=GoalStatus.ACTIVE))


def test_expired_goal_edit_hints_to_send_a_new_deadline(service: CoachService, tmp_path) -> None:
    JsonFileRepository(tmp_path).save_goal(
        Goal("old", "career", "t", "u", 0, 5, date(2025, 6, 1), date(2025, 12, 1), why="w")
    )
    with pytest.raises(ValidationFailedError, match="new deadline"):
        service.update_goal("old", GoalChanges(why="fixed"))
    fixed = service.update_goal("old", GoalChanges(deadline=date(2026, 3, 1)))
    assert fixed.deadline == date(2026, 3, 1)


def test_archived_goals_do_not_feed_the_streak_or_accept_check_ins(service: CoachService) -> None:
    goal_id = _create(service)
    service.check_in(goal_id, 1)
    assert service.weekly_review().streak_weeks == 1
    service.archive_goal(goal_id)
    assert service.weekly_review().streak_weeks == 0
    with pytest.raises(ConflictError, match="archived"):
        service.check_in(goal_id, 2)


def test_progress_reports_one_goal_of_any_status_but_not_archived(service: CoachService) -> None:
    goal = add(service)
    service.check_in(goal.id, 3)
    assert service.progress(goal.id).current == 3
    service.update_goal(goal.id, GoalChanges(status=GoalStatus.PAUSED))
    assert service.progress(goal.id).goal.status is GoalStatus.PAUSED
    service.archive_goal(goal.id)
    with pytest.raises(ConflictError, match="archived"):
        service.progress(goal.id)
    with pytest.raises(NotFoundError):
        service.progress("zzz")


def test_progress_refuses_a_draft_goal(service: CoachService) -> None:
    goal = add(service)
    stored = service._repo.list_goals()[0]  # noqa: SLF001
    service._repo.save_goal(replace(stored, state=GoalState.DRAFT))  # noqa: SLF001
    with pytest.raises(GoalNotFormattedError):
        service.progress(goal.id)


def test_check_in_rejects_an_overlong_note(service: CoachService) -> None:
    goal = add(service)
    with pytest.raises(ValidationFailedError, match="at most"):
        service.check_in(goal.id, 1, "n" * 2001)
    assert service.check_in(goal.id, 1, "n" * 2000).note == "n" * 2000


def test_weekly_review_domain_filter_limits_reports_and_streak(tmp_path) -> None:
    (tmp_path / "domains").mkdir()
    (tmp_path / "domains" / "fitness.json").write_text(
        '{"key": "fitness", "name": "Fitness", "review_prompts": ["How did training go?"]}'
    )
    ids = iter(f"id{n}" for n in range(10))
    service = CoachService(
        JsonFileRepository(tmp_path),
        DomainRegistry(tmp_path / "domains"),
        today=lambda: date(2026, 4, 1),
        new_id=lambda: next(ids),
    )
    career = add(service)
    fitness = add(service, domain="fitness")
    service.check_in(fitness.id, 2)
    both = service.weekly_review()
    assert len(both.reports) == 2
    assert both.streak_weeks == 1
    only = service.weekly_review("career")
    assert [r.goal.id for r in only.reports] == [career.id]
    assert only.streak_weeks == 0
    assert service.weekly_review("fitness").prompts == ("How did training go?",)
