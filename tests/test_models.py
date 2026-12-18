from datetime import UTC, date, datetime

import pytest

from lifecoach.models import (
    CheckIn,
    Domain,
    Goal,
    GoalSource,
    GoalState,
    GoalStatus,
    ModelValidationError,
)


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


NEW_FIELDS = ("source", "state", "schema_version", "origin_id", "updated_at")


def test_legacy_goal_payload_gets_backward_compatible_defaults(goal):
    raw = goal.to_dict()
    for key in NEW_FIELDS:
        del raw[key]
    restored = Goal.from_dict(raw)
    assert restored.source is GoalSource.LOCAL
    assert restored.state is GoalState.FORMATTED
    assert restored.schema_version == 1
    assert restored.origin_id is None
    assert restored.updated_at is None
    assert restored == goal


def test_new_fields_round_trip_losslessly(goal):
    full = Goal(
        **{
            **goal.__dict__,
            "source": GoalSource.CLOUD,
            "state": GoalState.DRAFT,
            "origin_id": "01ORIGIN",
            "updated_at": datetime(2026, 1, 2, 3, 4, 5, tzinfo=UTC),
        }
    )
    assert Goal.from_dict(full.to_dict()) == full
    assert full.to_dict()["updated_at"] == "2026-01-02T03:04:05+00:00"


@pytest.mark.parametrize(
    ("field", "value"),
    [
        ("source", "mars"),
        ("state", "deleted"),
        ("source", None),
        ("schema_version", 0),
        ("schema_version", 2),
        ("schema_version", "1"),
        ("schema_version", True),
        ("origin_id", ""),
        ("origin_id", 5),
        ("updated_at", "yesterday"),
        ("updated_at", 12),
        ("updated_at", "2026-01-02T03:04:05"),
    ],
)
def test_invalid_values_raise_typed_error(goal, field, value):
    raw = {**goal.to_dict(), field: value}
    with pytest.raises(ModelValidationError) as caught:
        Goal.from_dict(raw)
    assert caught.value.field == field
    assert isinstance(caught.value, ValueError)


def test_enum_error_lists_allowed_values(goal):
    with pytest.raises(ModelValidationError, match="cloud, local"):
        Goal.from_dict({**goal.to_dict(), "source": "mars"})


def test_constructor_rejects_invalid_provenance(goal):
    with pytest.raises(ModelValidationError):
        Goal(**{**goal.__dict__, "schema_version": 9})
    with pytest.raises(ModelValidationError):
        Goal(**{**goal.__dict__, "origin_id": ""})


def test_constructor_rejects_wrong_types_and_naive_timestamp(goal):
    for field, value in (
        ("source", "cloud"),
        ("state", "draft"),
        ("status", "active"),
        ("updated_at", datetime(2026, 1, 2)),
    ):
        with pytest.raises(ModelValidationError) as caught:
            Goal(**{**goal.__dict__, field: value})
        assert caught.value.field == field


def test_invalid_status_raises_typed_error(goal):
    with pytest.raises(ModelValidationError) as caught:
        Goal.from_dict({**goal.to_dict(), "status": "finished"})
    assert caught.value.field == "status"


def test_unset_optional_fields_serialise_as_null(goal):
    raw = goal.to_dict()
    assert raw["origin_id"] is None
    assert raw["updated_at"] is None
