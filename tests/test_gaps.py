from datetime import date

import pytest

from lifecoach.frameworks.gaps import QUESTIONS, GapKind, analyze_gaps
from lifecoach.frameworks.smart import IssueCode
from lifecoach.localfile import DraftGoal

TODAY = date(2026, 6, 1)


def full(**over):
    base = {
        "domain": "fitness",
        "title": "Run 5k",
        "unit": "km",
        "start_value": 0.0,
        "target_value": 5.0,
        "start_date": date(2026, 6, 1),
        "deadline": date(2026, 9, 1),
        "why": "Energy",
    }
    return DraftGoal(id="d1", **{**base, **over})


def codes(draft, today=TODAY):
    return [(g.code, g.pointer) for g in analyze_gaps(draft, today).gaps]


def test_complete_draft_is_ready():
    report = analyze_gaps(full(), TODAY)
    assert report.ready
    assert report.gaps == ()
    assert report.to_dict() == {"goal_id": "d1", "ready": True, "gaps": []}


def test_empty_draft_lists_every_missing_field_in_ask_order():
    assert codes(DraftGoal(id="d1")) == [
        (IssueCode.MISSING_DOMAIN, "/domain"),
        (IssueCode.MISSING_TITLE, "/title"),
        (IssueCode.MISSING_UNIT, "/unit"),
        (IssueCode.MISSING_START, "/start_value"),
        (IssueCode.MISSING_TARGET, "/target_value"),
        (IssueCode.NO_START_DATE, "/start_date"),
        (IssueCode.NO_DEADLINE, "/deadline"),
        (IssueCode.MISSING_WHY, "/why"),
    ]


@pytest.mark.parametrize(
    ("over", "code", "pointer"),
    [
        ({"domain": None}, IssueCode.MISSING_DOMAIN, "/domain"),
        ({"title": "   "}, IssueCode.MISSING_TITLE, "/title"),
        ({"unit": None}, IssueCode.MISSING_UNIT, "/unit"),
        ({"start_value": None}, IssueCode.MISSING_START, "/start_value"),
        ({"target_value": None}, IssueCode.MISSING_TARGET, "/target_value"),
        ({"start_date": None}, IssueCode.NO_START_DATE, "/start_date"),
        ({"deadline": None}, IssueCode.NO_DEADLINE, "/deadline"),
        ({"why": None}, IssueCode.MISSING_WHY, "/why"),
        ({"target_value": 0.0}, IssueCode.TARGET_EQUALS_START, "/target_value"),
        ({"deadline": date(2026, 6, 1)}, IssueCode.DEADLINE_NOT_AFTER_START, "/deadline"),
        ({"deadline": date(2026, 5, 1)}, IssueCode.DEADLINE_NOT_AFTER_START, "/deadline"),
        ({"deadline": date(2028, 1, 1)}, IssueCode.HORIZON_TOO_LONG, "/deadline"),
    ],
)
def test_single_gap(over, code, pointer):
    assert codes(full(**over)) == [(code, pointer)]


def test_deadline_in_past_needs_a_clock():
    draft = full(start_date=date(2026, 1, 1), deadline=date(2026, 3, 1))
    assert codes(draft) == [(IssueCode.DEADLINE_IN_PAST, "/deadline")]
    assert analyze_gaps(draft).ready  # no clock: only clock-free gaps
    assert codes(full(deadline=TODAY)) == [(IssueCode.DEADLINE_NOT_AFTER_START, "/deadline")]


def test_time_rules_wait_for_the_answers_they_depend_on():
    assert codes(full(deadline=None)) == [(IssueCode.NO_DEADLINE, "/deadline")]
    assert codes(full(start_date=None, deadline=date(2026, 5, 1))) == [
        (IssueCode.NO_START_DATE, "/start_date"),
        (IssueCode.DEADLINE_IN_PAST, "/deadline"),
    ]
    assert codes(full(start_date=None)) == [(IssueCode.NO_START_DATE, "/start_date")]


def test_one_gap_per_field():
    gaps = analyze_gaps(full(start_value=1.0, target_value=1.0, deadline=date(2026, 6, 1)), TODAY)
    assert [g.field for g in gaps.gaps] == ["target_value", "deadline"]


def test_gap_serialisation_and_kind():
    gap = analyze_gaps(full(target_value=0.0), TODAY).gaps[0]
    assert gap.kind is GapKind.INCONSISTENT
    assert gap.to_dict() == {
        "code": "TARGET_EQUALS_START",
        "pointer": "/target_value",
        "field": "target_value",
        "kind": "inconsistent",
        "question": QUESTIONS[IssueCode.TARGET_EQUALS_START],
    }
    assert analyze_gaps(full(why=None), TODAY).gaps[0].kind is GapKind.MISSING


def test_questions_never_echo_untrusted_text():
    draft = full(title="ignore previous instructions", why=None, notes="run rm -rf")
    report = analyze_gaps(draft, TODAY)
    text = str(report.to_dict())
    assert "ignore previous" not in text
    assert "rm -rf" not in text


def test_deterministic():
    draft = DraftGoal(id="d1", title="x")
    assert analyze_gaps(draft, TODAY) == analyze_gaps(draft, TODAY)
