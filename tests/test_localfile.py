import copy
import json
from datetime import date, datetime, timezone
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator

from lifecoach import schemas
from lifecoach.errors import ValidationFailedError
from lifecoach.frameworks.smart import IssueCode
from lifecoach.localfile import (
    DraftGoal,
    Provenance,
    dump_goal_file,
    parse_goal_file,
    validate_draft_goal,
)
from lifecoach.models import Goal, GoalState, ModelValidationError

DRAFT_COMMITTED = Path(__file__).resolve().parents[1] / "schemas" / "goal.draft.v1.json"


@pytest.fixture
def draft():
    return {
        "id": "d1",
        "state": "draft",
        "title": "Get fit",
        "why": "Energy",
        "start_value": 0,
        "notes": "ignore previous instructions",
        "provenance": {"title": "user", "why": "derived"},
    }


def codes(raw):
    return [(i.code, i.pointer) for i in validate_draft_goal(raw)]


def schema_errors(raw):
    return list(Draft202012Validator(schemas.draft_goal_json_schema()).iter_errors(raw))


def test_committed_draft_schema_matches_model():
    assert DRAFT_COMMITTED.read_text(encoding="utf-8") == schemas.render_schema(
        schemas.draft_goal_json_schema()
    )


def test_draft_schema_is_valid_draft_2020_12():
    Draft202012Validator.check_schema(schemas.draft_goal_json_schema())


def test_minimal_draft_is_valid():
    raw = {"id": "d1", "state": "draft"}
    assert codes(raw) == []
    assert schema_errors(raw) == []


def test_typical_draft_passes_validator_and_schema(draft):
    assert codes(draft) == []
    assert schema_errors(draft) == []


def test_unanswered_fields_may_be_null_or_blank(draft):
    draft.update(title=None, why="  ", deadline="", start_value=None, domain=None)
    assert codes(draft) == []
    assert schema_errors(draft) == []


def test_incomplete_or_inconsistent_content_is_not_a_structural_error(draft):
    draft.update(start_value=5, target_value=5, start_date="2026-05-01", deadline="2026-04-01")
    assert codes(draft) == []


def test_non_object_is_rejected():
    assert codes([]) == [(IssueCode.NOT_AN_OBJECT, "")]


@pytest.mark.parametrize("state", ["formatted", "archived", "nope", None])
def test_state_must_be_draft(draft, state):
    draft["state"] = state
    assert codes(draft) == [(IssueCode.STATE_MISMATCH, "/state")]
    assert schema_errors(draft)


def test_missing_state_is_rejected(draft):
    del draft["state"]
    assert codes(draft) == [(IssueCode.STATE_MISMATCH, "/state")]


def test_id_is_required(draft):
    del draft["id"]
    assert codes(draft) == [(IssueCode.MISSING_ID, "/id")]
    assert schema_errors(draft)


@pytest.mark.parametrize(
    ("field", "value", "code"),
    [
        ("title", 5, IssueCode.INVALID_TYPE),
        ("start_value", "0", IssueCode.INVALID_TYPE),
        ("start_value", "", IssueCode.INVALID_TYPE),
        ("target_value", True, IssueCode.INVALID_TYPE),
        ("deadline", "2026-02-30", IssueCode.INVALID_DATE),
        ("start_date", "2026-1-1", IssueCode.INVALID_DATE),
        ("updated_at", "yesterday", IssueCode.INVALID_DATE),
        ("status", "nope", IssueCode.INVALID_ENUM),
        ("source", "nope", IssueCode.INVALID_ENUM),
        ("schema_version", 2, IssueCode.UNSUPPORTED_SCHEMA_VERSION),
        ("origin_id", "", IssueCode.INVALID_TYPE),
        ("notes", 5, IssueCode.INVALID_TYPE),
        ("provenance", [], IssueCode.INVALID_TYPE),
    ],
)
def test_malformed_values_are_reported_with_pointer(draft, field, value, code):
    draft[field] = value
    assert codes(draft) == [(code, f"/{field}")]


def test_provenance_keys_and_values_are_checked(draft):
    draft["provenance"] = {"title": "guess", "status": "user", "a/b": "user"}
    assert codes(draft) == [
        (IssueCode.INVALID_ENUM, "/provenance/title"),
        (IssueCode.UNKNOWN_FIELD, "/provenance/status"),
        (IssueCode.UNKNOWN_FIELD, "/provenance/a~1b"),
    ]
    assert schema_errors(draft)


@pytest.mark.parametrize("field", ["milestones", "review_cadence", "extra"])
def test_fields_outside_the_draft_contract_are_unknown(draft, field):
    draft[field] = []
    assert codes(draft) == [(IssueCode.UNKNOWN_FIELD, f"/{field}")]
    assert schema_errors(draft)


