"""Rate limiting and the metadata-only audit log (T13)."""

from __future__ import annotations

import asyncio
import dataclasses
import logging
import uuid

import pytest
from fastapi.testclient import TestClient
from mcp.shared.memory import create_connected_server_and_client_session
from tests.oauth_support import FakeUsers, claims, token
from tests.test_oauth import HEADERS, INITIALIZE, oauth_settings, verifier
from tests.test_scopes import _rpc

from lifecoach.api.app import create_app
from lifecoach.audit import (
    OUTCOME_INTERNAL_ERROR,
    OUTCOME_OK,
    AuditEvent,
    InMemoryAuditSink,
    outcome_of,
    record_safely,
)
from lifecoach.auth import AuthMethod, Principal, principal_scope, requires_scope
from lifecoach.auth.scopes import declared_scope
from lifecoach.errors import ForbiddenError, NotFoundError, RateLimitedError, UnauthenticatedError
from lifecoach.mcp import build_server
from lifecoach.mcp.guardrails import Guardrails
from lifecoach.mcp.server import add_tool
from lifecoach.ratelimit import SlidingWindowRateLimiter


class Clock:
    def __init__(self) -> None:
        self.now = 1000.0

    def __call__(self) -> float:
        return self.now


def alice(*scopes: str) -> Principal:
    return Principal("alice", frozenset(scopes), AuthMethod.TOKEN)


def test_limiter_allows_up_to_the_limit_then_refuses_with_a_retry_hint() -> None:
    clock = Clock()
    limiter = SlidingWindowRateLimiter(2, 10, clock)
    limiter.hit("a")
    clock.now += 3
    limiter.hit("a")
    with pytest.raises(RateLimitedError) as info:
        limiter.hit("a")
    assert info.value.retry_after_seconds == 7
    assert "7 seconds" in info.value.message


def test_limiter_recovers_as_the_window_slides_and_refusals_do_not_count() -> None:
    clock = Clock()
    limiter = SlidingWindowRateLimiter(1, 10, clock)
    limiter.hit("a")
    for _ in range(5):
        with pytest.raises(RateLimitedError):
            limiter.hit("a")
    clock.now += 10
    limiter.hit("a")


def test_limiter_keys_are_independent_and_idle_keys_are_evicted() -> None:
    clock = Clock()
    limiter = SlidingWindowRateLimiter(1, 10, clock)
    limiter.hit("a")
    limiter.hit("b")
    clock.now += 11
    limiter.hit("c")
    assert set(limiter._calls) == {"c"}  # noqa: SLF001


def test_limiter_retry_hint_is_at_least_one_second() -> None:
    clock = Clock()
    limiter = SlidingWindowRateLimiter(1, 10, clock)
    limiter.hit("a")
    clock.now += 9.9
    with pytest.raises(RateLimitedError) as info:
        limiter.hit("a")
    assert info.value.retry_after_seconds == 1


@pytest.mark.parametrize(("limit", "window"), [(0, 10), (1, 0), (1, -1)])
def test_limiter_rejects_a_nonsense_budget(limit: int, window: float) -> None:
    with pytest.raises(ValueError, match="at least 1"):
        SlidingWindowRateLimiter(limit, window)


def test_limiter_default_clock_is_usable() -> None:
    SlidingWindowRateLimiter(1, 60).hit("a")


def test_outcomes_use_stable_codes() -> None:
    assert outcome_of(None) == OUTCOME_OK
    assert outcome_of(NotFoundError("secret title")) == "NOT_FOUND"
    assert outcome_of(RuntimeError("secret title")) == OUTCOME_INTERNAL_ERROR


def test_audit_event_has_no_field_that_could_hold_content() -> None:
    fields = {f.name for f in dataclasses.fields(AuditEvent)}
    assert fields == {"user_id", "tool", "outcome", "request_id"}


