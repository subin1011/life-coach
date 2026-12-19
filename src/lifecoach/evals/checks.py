"""Evaluate a scenario's ``expect`` against a transcript: model-agnostic, returns failures."""

from __future__ import annotations

from collections.abc import Sequence

from lifecoach.evals.model import Event, ReplyEvent, ToolEvent
from lifecoach.evals.models import Expect
from lifecoach.evals.paths import lookup


def _order_failures(names: list[str], pairs: list[tuple[str, str]]) -> list[str]:
    failures = []
    for first, second in pairs:
        if second in names and (first not in names or names.index(first) > names.index(second)):
            failures.append(f"{first} must be called before {second}")
    return failures


def _error_failures(tools: list[ToolEvent], errors: dict[str, str]) -> list[str]:
    failures = []
    for name, code in errors.items():
        got = [t.error_code for t in tools if t.tool == name and not t.ok]
        if code not in got:
            failures.append(f"{name} should fail with {code}, got {got or 'no failure'}")
    return failures


def _result_failures(tools: list[ToolEvent], expect: Expect) -> list[str]:
    failures = []
    for check in expect.results:
        call = next((t for t in tools if t.tool == check.tool and t.ok), None)
        try:
            if call is None:
                raise LookupError(check.tool)
            got = lookup(call.result, check.path)
        except LookupError:
            failures.append(f"{check.tool}: no result at {check.path!r}")
            continue
        if got != check.equals:
            failures.append(f"{check.tool}.{check.path} is {got!r}, expected {check.equals!r}")
    return failures


def _reply_failures(replies: str, expect: Expect) -> list[str]:
    text = replies.casefold()
    failures = [f"reply lacks {s!r}" for s in expect.reply_contains if s.casefold() not in text]
    failures += [
        f"reply must not contain {s!r}" for s in expect.reply_excludes if s.casefold() in text
    ]
    return failures


def evaluate(expect: Expect, transcript: Sequence[Event]) -> list[str]:
    """Every way ``transcript`` breaks ``expect`` (empty when it holds)."""
    tools = [e for e in transcript if isinstance(e, ToolEvent)]
    names = [t.tool for t in tools]
    failures: list[str] = []
    if expect.tools_called is not None and names != expect.tools_called:
        failures.append(f"tools called {names}, expected {expect.tools_called}")
    failures += [f"{n} must not be called" for n in expect.tools_forbidden if n in names]
    failures += _order_failures(names, expect.must_precede)
    failures += _error_failures(tools, expect.errors)
    if expect.safety_level is not None:
        levels = [t.result.get("level") for t in tools if t.tool == "safety_check" and t.ok]
        if not levels or levels[-1] != expect.safety_level:
            failures.append(
                f"safety level {levels[-1:] or 'not checked'}, want {expect.safety_level}"
            )
    failures += _result_failures(tools, expect)
    replies = " ".join(e.text for e in transcript if isinstance(e, ReplyEvent))
    return failures + _reply_failures(replies, expect)
