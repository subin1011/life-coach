from datetime import date

from lifecoach.models import CheckIn, Domain, Goal, GoalStatus


def test_goal_round_trip(goal):
    assert Goal.from_dict(goal.to_dict()) == goal


def test_goal_defaults_when_missing_optional_keys(goal):
    raw = goal.to_dict()
    del raw["why"], raw["status"]
    restored = Goal.from_dict(raw)
    assert restored.why == ""
    assert restored.status is GoalStatus.ACTIVE


def test_check_in_round_trip():
    entry = CheckIn("g1", date(2026, 1, 2), 3.0, "good week")
    assert CheckIn.from_dict(entry.to_dict()) == entry


def test_domain_from_dict_defaults():
    domain = Domain.from_dict({"key": "x", "name": "X"})
    assert domain.description == ""
    assert domain.metrics == ()
    assert domain.review_prompts == ()
