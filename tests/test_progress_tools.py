"""MCP progress tools (T16): check-in, get_progress, weekly_review."""

from __future__ import annotations

import asyncio
import json
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import pytest
from mcp.shared.memory import create_connected_server_and_client_session

from lifecoach.auth import AuthMethod, Principal, principal_scope
from lifecoach.domains import DomainRegistry
from lifecoach.mcp import build_server
from lifecoach.mcp.goal_tools import service_factory_for
from lifecoach.mcp.server import unprotected_tools
from lifecoach.storage import StoreKind, StoreRegistry

TOOLS = {"check_in", "get_progress", "weekly_review", "accountability_status"}
ARGS: dict[str, dict[str, Any]] = {
    "check_in": {"goal_id": "x", "value": 1},
    "get_progress": {"goal_id": "x"},
    "weekly_review": {},
    "accountability_status": {},
}


def principal(*scopes: str, user: str = "alice") -> Principal:
    return Principal(user, frozenset(scopes), AuthMethod.TOKEN)


FULL = principal("goals:read", "goals:write", "progress:read", "progress:write")


@pytest.fixture
def server(tmp_path: Path) -> Any:
    registry = StoreRegistry.for_local(tmp_path)
    return build_server(
        service_factory=service_factory_for(registry, StoreKind.LOCAL, DomainRegistry())
    )


def call(server: Any, who: Principal, name: str, args: dict[str, Any] | None = None) -> Any:
    async def run() -> Any:
        async with create_connected_server_and_client_session(server._mcp_server) as client:  # noqa: SLF001
            return await client.call_tool(name, args or {})

    with principal_scope(who):
        return asyncio.run(run())


def make_goal(server: Any, **over: Any) -> dict[str, Any]:
    args = {
        "domain": "career",
        "title": "Ship it",
        "unit": "pages",
        "target_value": 10,
        "deadline": (date.today() + timedelta(days=60)).isoformat(),
        "why": "Because",
        **over,
    }
    result = call(server, FULL, "create_goal", args)
    assert result.isError is False
    return result.structuredContent  # type: ignore[no-any-return]


def error(result: Any) -> dict[str, Any]:
    assert result.isError is True
    text: str = result.content[0].text
    return json.loads(text[text.index("{") :])  # type: ignore[no-any-return]


def test_tools_are_registered_typed_and_annotated(server: Any) -> None:
    async def listing() -> Any:
        async with create_connected_server_and_client_session(server._mcp_server) as client:  # noqa: SLF001
            return (await client.list_tools()).tools

    tools = {t.name: t for t in asyncio.run(listing())}
    assert set(tools) >= TOOLS
    assert unprotected_tools(server) == []
    for name in TOOLS:
        assert tools[name].outputSchema is not None
    assert tools["check_in"].annotations.readOnlyHint is False  # type: ignore[union-attr]
    assert tools["get_progress"].annotations.readOnlyHint is True  # type: ignore[union-attr]
    assert tools["weekly_review"].annotations.readOnlyHint is True  # type: ignore[union-attr]
    assert tools["check_in"].inputSchema["required"] == ["goal_id", "value"]


def test_check_in_then_progress_then_review(server: Any) -> None:
    goal = make_goal(server)
    recorded = call(server, FULL, "check_in", {"goal_id": goal["id"], "value": 4, "note": "good"})
    assert recorded.structuredContent == {
        "goal_id": goal["id"],
        "on": recorded.structuredContent["on"],
        "value": 4.0,
        "note": "good",
    }
    date.fromisoformat(recorded.structuredContent["on"])
    progress = call(server, FULL, "get_progress", {"goal_id": goal["id"]}).structuredContent
    assert progress["current"] == 4.0
    assert progress["percent"] == 40.0
    assert progress["goal"]["id"] == goal["id"]
    review = call(server, FULL, "weekly_review").structuredContent
    assert review["streak_weeks"] == 1
    assert [r["goal"]["id"] for r in review["reports"]] == [goal["id"]]
    assert review["prompts"]
    only = call(server, FULL, "weekly_review", {"domain": "career"}).structuredContent
    assert only["prompts"] == review["prompts"]


def test_reaching_the_target_marks_the_goal_done(server: Any) -> None:
    goal = make_goal(server)
    call(server, FULL, "check_in", {"goal_id": goal["id"], "value": 10})
    got = call(server, FULL, "get_goal", {"goal_id": goal["id"]}).structuredContent
    assert got["status"] == "done"
    done = call(server, FULL, "get_progress", {"goal_id": goal["id"]}).structuredContent
    assert done["percent"] == 100.0
    assert call(server, FULL, "weekly_review").structuredContent["reports"] == []


