"""JSON Schema for the canonical formatted-goal contract, generated from the model.

The committed copy lives in ``schemas/goal.v1.json`` and is rewritten by ``make schemas``.
A drift test fails when the model and the committed file diverge.
"""

from __future__ import annotations

import dataclasses
import json
from enum import Enum
from pathlib import Path
from typing import Any

from lifecoach.dto import OUTPUT_MODELS
from lifecoach.localfile import (
    DRAFT_CONTENT_FIELDS,
    DRAFT_SCHEMA_FILE,
    DRAFT_SCHEMA_ID,
    Provenance,
)
from lifecoach.models import (
    GOAL_SCHEMA_VERSION,
    Goal,
    GoalSource,
    GoalState,
    GoalStatus,
    ReviewCadence,
)

GOAL_SCHEMA_FILE = "goal.v1.json"
GOAL_SCHEMA_ID = "urn:lifecoach:schema:goal:v1"
DTO_SCHEMA_DIR = "dto"
DATE_PATTERN = r"^[0-9]{4}-[0-9]{2}-[0-9]{2}$"
TEXT_PATTERN = r"\S"  # at least one non-whitespace character

# Contract fields that are not (yet) stored on the Goal dataclass.
CONTRACT_ONLY_FIELDS = ("milestones", "review_cadence")
# Present on the dataclass with a default, but mandatory for a formatted goal.
REQUIRED_WHEN_FORMATTED = ("why",)


def _enum_values(kind: type[Enum]) -> list[str]:
    return [member.value for member in kind]


def _text() -> dict[str, Any]:
    return {"type": "string", "minLength": 1, "pattern": TEXT_PATTERN}


def _number() -> dict[str, Any]:
    return {"type": "number"}


def _date() -> dict[str, Any]:
    return {"type": "string", "pattern": DATE_PATTERN}


def _choice(kind: type[Enum]) -> dict[str, Any]:
    return {"enum": _enum_values(kind)}


def _field_schemas() -> dict[str, dict[str, Any]]:
    """Schema for every Goal field; generation fails if the model gains an unmapped field."""
    return {
        "id": _text(),
        "domain": _text(),
        "title": _text(),
        "unit": _text(),
        "start_value": _number(),
        "target_value": _number(),
        "start_date": _date(),
        "deadline": _date(),
        "why": _text(),
        "status": _choice(GoalStatus),
        "source": _choice(GoalSource),
        "state": _choice(GoalState),
        "schema_version": {"type": "integer", "minimum": 1, "maximum": GOAL_SCHEMA_VERSION},
        "origin_id": {"type": ["string", "null"], "minLength": 1},
        "updated_at": {"type": ["string", "null"], "format": "date-time"},
    }


def _contract_only_schemas() -> dict[str, dict[str, Any]]:
    milestone = {
        "type": "object",
        "properties": {"on": _date(), "value": _number()},
        "required": ["on", "value"],
        "additionalProperties": False,
    }
    return {
        "milestones": {"type": "array", "items": milestone},
        "review_cadence": _choice(ReviewCadence),
    }


def _model_fields() -> list[dataclasses.Field[Any]]:
    return list(dataclasses.fields(Goal))


def _required(fields: list[dataclasses.Field[Any]]) -> list[str]:
    no_default = [
        f.name
        for f in fields
        if f.default is dataclasses.MISSING and f.default_factory is dataclasses.MISSING
    ]
    return no_default + [name for name in REQUIRED_WHEN_FORMATTED if name not in no_default]


def goal_json_schema() -> dict[str, Any]:
    """Build the formatted-goal JSON Schema (draft 2020-12) from the Goal model."""
    fields = _model_fields()
    mapped = _field_schemas()
    unmapped = [f.name for f in fields if f.name not in mapped]
    if unmapped:
        raise RuntimeError(f"Goal fields missing from the schema map: {', '.join(unmapped)}")
    properties = {f.name: mapped[f.name] for f in fields}
    properties.update(_contract_only_schemas())
    return {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "$id": GOAL_SCHEMA_ID,
        "title": "Formatted goal",
        "description": (
            "Structural contract. validate_formatted_goal is a strict superset: it also rejects "
            "impossible calendar dates, target equal to start, deadline not after start and "
            "milestones outside the start..deadline window."
        ),
        "type": "object",
        "properties": properties,
        "required": _required(fields),
        "additionalProperties": False,
    }


