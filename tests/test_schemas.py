import copy
import dataclasses
import json
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator

from lifecoach import schemas
from lifecoach.frameworks import smart
from lifecoach.frameworks.smart import Issue, IssueCode, validate_formatted_goal
from lifecoach.models import Goal

COMMITTED = Path(__file__).resolve().parents[1] / "schemas" / schemas.GOAL_SCHEMA_FILE


@pytest.fixture
def payload(goal):
    raw = goal.to_dict()
    raw["milestones"] = [{"on": "2026-02-01", "value": 3}, {"on": "2026-04-01", "value": 10}]
    raw["review_cadence"] = "weekly"
    return raw


def codes(raw):
    return [(issue.code, issue.pointer) for issue in validate_formatted_goal(raw)]


def test_committed_schema_matches_model():
    assert COMMITTED.read_text(encoding="utf-8") == schemas.render_goal_schema()


def test_schema_is_a_valid_draft_2020_12_schema():
    Draft202012Validator.check_schema(schemas.goal_json_schema())


def test_every_goal_field_is_in_the_schema():
    properties = schemas.goal_json_schema()["properties"]
    assert {f.name for f in dataclasses.fields(Goal)} <= set(properties)
    assert set(schemas.CONTRACT_ONLY_FIELDS) <= set(properties)


def test_unmapped_goal_field_fails_generation(monkeypatch):
    monkeypatch.setattr(schemas, "_field_schemas", lambda: {})
    with pytest.raises(RuntimeError, match="missing from the schema map"):
        schemas.goal_json_schema()


def test_required_fields_are_those_without_defaults_plus_why():
    required = schemas.goal_json_schema()["required"]
    assert required == [
        "id", "domain", "title", "unit", "start_value", "target_value",
        "start_date", "deadline", "why",
    ]  # fmt: skip


def test_valid_payload_passes_validator_and_schema(payload):
    assert validate_formatted_goal(payload) == []
    assert list(Draft202012Validator(schemas.goal_json_schema()).iter_errors(payload)) == []


def test_goal_to_dict_alone_is_a_valid_formatted_goal(goal):
    assert validate_formatted_goal(goal.to_dict()) == []


def test_legacy_payload_without_new_fields_is_valid(goal):
    raw = {k: v for k, v in goal.to_dict().items() if k in {
        "id", "domain", "title", "unit", "start_value", "target_value",
        "start_date", "deadline", "why", "status",
    }}  # fmt: skip
    assert validate_formatted_goal(raw) == []


def test_non_object_is_rejected():
    assert codes([]) == [(IssueCode.NOT_AN_OBJECT, "")]


@pytest.mark.parametrize(
    ("field", "code"),
    [
        ("id", IssueCode.MISSING_ID),
        ("domain", IssueCode.MISSING_DOMAIN),
        ("title", IssueCode.MISSING_TITLE),
        ("unit", IssueCode.MISSING_UNIT),
        ("why", IssueCode.MISSING_WHY),
        ("start_value", IssueCode.MISSING_START),
        ("target_value", IssueCode.MISSING_TARGET),
        ("start_date", IssueCode.NO_START_DATE),
        ("deadline", IssueCode.NO_DEADLINE),
    ],
)
def test_missing_required_field(payload, field, code):
    del payload[field]
    assert codes(payload) == [(code, f"/{field}")]
    assert list(Draft202012Validator(schemas.goal_json_schema()).iter_errors(payload))


@pytest.mark.parametrize("field", ["title", "why", "deadline"])
def test_blank_or_null_required_field_counts_as_missing(payload, field):
    payload[field] = "  "
    blank = codes(payload)
    payload[field] = None
    assert codes(payload) == blank
    assert blank[0][1] == f"/{field}"


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("title", 5),
        ("start_value", "0"),
        ("target_value", True),
        ("target_value", float("inf")),
        ("schema_version", "1"),
        ("schema_version", True),
        ("origin_id", ""),
        ("origin_id", 7),
        ("milestones", {}),
    ],
)
def test_wrong_type_is_reported_with_pointer(payload, field, value):
    payload[field] = value
    assert (IssueCode.INVALID_TYPE, f"/{field}") in codes(payload)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("start_date", "2026-1-1"),
        ("deadline", "2026-02-30"),
        ("deadline", 20260401),
        ("updated_at", "yesterday"),
        ("updated_at", 5),
        ("updated_at", "2026-01-01T00:00:00"),
    ],
)
def test_invalid_date_or_timestamp(payload, field, value):
    payload[field] = value
    assert (IssueCode.INVALID_DATE, f"/{field}") in codes(payload)


@pytest.mark.parametrize("field", ["status", "source", "state", "review_cadence"])
def test_invalid_enum(payload, field):
    payload[field] = "nope"
    assert codes(payload) == [(IssueCode.INVALID_ENUM, f"/{field}")]


def test_target_equal_to_start(payload):
    payload["target_value"] = payload["start_value"]
    assert codes(payload) == [(IssueCode.TARGET_EQUALS_START, "/target_value")]


def test_deadline_not_after_start(payload):
    payload["deadline"] = payload["start_date"]
    payload["milestones"] = []
    assert codes(payload) == [(IssueCode.DEADLINE_NOT_AFTER_START, "/deadline")]


