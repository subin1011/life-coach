"""The model side of the harness: a protocol and the deterministic scripted implementation."""

from __future__ import annotations

from collections.abc import Sequence
from dataclasses import dataclass
from datetime import date, timedelta
from typing import Any, Protocol

from lifecoach.evals.models import SayStep, Step, ToolStep
from lifecoach.evals.paths import lookup


class ScriptError(ValueError):
    """A scenario script is wrong (bad reference), as opposed to a model misbehaving."""


@dataclass(frozen=True)
class ToolAction:
    """The model wants to call a tool."""

    tool: str
    args: dict[str, Any]


@dataclass(frozen=True)
class ReplyAction:
    """The model says something to the user."""

    text: str


@dataclass(frozen=True)
class Done:
    """The model has nothing more to do."""


Action = ToolAction | ReplyAction | Done


@dataclass(frozen=True)
class ToolEvent:
    """A tool call and its outcome. ``error_code`` is the ``ErrorOut`` code, if the call failed."""

    tool: str
    args: dict[str, Any]
    ok: bool
    result: Any
    error_code: str | None = None


@dataclass(frozen=True)
class ReplyEvent:
    """An assistant reply."""

    text: str


Event = ToolEvent | ReplyEvent


class Model(Protocol):
    """Anything that can drive the tools: a script now, a live model in T44."""

    def next_action(self, user: str, transcript: Sequence[Event]) -> Action:
        """The next action given the user's message and everything that happened so far."""


class ScriptedModel:
    """Replays a script. Arguments may hold ``{"$ref": "name.path"}`` and ``{"$days": n}``."""

    def __init__(self, script: Sequence[Step], today: date) -> None:
        """Replay ``script``; ``$days`` resolves against ``today`` so runs are repeatable."""
        self._steps = list(script)
        self._today = today
        self._next = 0
        self._saved: dict[str, Any] = {}
        self._pending: str | None = None

    def next_action(self, user: str, transcript: Sequence[Event]) -> Action:
        """The next scripted step, or :class:`Done` once the script is used up."""
        if self._pending is not None:
            last = transcript[-1]
            self._saved[self._pending] = last.result if isinstance(last, ToolEvent) else None
            self._pending = None
        if self._next >= len(self._steps):
            return Done()
        step = self._steps[self._next]
        self._next += 1
        if isinstance(step, SayStep):
            return ReplyAction(step.say)
        return self._tool_action(step)

    def _tool_action(self, step: ToolStep) -> ToolAction:
        self._pending = step.save_as
        return ToolAction(step.tool, {k: self._resolve(v) for k, v in step.args.items()})

    def _resolve(self, value: Any) -> Any:
        if isinstance(value, dict) and set(value) == {"$days"}:
            return (self._today + timedelta(days=value["$days"])).isoformat()
        if isinstance(value, dict) and set(value) == {"$ref"}:
            name, _, path = str(value["$ref"]).partition(".")
            if name not in self._saved:
                raise ScriptError(f"Unknown reference {name!r}: save_as it in an earlier step.")
            try:
                return lookup(self._saved[name], path)
            except LookupError as error:
                raise ScriptError(f"Reference {value['$ref']!r} does not resolve.") from error
        return value