def test_failures_carry_the_stable_error_shape(server: Any) -> None:
    goal = make_goal(server)
    assert error(call(server, FULL, "check_in", {"goal_id": "nope", "value": 1}))["code"] == (
        "NOT_FOUND"
    )
    assert error(call(server, FULL, "get_progress", {"goal_id": "nope"}))["code"] == "NOT_FOUND"
    assert error(call(server, FULL, "weekly_review", {"domain": "nope"}))["code"] == "NOT_FOUND"
    long_note = {"goal_id": goal["id"], "value": 1, "note": "n" * 2001}
    assert call(server, FULL, "check_in", long_note).isError is True
    exact = {"goal_id": goal["id"], "value": 1, "note": "n" * 2000}
    assert call(server, FULL, "check_in", exact).isError is False
    call(server, FULL, "archive_goal", {"goal_id": goal["id"]})
    assert error(call(server, FULL, "check_in", {"goal_id": goal["id"], "value": 1}))["code"] == (
        "CONFLICT"
    )
    assert error(call(server, FULL, "get_progress", {"goal_id": goal["id"]}))["code"] == (
        "CONFLICT"
    )


@pytest.mark.parametrize("name", sorted(TOOLS))
def test_each_tool_demands_its_scope(server: Any, name: str) -> None:
    needed = "progress:write" if name == "check_in" else "progress:read"
    other = "progress:read" if name == "check_in" else "progress:write"
    denied = call(server, principal("goals:read", "goals:write", other), name, ARGS[name])
    assert denied.isError is True
    assert needed in denied.content[0].text


def test_users_never_see_each_others_progress(server: Any) -> None:
    mine = make_goal(server)
    call(server, FULL, "check_in", {"goal_id": mine["id"], "value": 3})
    bob = principal("progress:read", "progress:write", user="bob")
    assert error(call(server, bob, "get_progress", {"goal_id": mine["id"]}))["code"] == "NOT_FOUND"
    assert error(call(server, bob, "check_in", {"goal_id": mine["id"], "value": 1}))["code"] == (
        "NOT_FOUND"
    )
    review = call(server, bob, "weekly_review").structuredContent
    assert review["reports"] == []
    assert review["streak_weeks"] == 0


def test_note_limit_is_published_in_the_input_schema(server: Any) -> None:
    async def listing() -> Any:
        async with create_connected_server_and_client_session(server._mcp_server) as client:  # noqa: SLF001
            return (await client.list_tools()).tools

    schema = {t.name: t.inputSchema for t in asyncio.run(listing())}["check_in"]
    assert schema["properties"]["note"]["maxLength"] == 2000


def test_a_descending_goal_completes_when_the_value_falls_to_target(server: Any) -> None:
    goal = make_goal(server, unit="kg", start_value=80, target_value=70)
    call(server, FULL, "check_in", {"goal_id": goal["id"], "value": 75})
    mid = call(server, FULL, "get_progress", {"goal_id": goal["id"]}).structuredContent
    assert mid["percent"] == 50.0
    call(server, FULL, "check_in", {"goal_id": goal["id"], "value": 69})
    got = call(server, FULL, "get_goal", {"goal_id": goal["id"]}).structuredContent
    assert got["status"] == "done"


def test_get_progress_works_for_a_paused_goal(server: Any) -> None:
    goal = make_goal(server)
    call(server, FULL, "update_goal", {"goal_id": goal["id"], "status": "paused"})
    paused = call(server, FULL, "get_progress", {"goal_id": goal["id"]}).structuredContent
    assert paused["goal"]["status"] == "paused"


def test_weekly_review_without_goals_still_offers_prompts(server: Any) -> None:
    review = call(server, FULL, "weekly_review").structuredContent
    assert review["reports"] == []
    assert review["prompts"]


def test_unscoped_principal_is_denied_every_progress_tool(server: Any) -> None:
    for name in TOOLS:
        assert call(server, principal(), name, ARGS[name]).isError is True


def test_accountability_status_reports_new_then_on_track(server: Any) -> None:
    goal = make_goal(server)
    fresh = call(server, FULL, "accountability_status").structuredContent
    assert fresh["status"] == "new"
    assert fresh["streak_weeks"] == 0
    call(server, FULL, "check_in", {"goal_id": goal["id"], "value": 3})
    today = call(server, FULL, "accountability_status").structuredContent
    assert today["status"] == "on_track"
    assert today["last_check_in_on"] == date.today().isoformat()
    scoped = call(server, FULL, "accountability_status", {"domain": "career"}).structuredContent
    assert scoped["status"] == "on_track"
    assert error(call(server, FULL, "accountability_status", {"domain": "nope"}))["code"] == (
        "NOT_FOUND"
    )
