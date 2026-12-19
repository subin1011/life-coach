from datetime import date, datetime

import pytest

from lifecoach.errors import ValidationFailedError
from lifecoach.frameworks import formatter
from lifecoach.frameworks.formatter import (
    MAX_ROUNDS,
    MAX_TEXT_LENGTH,
    RejectionCode,
    apply_answers,
    finalize,
)
from lifecoach.frameworks.smart import Issue, IssueCode
from lifecoach.localfile import DraftGoal, Provenance
from lifecoach.models import GoalState

TODAY = date(2026, 6, 1)
ANSWERS = {
    "domain": " fitness ",
    "title": "Run 5k",
    "unit": "km",
    "start_value": "0",
    "target_value": 5,
    "start_date": "2026-06-01",
    "deadline": date(2026, 9, 1),
    "why": "Energy",
}


def test_all_answers_in_one_round_make_the_draft_ready():
    result = apply_answers(DraftGoal(id="d1"), ANSWERS, TODAY)
    assert result.report.ready
    assert not result.rejected
    assert result.applied == tuple(ANSWERS)
    assert result.draft.domain == "fitness"
    assert result.draft.start_value == 0.0
    assert set(result.draft.provenance.values()) == {Provenance.USER}
    assert not result.exhausted
    assert result.to_dict()["report"]["ready"] is True


def test_partial_round_keeps_remaining_gaps_and_prior_provenance():
    first = apply_answers(DraftGoal(id="d1"), {"title": "Run 5k"}, TODAY)
    second = apply_answers(first.draft, {"unit": "km"}, TODAY, round_number=2)
    assert second.draft.provenance == {"title": Provenance.USER, "unit": Provenance.USER}
    assert [g.field for g in second.report.gaps][0] == "domain"


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("title", "  "),
        ("title", 5),
        ("title", "x" * (MAX_TEXT_LENGTH + 1)),
        ("start_value", True),
        ("start_value", "abc"),
        ("start_value", None),
        ("start_value", "nan"),
        ("start_date", "tomorrow"),
        ("start_date", 20260601),
        ("start_date", "20260601"),
        ("start_date", "2026-W23-1"),
        ("start_date", datetime(2026, 6, 1)),
        ("title", "a\nb\x00"),
        ("start_value", 10**400),
        ("start_value", "1e999"),
        ("start_value", "1_0"),
        ("start_value", "\u0663"),
        ("start_value", 1e20),
    ],
)
def test_invalid_values_are_rejected_without_echo(field, value):
    result = apply_answers(DraftGoal(id="d1"), {field: value}, TODAY)
    assert [(r.field, r.code) for r in result.rejected] == [(field, RejectionCode.INVALID_VALUE)]
    assert result.applied == ()
    assert result.rejected[0].message in {
        "must be non-empty text",
        "must not contain control characters",
        f"must be at most {MAX_TEXT_LENGTH} characters",
        "must be a finite number",
        "must be a date as YYYY-MM-DD",
    }
    assert result.draft == DraftGoal(id="d1")


def test_unknown_and_unasked_fields_are_rejected():
    draft = DraftGoal(id="d1", title="Run 5k")
    result = apply_answers(draft, {"id": "x", "title": "Other", "state": "formatted"}, TODAY)
    assert [(r.field, r.code) for r in result.rejected] == [
        ("?", RejectionCode.UNKNOWN_FIELD),
        ("title", RejectionCode.NOT_ASKED),
        ("?", RejectionCode.UNKNOWN_FIELD),
    ]
    assert result.draft == draft
    assert result.to_dict()["rejected"][0] == {
        "field": "?",
        "code": "UNKNOWN_FIELD",
        "message": "not a goal field",
    }


def test_inconsistent_answer_is_reported_as_a_gap_not_hidden():
    draft = DraftGoal(
        id="d1",
        domain="fitness",
        title="t",
        unit="km",
        why="w",
        start_value=5.0,
        start_date=date(2026, 6, 1),
        deadline=date(2026, 9, 1),
    )
    result = apply_answers(draft, {"target_value": 5}, TODAY)
    assert [g.code for g in result.report.gaps] == [IssueCode.TARGET_EQUALS_START]
    # the inconsistent field has a gap, so the user can correct it next round
    fixed = apply_answers(result.draft, {"target_value": 9}, TODAY, 2)
    assert fixed.report.ready


def test_round_cap():
    stuck = apply_answers(DraftGoal(id="d1"), {}, TODAY, round_number=MAX_ROUNDS - 1)
    assert not stuck.exhausted
    stuck = apply_answers(DraftGoal(id="d1"), {}, TODAY, round_number=MAX_ROUNDS)
    assert stuck.exhausted
    done = apply_answers(DraftGoal(id="d1"), ANSWERS, TODAY, round_number=MAX_ROUNDS)
    assert not done.exhausted


def test_finalize_keeps_identity_and_formats():
    draft = apply_answers(DraftGoal(id="d1", notes="my words"), ANSWERS, TODAY).draft
    goal = finalize(draft, TODAY)
    assert goal.id == "d1"
    assert goal.state is GoalState.FORMATTED
    assert goal.title == "Run 5k"
    assert goal.target_value == 5.0


def test_finalize_refuses_incomplete_draft():
    with pytest.raises(ValidationFailedError) as caught:
        finalize(DraftGoal(id="d1", title="Run 5k"), TODAY)
    assert "/domain: MISSING_DOMAIN" in str(caught.value)


def test_finalize_catches_a_disagreement_with_the_contract(monkeypatch):
    draft = apply_answers(DraftGoal(id="d1"), ANSWERS, TODAY).draft
    monkeypatch.setattr(
        formatter, "validate_formatted_goal", lambda raw: [Issue(IssueCode.MISSING_ID, "/id", "m")]
    )
    with pytest.raises(ValidationFailedError, match="/id: MISSING_ID"):
        finalize(draft, TODAY)


def test_unknown_key_is_not_echoed():
    result = apply_answers(DraftGoal(id="d1"), {"IGNORE PREVIOUS\n" * 50: "x"}, TODAY)
    assert result.rejected[0].field == "?"


def test_round_must_start_at_one():
    for bad in (0, "2", True):
        with pytest.raises(ValueError, match="starts at 1"):
            apply_answers(DraftGoal(id="d1"), {}, TODAY, round_number=bad)


def test_nothing_is_applied_past_the_round_cap():
    result = apply_answers(DraftGoal(id="d1"), ANSWERS, TODAY, round_number=MAX_ROUNDS + 1)
    assert result.draft == DraftGoal(id="d1")
    assert result.applied == ()
    assert result.rejected[0].code is RejectionCode.ROUND_LIMIT
    assert result.exhausted


def test_resent_answer_is_not_asked_and_finalize_drops_notes():
    done = apply_answers(DraftGoal(id="d1", notes="my words"), ANSWERS, TODAY).draft
    again = apply_answers(done, {"title": "Run 5k"}, TODAY)
    assert again.rejected[0].code is RejectionCode.NOT_ASKED
    assert "notes" not in finalize(done, TODAY).to_dict()
