from dataclasses import replace
from datetime import date

import pytest

from lifecoach.frameworks.smart import validate_goal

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
