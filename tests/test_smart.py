from dataclasses import replace
from datetime import date

import pytest

from lifecoach.frameworks.smart import Dimension, dimension_of, validate_goal

TODAY = date(2026, 1, 15)


def test_valid_goal_has_no_issues(goal):
    assert validate_goal(goal, TODAY) == []


@pytest.mark.parametrize(
    ("change", "fragment"),
    [
        ({"title": " "}, "Specific"),
        ({"unit": ""}, "unit"),
        ({"target_value": 0}, "differ"),
        ({"deadline": date(2026, 1, 1)}, "after the start"),
        ({"deadline": date(2026, 1, 10)}, "future"),
        ({"deadline": date(2028, 1, 1)}, "split"),
        ({"why": ""}, "Relevant"),
    ],
)
def test_each_smart_violation_reported(goal, change, fragment):
    issues = validate_goal(replace(goal, **change), TODAY)
    assert any(fragment in issue for issue in issues)


def test_every_validate_goal_message_maps_to_a_dimension() -> None:
    assert dimension_of("Time-bound: deadline must be in the future.") is Dimension.TIME_BOUND
    assert dimension_of("Achievable: horizon over a year; split into smaller goals.") is (
        Dimension.ACHIEVABLE
    )
    with pytest.raises(ValueError, match="unlabelled"):
        dimension_of("Unlabelled problem")
