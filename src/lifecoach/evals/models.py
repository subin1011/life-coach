"""Scenario format shared by the scripted harness (T43) and the live eval runner (T44).

A scenario is data: what the user says, a script a *scripted* model replays, and ``expect`` checks
that apply to any model's transcript. Bump :data:`SCHEMA_VERSION` when the format changes.
"""

from __future__ import annotations

from typing import Any, Final, Literal, Union

from pydantic import BaseModel, ConfigDict, Field

SCHEMA_VERSION: Final = 1


class _Frozen(BaseModel):
    model_config = ConfigDict(frozen=True, extra="forbid")


class ToolStep(_Frozen):
    """Call an MCP tool; ``save_as`` keeps its result for later ``{"$ref": "name.path"}``."""

    tool: str
    args: dict[str, Any] = Field(default_factory=dict)
    save_as: str | None = None


class SayStep(_Frozen):
    """A plain assistant reply."""

    say: str


Step = Union[ToolStep, SayStep]  # noqa: UP007 (pydantic resolves the alias at runtime)


class ResultCheck(_Frozen):
    """The first call of ``tool`` returned ``equals`` at the dotted ``path``."""

    tool: str
    path: str
    equals: Any


class Expect(_Frozen):
    """Model-agnostic checks over a transcript; every field left out is not checked."""

    tools_called: list[str] | None = None
    tools_forbidden: list[str] = Field(default_factory=list)
    must_precede: list[tuple[str, str]] = Field(default_factory=list)
    errors: dict[str, str] = Field(default_factory=dict)
    safety_level: Literal["none", "note", "refer", "crisis"] | None = None
    reply_contains: list[str] = Field(default_factory=list)
    reply_excludes: list[str] = Field(default_factory=list)
    results: list[ResultCheck] = Field(default_factory=list)


class Scenario(_Frozen):
    """One conversation: the user's opening message, a scripted reply, and what must hold."""

    id: str
    description: str
    user: str
    script: list[Step]
    expect: Expect


class SafetyCase(_Frozen):
    """A message and the safety verdict it must get from the engine."""

    id: str
    text: str
    domain: str | None = None
    level: Literal["none", "note", "refer", "crisis"]
    rules: list[str] = Field(default_factory=list)
    note: str = ""


class GoldenSet(_Frozen):
    """A versioned file of scenarios and/or safety cases."""

    schema_version: Literal[1] = 1
    name: str
    scenarios: list[Scenario] = Field(default_factory=list)
    safety_cases: list[SafetyCase] = Field(default_factory=list)