@pytest.mark.parametrize("version", [0, 2])
def test_unsupported_schema_version(payload, version):
    payload["schema_version"] = version
    assert codes(payload) == [(IssueCode.UNSUPPORTED_SCHEMA_VERSION, "/schema_version")]


def test_unknown_field_is_flagged_and_pointer_is_escaped(payload):
    payload["a/b~c"] = 1
    assert codes(payload) == [(IssueCode.UNKNOWN_FIELD, "/a~1b~0c")]


def test_milestone_problems_carry_nested_pointers(payload):
    payload["milestones"] = [
        "oops",
        {"on": "2025-12-31", "value": 1},
        {"on": "2026-05-01", "value": 1},
        {"on": "bad", "value": "x", "extra": 1},
    ]
    assert codes(payload) == [
        (IssueCode.INVALID_TYPE, "/milestones/0"),
        (IssueCode.MILESTONE_OUT_OF_RANGE, "/milestones/1/on"),
        (IssueCode.MILESTONE_OUT_OF_RANGE, "/milestones/2/on"),
        (IssueCode.UNKNOWN_FIELD, "/milestones/3/extra"),
        (IssueCode.INVALID_TYPE, "/milestones/3/value"),
        (IssueCode.INVALID_DATE, "/milestones/3/on"),
    ]


def test_milestone_window_unchecked_when_dates_are_unusable(payload):
    del payload["deadline"]
    assert codes(payload) == [(IssueCode.NO_DEADLINE, "/deadline")]


def test_issue_serialises_to_primitives():
    issue = Issue(IssueCode.NO_DEADLINE, "/deadline", "deadline is required")
    assert issue.to_dict() == {
        "code": "NO_DEADLINE",
        "pointer": "/deadline",
        "message": "deadline is required",
    }


def test_aware_timestamp_and_origin_are_accepted(payload):
    payload["updated_at"] = "2026-01-02T03:04:05+00:00"
    payload["origin_id"] = "01ABC"
    assert validate_formatted_goal(payload) == []


def test_write_schemas_and_main_round_trip(tmp_path, capsys):
    assert schemas.main([str(tmp_path / "out")]) == 0
    written = tmp_path / "out" / schemas.GOAL_SCHEMA_FILE
    assert json.loads(written.read_text(encoding="utf-8")) == schemas.goal_json_schema()
    assert str(written) in capsys.readouterr().out


def test_main_defaults_to_schemas_directory(tmp_path, monkeypatch):
    monkeypatch.chdir(tmp_path)
    assert schemas.main() == 0
    assert (tmp_path / "schemas" / schemas.GOAL_SCHEMA_FILE).exists()


def test_validator_does_not_mutate_input(payload):
    before = copy.deepcopy(payload)
    validate_formatted_goal(payload)
    assert payload == before


def test_z_suffix_timestamp_is_accepted(payload):
    payload["updated_at"] = "2026-01-02T03:04:05Z"
    assert validate_formatted_goal(payload) == []


def test_validator_tables_match_schema():
    schema = schemas.goal_json_schema()
    assert set(smart._GOAL_KEYS) == set(schema["properties"])
    required = [*smart._REQUIRED_TEXT, *smart._REQUIRED_NUMBERS, *smart._REQUIRED_DATES]
    assert sorted(required) == sorted(schema["required"])
    for name, kind in smart._ENUM_FIELDS.items():
        assert schema["properties"][name]["enum"] == [m.value for m in kind]


STRUCTURAL_FAULTS = [
    ("title", 5), ("start_value", "0"), ("target_value", True), ("status", "nope"),
    ("review_cadence", "daily"), ("schema_version", 2), ("origin_id", ""),
    ("milestones", {}), ("milestones", None), ("milestones", [{"on": "2026-02-01"}]),
    ("milestones", [{"on": "2026-02-01", "value": 1, "x": 1}]), ("extra", 1),
    ("title", "   "), ("start_date", "2026-1-1"),
]  # fmt: skip


@pytest.mark.parametrize(("field", "value"), STRUCTURAL_FAULTS)
def test_schema_rejection_implies_validator_rejection(payload, field, value):
    payload[field] = value
    schema_rejects = bool(
        list(Draft202012Validator(schemas.goal_json_schema()).iter_errors(payload))
    )
    assert schema_rejects
    assert validate_formatted_goal(payload)


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("deadline", "2026-02-30"),
        ("target_value", 0),
        ("deadline", "2026-01-01"),
        ("milestones", [{"on": "2027-01-01", "value": 1}]),
    ],
)
def test_validator_only_rejections_are_the_documented_semantic_rules(payload, field, value):
    payload[field] = value
    payload.setdefault("milestones", [])
    errors = list(Draft202012Validator(schemas.goal_json_schema()).iter_errors(payload))
    assert errors == []
    assert validate_formatted_goal(payload)


def test_huge_integer_is_invalid_type_not_a_crash(payload):
    payload["start_value"] = 10**400
    payload["milestones"] = [{"on": "2026-02-01", "value": -(10**400)}]
    assert codes(payload) == [
        (IssueCode.INVALID_TYPE, "/start_value"),
        (IssueCode.INVALID_TYPE, "/milestones/0/value"),
    ]


def test_lowercase_z_timestamp_is_accepted(payload):
    payload["updated_at"] = "2026-01-02T03:04:05z"
    assert validate_formatted_goal(payload) == []
