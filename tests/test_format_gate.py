"""T25: every coach tool refuses a goal whose state is not ``formatted`` (gate on state)."""

from dataclasses import replace
from datetime import date

import pytest

from lifecoach.errors import GoalNotFormattedError, NotFoundError
from lifecoach.localfile import DraftGoal
from lifecoach.models import GoalState
from lifecoach.service import CoachService, GoalChanges, GoalSpec
from lifecoach.storage import LocalGoalStore
from lifecoach.storage.base import GoalQuery


@pytest.fixture
def store(service: CoachService) -> LocalGoalStore:
    assert isinstance(service._repo, LocalGoalStore)  # noqa: SLF001
    return service._repo  # noqa: SLF001


@pytest.fixture(params=["incomplete", "complete"])
def draft_id(request, service: CoachService, store: LocalGoalStore) -> str:
    """A draft of each shape: an incomplete DraftGoal, and a full Goal still in state draft."""
    if request.param == "incomplete":
        return store.save_draft(DraftGoal(id="d1", title="Get fit")).id
    spec = GoalSpec("career", "Get promoted", "steps", 10, date(2026, 4, 15), 0, "Growth")
    made = service.add_goal(spec)
    return store.save_goal(replace(store.get_goal(made.id), state=GoalState.DRAFT)).id


def test_every_tool_refuses_a_draft(service: CoachService, draft_id: str) -> None:
    calls = [
        lambda: service.get_goal(draft_id),
        lambda: service.update_goal(draft_id, GoalChanges(title="New")),
        lambda: service.archive_goal(draft_id),
        lambda: service.check_in(draft_id, 1),
        lambda: service.progress(draft_id),
        lambda: service.plan_milestones(draft_id),
    ]
    for call in calls:
        with pytest.raises(GoalNotFormattedError, match="format it first"):
            call()


def test_unknown_id_is_still_not_found(service: CoachService) -> None:
    with pytest.raises(NotFoundError):
        service.get_goal("nope")


def test_drafts_stay_out_of_listings_reports_and_reviews(
    service: CoachService, draft_id: str
) -> None:
    assert service.list_goals().items == ()
    assert service.reports() == []
    review = service.weekly_review()
    assert review.reports == ()
    assert review.streak_weeks == 0


def test_query_excludes_drafts_even_with_archived_included(store, draft_id: str) -> None:
    assert store.query_goals(GoalQuery(include_archived=True)).items == ()


def test_is_draft(store: LocalGoalStore, draft_id: str) -> None:
    assert store.is_draft(draft_id)
    assert not store.is_draft("missing")