def test_record_safely_swallows_and_logs_sink_failures(caplog: pytest.LogCaptureFixture) -> None:
    class Broken:
        def record(self, event: AuditEvent) -> None:
            raise RuntimeError("db down: secret")

    with caplog.at_level(logging.ERROR):
        record_safely(Broken(), AuditEvent("alice", "t", "ok", "r1"))
    assert "tool=t request_id=r1" in caplog.text


def make_tool(calls: list[str]):  # type: ignore[no-untyped-def]
    @requires_scope("goals:read")
    def read_goals(title: str) -> str:
        """Read."""
        calls.append(title)
        if title == "boom":
            raise RuntimeError("secret title")
        if title == "missing":
            raise NotFoundError("secret title")
        return "ok"

    return read_goals


def test_instrument_without_guards_returns_the_tool_unchanged() -> None:
    tool = make_tool([])
    assert Guardrails().wrap(tool) is tool


def test_calls_are_audited_with_outcome_and_never_content() -> None:
    sink = InMemoryAuditSink()
    tool = Guardrails(None, sink).wrap(make_tool([]))
    with principal_scope(alice("goals:read")):
        assert tool("secret title") == "ok"
        with pytest.raises(NotFoundError):
            tool("missing")
        with pytest.raises(RuntimeError):
            tool("boom")
    assert [(e.user_id, e.tool, e.outcome) for e in sink.events] == [
        ("alice", "read_goals", "ok"),
        ("alice", "read_goals", "NOT_FOUND"),
        ("alice", "read_goals", "INTERNAL_ERROR"),
    ]
    assert len({e.request_id for e in sink.events}) == 3
    assert all("secret" not in repr(e) for e in sink.events)


def test_refused_calls_are_audited_and_the_tool_does_not_run() -> None:
    calls: list[str] = []
    sink = InMemoryAuditSink()
    tool = Guardrails(None, sink).wrap(make_tool(calls))
    with principal_scope(alice("goals:write")), pytest.raises(ForbiddenError):
        tool("x")
    assert calls == []
    assert [e.outcome for e in sink.events] == ["FORBIDDEN"]


def test_over_limit_calls_are_refused_before_running_and_audited() -> None:
    calls: list[str] = []
    sink = InMemoryAuditSink()
    tool = Guardrails(SlidingWindowRateLimiter(1, 60), sink).wrap(make_tool(calls))
    with principal_scope(alice("goals:read")):
        tool("a")
        with pytest.raises(RateLimitedError):
            tool("b")
    assert calls == ["a"]
    assert [e.outcome for e in sink.events] == ["ok", "RATE_LIMITED"]


def test_limits_are_per_user() -> None:
    tool = Guardrails(SlidingWindowRateLimiter(1, 60), None).wrap(make_tool([]))
    bob = Principal("bob", frozenset({"goals:read"}), AuthMethod.TOKEN)
    with principal_scope(alice("goals:read")):
        tool("a")
    with principal_scope(bob):
        tool("a")


def test_no_principal_means_no_limit_count_and_no_audit_but_auth_still_refuses() -> None:

    sink = InMemoryAuditSink()
    tool = Guardrails(SlidingWindowRateLimiter(1, 60), sink).wrap(make_tool([]))
    for _ in range(3):
        with pytest.raises(UnauthenticatedError):
            tool("a")
    assert sink.events == []


def test_async_tools_are_instrumented() -> None:
    sink = InMemoryAuditSink()

    @requires_scope("goals:read")
    async def read_async(title: str) -> str:
        """Read."""
        if title == "missing":
            raise NotFoundError("x")
        return title

    tool = Guardrails(SlidingWindowRateLimiter(2, 60), sink).wrap(read_async)
    with principal_scope(alice("goals:read")):
        assert asyncio.run(tool("a")) == "a"
        with pytest.raises(NotFoundError):
            asyncio.run(tool("missing"))
        with pytest.raises(RateLimitedError):
            asyncio.run(tool("c"))
    assert [e.outcome for e in sink.events] == ["ok", "NOT_FOUND", "RATE_LIMITED"]