def _draft_field(name: str) -> dict[str, Any]:
    """Relax one goal field for a draft: ``null`` means unanswered, blank text means unanswered."""
    if name in ("start_value", "target_value"):
        return {"type": ["number", "null"]}
    if name in ("start_date", "deadline"):
        return {"type": ["string", "null"], "pattern": r"^(\s*|[0-9]{4}-[0-9]{2}-[0-9]{2})$"}
    return {"type": ["string", "null"]}


def draft_goal_json_schema() -> dict[str, Any]:
    """Build the ``draft.v1`` JSON Schema (draft 2020-12) for a local draft goal file."""
    goal = _field_schemas()
    properties: dict[str, Any] = {"id": goal["id"], "state": {"const": GoalState.DRAFT.value}}
    for name in ("schema_version", "source", "status", "origin_id", "updated_at"):
        properties[name] = goal[name]
    for name in DRAFT_CONTENT_FIELDS:
        properties[name] = _draft_field(name)
    properties["notes"] = {"type": ["string", "null"]}
    properties["provenance"] = {
        "type": ["object", "null"],
        "properties": {name: _choice(Provenance) for name in DRAFT_CONTENT_FIELDS},
        "additionalProperties": False,
    }
    return {
        "$schema": "https://json-schema.org/draft/2020-12/schema",
        "$id": DRAFT_SCHEMA_ID,
        "title": "Draft goal",
        "description": (
            "A goal the user has started but the formatter has not completed. Only id and state "
            "are required; null or absent means not answered yet. Structural contract: "
            "validate_draft_goal is the authority and also rejects impossible calendar dates."
        ),
        "type": "object",
        "properties": properties,
        "required": ["id", "state"],
        "additionalProperties": False,
    }


def render_goal_schema() -> str:
    """Serialise the goal schema exactly as it is committed (stable key order, newline)."""
    return json.dumps(goal_json_schema(), indent=2) + "\n"


def dto_json_schemas() -> dict[str, dict[str, Any]]:
    """JSON Schema (output shape) for every output DTO, keyed by file name."""
    schemas: dict[str, dict[str, Any]] = {}
    for model in OUTPUT_MODELS:
        schema = model.model_json_schema(mode="serialization")
        schema["$id"] = f"urn:lifecoach:schema:dto:{model.__name__}:v1"
        schemas[f"{model.__name__}.v1.json"] = schema
    return schemas


def render_schema(schema: dict[str, Any]) -> str:
    """Serialise a schema exactly as it is committed (stable key order, newline)."""
    return json.dumps(schema, indent=2) + "\n"


def write_schemas(directory: Path) -> list[Path]:
    """Write every schema into ``directory`` and return the files written."""
    files = {
        GOAL_SCHEMA_FILE: render_goal_schema(),
        DRAFT_SCHEMA_FILE: render_schema(draft_goal_json_schema()),
    }
    files.update({f"{DTO_SCHEMA_DIR}/{n}": render_schema(s) for n, s in dto_json_schemas().items()})
    written = []
    for name, text in files.items():
        target = directory / name
        target.parent.mkdir(parents=True, exist_ok=True)
        target.write_text(text, encoding="utf-8")
        written.append(target)
    return written


def main(argv: list[str] | None = None) -> int:
    """Entry point for ``make schemas``: ``[directory]`` defaults to ``schemas``."""
    args = list(argv or [])
    directory = Path(args[0]) if args else Path("schemas")
    for path in write_schemas(directory):
        print(f"wrote {path}")
    return 0
