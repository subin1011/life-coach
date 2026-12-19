import json
from dataclasses import replace
from datetime import date, datetime, timezone
from pathlib import Path

import pytest
from jsonschema import Draft202012Validator
from pydantic import ValidationError

from lifecoach import dto, errors, schemas
from lifecoach.errors import CoachError, ErrorCode
from lifecoach.models import Domain, GoalSource, Milestone
from lifecoach.service import GoalSpec

COMMITTED = Path(__file__).resolve().parents[1] / "schemas" / schemas.DTO_SCHEMA_DIR


def test_goal_out_maps_every_field(goal):
    out = dto.goal_out(goal)
    assert out.id == "g1"
    assert out.source == dto.SourceInfo(kind=GoalSource.LOCAL, origin_id=None)
    assert out.updated_at is None


def test_goal_out_keeps_provenance_and_timestamp(goal):
    stamp = datetime(2026, 1, 2, tzinfo=timezone.utc)
    out = dto.goal_out(replace(goal, source=GoalSource.CLOUD, origin_id="o1", updated_at=stamp))
    assert out.source == dto.SourceInfo(kind=GoalSource.CLOUD, origin_id="o1")
    assert out.updated_at == stamp


def test_milestone_and_domain_mapping():
    assert dto.milestone_out(Milestone(date(2026, 2, 1), 3.0)) == dto.MilestoneOut(
        on=date(2026, 2, 1), value=3.0
    )
    domain = dto.domain_out(Domain("k", "N", "d", ("m",), ("p",)))
    assert domain.metrics == ("m",)
    assert domain.review_prompts == ("p",)


def test_dtos_are_frozen_and_strict():
    out = dto.MilestoneOut(on=date(2026, 2, 1), value=1)
    with pytest.raises(ValidationError, match="frozen"):
        out.value = 2  # type: ignore[misc]
    with pytest.raises(ValidationError, match="extra"):
        dto.MilestoneOut(on=date(2026, 2, 1), value=1, extra=1)  # type: ignore[call-arg]


def test_reminder_is_content_free():
    assert set(dto.ReminderOut.model_fields) == {"goal_id", "kind", "due_on"}


def test_untrusted_text_fields_are_marked_in_schema():
    props = dto.GoalOut.model_json_schema(mode="serialization")["properties"]
    marked = {n for n, p in props.items() if p.get(dto.UNTRUSTED_MARKER)}
    assert marked == {"title", "unit", "why"}
    note = dto.CheckInOut.model_json_schema()["properties"]["note"]
    assert note[dto.UNTRUSTED_MARKER] is True


ALL_ERRORS = [
    errors.GoalNotFormattedError,
    errors.NotFoundError,
    errors.ForbiddenError,
    errors.RateLimitedError,
    errors.ConflictError,
    errors.UnauthenticatedError,
    errors.StoreNotConfiguredError,
    errors.SourceRequiredError,
]


def test_every_error_code_has_exactly_one_exception():
    classes = [*ALL_ERRORS, errors.ValidationFailedError]
    assert sorted(c.code for c in classes) == sorted(ErrorCode)
    assert len(ErrorCode) == 9


@pytest.mark.parametrize("cls", ALL_ERRORS)
def test_error_maps_to_error_out(cls):
    out = dto.error_out(cls("boom"))
    assert (out.code, out.message, out.issues) == (cls.code, "boom", ())
    assert isinstance(cls("x"), CoachError)


def test_validation_failed_carries_issues():
    out = dto.error_out(errors.ValidationFailedError(["a", "b"]))
    assert out.code is ErrorCode.VALIDATION_FAILED
    assert out.message == "a; b"
    assert out.issues == ("a", "b")


def test_error_codes_documented():
    text = (Path(__file__).resolve().parents[1] / "docs" / "ERRORS.md").read_text()
    assert all(code.value in text for code in ErrorCode)


def test_dto_schemas_are_valid_and_cover_every_model():
    found = schemas.dto_json_schemas()
    assert len(found) == len(dto.OUTPUT_MODELS)
    for schema in found.values():
        Draft202012Validator.check_schema(schema)


@pytest.mark.parametrize("name", sorted(schemas.dto_json_schemas()))
def test_committed_dto_schema_has_not_drifted(name):
    expected = schemas.render_schema(schemas.dto_json_schemas()[name])
    assert (COMMITTED / name).read_text(encoding="utf-8") == expected


def test_no_stray_committed_dto_schemas():
    assert {p.name for p in COMMITTED.glob("*.json")} == set(schemas.dto_json_schemas())


def test_service_output_validates_against_its_schema(service):
    goal = service.add_goal(GoalSpec("career", "Goal", "x", 10, date(2026, 4, 15), 0, "why"))
    service.check_in(goal.id, 2)
    payload = json.loads(service.reports()[0].model_dump_json())
    schema = schemas.dto_json_schemas()["ProgressOut.v1.json"]
    assert list(Draft202012Validator(schema).iter_errors(payload)) == []


EXPECTED_UNTRUSTED = {
    "GoalOut": {"title", "unit", "why"},
    "CheckInOut": {"note"},
    "ReviewOut": {"prompts"},
    "AnswerOut": {"value"},
    "DraftOut": {"notes"},
    "DomainOut": {"name", "description", "metrics", "review_prompts"},
    "DataExportOut": {"drafts"},
    "ReminderItemOut": {"message"},
    "NudgeOut": {"message"},
}


def _marked(prop):
    items = prop.get("items", {})
    return bool(prop.get(dto.UNTRUSTED_MARKER) or items.get(dto.UNTRUSTED_MARKER))


@pytest.mark.parametrize("model", dto.OUTPUT_MODELS, ids=lambda m: m.__name__)
def test_untrusted_marker_exactly_on_user_text(model):
    props = model.model_json_schema(mode="serialization")["properties"]
    marked = {name for name, prop in props.items() if _marked(prop)}
    assert marked == EXPECTED_UNTRUSTED.get(model.__name__, set())


def test_serialization_schema_lists_defaulted_fields_as_required():
    assert "origin_id" in dto.SourceInfo.model_json_schema(mode="serialization")["required"]


@pytest.mark.parametrize("value", [float("nan"), float("inf")])
def test_check_in_rejects_non_finite(service, value):
    goal = service.add_goal(GoalSpec("career", "Goal", "x", 10, date(2026, 4, 15), 0, "why"))
    with pytest.raises(errors.ValidationFailedError, match="finite"):
        service.check_in(goal.id, value)