def test_instrumented_tools_keep_their_scope_declaration_and_signature() -> None:

    tool = Guardrails(SlidingWindowRateLimiter(1, 60), None).wrap(make_tool([]))
    assert declared_scope(tool) == "goals:read"
    assert tool.__name__ == "read_goals"


def test_server_wires_limiter_and_audit_into_registered_tools() -> None:
    sink = InMemoryAuditSink()
    server = build_server(guardrails=Guardrails(SlidingWindowRateLimiter(1, 60), sink))
    add_tool(server, make_tool([]), guardrails=Guardrails(SlidingWindowRateLimiter(1, 60), sink))

    async def run() -> list[bool]:
        async with create_connected_server_and_client_session(server._mcp_server) as client:  # noqa: SLF001
            first = await client.call_tool("ping", {})
            second = await client.call_tool("ping", {})
            return [first.isError, second.isError]

    with principal_scope(alice()):
        assert asyncio.run(run()) == [False, True]
    assert [e.outcome for e in sink.events] == ["ok", "RATE_LIMITED"]
    assert uuid.UUID(sink.events[0].request_id)


def test_remote_app_limits_and_audits_each_verified_user_over_http() -> None:

    sink = InMemoryAuditSink()
    settings = oauth_settings().model_copy(update={"rate_limit_calls": 2})
    app = create_app(settings, token_verifier=verifier(FakeUsers()), audit=sink)
    auth = {**HEADERS, "Authorization": f"Bearer {token(claims())}"}
    with TestClient(app) as http:
        init = http.post("/mcp", json=INITIALIZE, headers=auth)
        session = {**auth, "mcp-session-id": init.headers["mcp-session-id"]}
        http.post(
            "/mcp", json={"jsonrpc": "2.0", "method": "notifications/initialized"}, headers=session
        )
        errors = [_rpc(http, session, "ping")["isError"] for _ in range(3)]
    assert errors == [False, False, True]
    assert [(e.tool, e.outcome) for e in sink.events] == [
        ("ping", "ok"),
        ("ping", "ok"),
        ("ping", "RATE_LIMITED"),
    ]
    assert len({e.user_id for e in sink.events}) == 1


def test_only_the_first_refusal_in_a_window_is_flagged_new_and_audited() -> None:
    clock = Clock()
    limiter = SlidingWindowRateLimiter(1, 10, clock)
    limiter.hit("a")
    flags = []
    for _ in range(3):
        with pytest.raises(RateLimitedError) as info:
            limiter.hit("a")
        flags.append(info.value.repeat)
    assert flags == [False, True, True]
    clock.now += 10
    limiter.hit("a")  # accepted again: the next refusal is new
    with pytest.raises(RateLimitedError) as info:
        limiter.hit("a")
    assert info.value.repeat is False

    sink = InMemoryAuditSink()
    tool = Guardrails(SlidingWindowRateLimiter(1, 60), sink).wrap(make_tool([]))
    with principal_scope(alice("goals:read")):
        tool("a")
        for _ in range(5):
            with pytest.raises(RateLimitedError):
                tool("b")
    assert [e.outcome for e in sink.events] == ["ok", "RATE_LIMITED"]


def test_idle_sweep_runs_at_most_once_per_window() -> None:
    clock = Clock()
    limiter = SlidingWindowRateLimiter(1, 10, clock)
    limiter.hit("a")
    clock.now += 5
    limiter.hit("b")
    assert set(limiter._calls) == {"a", "b"}  # noqa: SLF001
    clock.now += 6
    limiter.hit("c")
    assert set(limiter._calls) == {"b", "c"}  # noqa: SLF001


def test_a_cancelled_call_is_not_audited_as_a_failure() -> None:
    sink = InMemoryAuditSink()

    @requires_scope("goals:read")
    async def slow() -> str:
        """Slow."""
        raise asyncio.CancelledError

    tool = Guardrails(None, sink).wrap(slow)
    with principal_scope(alice("goals:read")), pytest.raises(asyncio.CancelledError):
        asyncio.run(tool())
    assert sink.events == []
