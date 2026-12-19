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


def test_every_validate_goal_message_maps_to_a_dimension(goal):
    bad = replace(goal, title=" ", unit=" ", target_value=goal.start_value, why=" ")
    past = replace(goal, deadline=goal.start_date)
    far = replace(goal, deadline=date(2030, 1, 1))
    messages = [m for g in (bad, past, far) for m in validate_goal(g, TODAY)]
    assert {dimension_of(m) for m in messages} == set(Dimension)
    with pytest.raises(ValueError, match="unlabelled"):
        dimension_of("Unlabelled problem")
