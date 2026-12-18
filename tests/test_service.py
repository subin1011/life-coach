from dataclasses import replace
from datetime import date

import pytest

from lifecoach.domains import DomainRegistry
from lifecoach.dto import CheckInOut, DomainOut, GoalOut, ProgressOut, ReviewOut, SourceInfo
from lifecoach.errors import GoalNotFormattedError, NotFoundError, ValidationFailedError
from lifecoach.models import GoalSource, GoalState, GoalStatus, Pace
from lifecoach.service import CoachService, GoalSpec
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