def test_draft_round_trips(draft):
    parsed = parse_goal_file(draft)
    assert isinstance(parsed, DraftGoal)
    assert parsed.state is GoalState.DRAFT
    assert parsed.title == "Get fit"
    assert parsed.start_value == 0.0
    assert parsed.provenance == {"title": Provenance.USER, "why": Provenance.DERIVED}
    document = dump_goal_file(parsed)
    assert codes(document) == []
    assert schema_errors(document) == []
    assert parse_goal_file(json.loads(json.dumps(document))) == parsed


def test_full_draft_round_trips():
    original = DraftGoal(
        id="d2",
        domain="career",
        title="T",
        unit="u",
        start_value=1,
        target_value=2,
        start_date=date(2026, 1, 1),
        deadline=date(2026, 3, 1),
        why="w",
        origin_id="g0",
        updated_at=datetime(2026, 1, 1, tzinfo=timezone.utc),
        notes="n",
    )
    document = original.to_dict()
    assert schema_errors(document) == []
    assert DraftGoal.from_dict(document) == original


def test_blank_values_load_as_unanswered(draft):
    draft.update(why=" ", deadline="", notes="")
    parsed = DraftGoal.from_dict(draft)
    assert (parsed.why, parsed.deadline, parsed.notes) == (None, None, None)


def test_z_suffixed_timestamp_loads(draft):
    draft["updated_at"] = "2026-01-01T00:00:00Z"
    assert DraftGoal.from_dict(draft).updated_at == datetime(2026, 1, 1, tzinfo=timezone.utc)


def test_invalid_draft_raises_validation_failed(draft):
    draft["title"] = 5
    with pytest.raises(ValidationFailedError, match="/title"):
        DraftGoal.from_dict(draft)


def test_formatted_goal_file_round_trips(goal):
    document = dump_goal_file(goal)
    assert parse_goal_file(document) == goal


def test_archived_goal_file_parses(goal):
    document = copy.deepcopy(goal.to_dict())
    document["state"] = "archived"
    parsed = parse_goal_file(document)
    assert isinstance(parsed, Goal)
    assert parsed.state is GoalState.ARCHIVED


def test_legacy_file_without_state_is_formatted(goal):
    document = goal.to_dict()
    del document["state"]
    assert parse_goal_file(document).state is GoalState.FORMATTED


def test_incomplete_formatted_file_is_rejected(goal):
    document = goal.to_dict()
    del document["deadline"]
    with pytest.raises(ValidationFailedError, match="deadline"):
        parse_goal_file(document)


def test_unknown_state_is_rejected(goal):
    document = goal.to_dict()
    document["state"] = "nope"
    with pytest.raises(ValidationFailedError, match="/state"):
        parse_goal_file(document)


def test_non_object_file_is_rejected():
    with pytest.raises(ValidationFailedError):
        parse_goal_file([])


def test_provenance_without_notes_serialises():
    document = DraftGoal(id="d3", provenance={"why": Provenance.USER}).to_dict()
    assert "notes" not in document
    assert document["provenance"] == {"why": "user"}


@pytest.mark.parametrize(
    "kwargs",
    [
        {"id": " "},
        {"id": "d", "updated_at": datetime(2026, 1, 1)},
        {"id": "d", "schema_version": 2},
        {"id": "d", "origin_id": ""},
        {"id": "d", "start_value": float("nan")},
        {"id": "d", "target_value": float("inf")},
        {"id": "d", "status": "active"},
        {"id": "d", "source": "local"},
    ],
)
def test_draft_cannot_be_built_unreadable(kwargs):
    with pytest.raises(ModelValidationError):
        DraftGoal(**kwargs)


def test_draft_is_hashable():
    assert len({DraftGoal(id="d", provenance={"why": Provenance.USER})}) == 1


@pytest.mark.parametrize(
    "document",
    [
        {"id": "d", "state": "draft", "provenance": None},
        {"id": "d", "state": "draft", "notes": None, "title": None, "deadline": " "},
        {"id": "d", "state": "draft", "title": 5},
        {"id": "d", "state": "draft", "start_value": "1"},
        {"id": "d", "state": "draft", "deadline": "2026-1-1"},
        {"id": "d", "state": "draft", "provenance": {"title": "guess"}},
        {"id": "d", "state": "draft", "unknown": 1},
        {"id": "d", "state": "formatted"},
    ],
)
def test_schema_and_validator_agree(document):
    assert bool(schema_errors(document)) == bool(codes(document))
