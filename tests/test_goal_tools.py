"""MCP goal tools (T14): scopes, typed output, error contract, per-principal isolation."""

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

TOOLS = {
    "create_goal",
    "list_goals",
    "get_goal",
    "update_goal",
    "archive_goal",
    "check_smart",
    "plan_milestones",
    "ping",
}
WRITE = {"create_goal", "update_goal", "archive_goal"}


def principal(*scopes: str, user: str = "alice") -> Principal:
    return Principal(user, frozenset(scopes), AuthMethod.TOKEN)


@pytest.fixture
def server(tmp_path: Path) -> Any:
    registry = StoreRegistry.for_local(tmp_path)
    factory = service_factory_for(registry, StoreKind.LOCAL, DomainRegistry())
    return build_server(service_factory=factory)


def call(server: Any, who: Principal, name: str, args: dict[str, Any] | None = None) -> Any:
    async def run() -> Any:
        async with create_connected_server_and_client_session(server._mcp_server) as client:  # noqa: SLF001
            return await client.call_tool(name, args or {})

    with principal_scope(who):
        return asyncio.run(run())


def goal_args(**over: Any) -> dict[str, Any]:
    base = {
        "domain": "career",
        "title": "Ship it",
        "unit": "pages",
        "target_value": 10,
        "deadline": "2000-01-01",
        "why": "Because",
    }
    return {**base, **over}


def soon() -> str:
    return (date.today() + timedelta(days=60)).isoformat()


FULL = principal("goals:read", "goals:write")


def make(server: Any, **over: Any) -> dict[str, Any]:
    result = call(server, FULL, "create_goal", goal_args(deadline=soon(), **over))
    assert result.isError is False
    return result.structuredContent  # type: ignore[no-any-return]


def test_goal_tools_are_registered_with_scopes_and_annotations(server: Any) -> None:
    async def listing() -> Any:
        async with create_connected_server_and_client_session(server._mcp_server) as client:  # noqa: SLF001
            return (await client.list_tools()).tools

    tools = {t.name: t for t in asyncio.run(listing())}
    assert set(tools) == TOOLS | {
        "check_in",
        "get_progress",
        "weekly_review",
        "accountability_status",
        "safety_check",
        "export_my_data",
        "delete_my_data",
    }
    assert unprotected_tools(server) == []
    for name in (TOOLS | {"safety_check"}) - {"ping"}:
        assert tools[name].outputSchema is not None
        assert tools[name].annotations.readOnlyHint is (name not in WRITE)  # type: ignore[union-attr]
    assert tools["archive_goal"].annotations.destructiveHint is True  # type: ignore[union-attr]


def test_create_get_list_roundtrip_returns_typed_goals(server: Any) -> None:
    goal = make(server)
    assert goal["state"] == "formatted"
    assert goal["source"] == {"kind": "local", "origin_id": None}
    got = call(server, FULL, "get_goal", {"goal_id": goal["id"]})
    assert got.structuredContent == goal
    listed = call(server, FULL, "list_goals").structuredContent
    assert [g["id"] for g in listed["items"]] == [goal["id"]]


def test_update_then_archive_then_hidden_from_default_list(server: Any) -> None:
    goal = make(server)
    updated = call(server, FULL, "update_goal", {"goal_id": goal["id"], "title": "New"})
    assert updated.structuredContent["title"] == "New"
    archived = call(server, FULL, "archive_goal", {"goal_id": goal["id"]})
    assert archived.structuredContent["state"] == "archived"
    assert call(server, FULL, "list_goals").structuredContent["items"] == []
    hidden = call(server, FULL, "list_goals", {"include_archived": True})
    assert len(hidden.structuredContent["items"]) == 1


def _error(result: Any) -> dict[str, Any]:
    assert result.isError is True
    text: str = result.content[0].text
    return json.loads(text[text.index("{") :])  # type: ignore[no-any-return]


def test_failures_carry_the_stable_error_shape(server: Any) -> None:
    invalid = _error(call(server, FULL, "create_goal", goal_args(deadline="2000-01-01")))
    assert invalid["code"] == "VALIDATION_FAILED"
    assert any("Time-bound" in issue for issue in invalid["issues"])
    assert (
        _error(call(server, FULL, "create_goal", goal_args(domain="nope", deadline=soon())))["code"]
        == "NOT_FOUND"
    )
    assert _error(call(server, FULL, "get_goal", {"goal_id": "x"}))["code"] == "NOT_FOUND"
    goal = make(server)
    call(server, FULL, "archive_goal", {"goal_id": goal["id"]})
    conflict = _error(call(server, FULL, "update_goal", {"goal_id": goal["id"], "why": "x"}))
    assert conflict["code"] == "CONFLICT"


@pytest.mark.parametrize("name", sorted(TOOLS - {"ping"}))
def test_each_tool_demands_its_scope(server: Any, name: str) -> None:
    needed = "goals:write" if name in WRITE else "goals:read"
    other = "goals:read" if name in WRITE else "goals:write"
    args = {"goal_id": "x"} if name not in {"create_goal", "list_goals"} else {}
    if name in {"create_goal", "check_smart"}:
        args = goal_args(deadline=soon())
    denied = call(server, principal(other, "progress:read"), name, args)
    assert denied.isError is True
    assert needed in denied.content[0].text


def test_users_never_see_each_others_goals(server: Any) -> None:
    mine = make(server)
    bob = principal("goals:read", "goals:write", user="bob")
    assert call(server, bob, "list_goals").structuredContent["items"] == []
    assert _error(call(server, bob, "get_goal", {"goal_id": mine["id"]}))["code"] == "NOT_FOUND"
    assert _error(call(server, bob, "archive_goal", {"goal_id": mine["id"]}))["code"] == "NOT_FOUND"


def test_a_missing_store_is_reported_not_crashed() -> None:
    factory = service_factory_for(StoreRegistry(), StoreKind.CLOUD, DomainRegistry())
    server = build_server(service_factory=factory)
    assert _error(call(server, FULL, "list_goals"))["code"] == "STORE_NOT_CONFIGURED"


def test_input_schemas_describe_dates_and_status_enum(server: Any) -> None:
    async def listing() -> Any:
        async with create_connected_server_and_client_session(server._mcp_server) as client:  # noqa: SLF001
            return (await client.list_tools()).tools

    tools = {t.name: t.inputSchema for t in asyncio.run(listing())}
    assert tools["create_goal"]["properties"]["deadline"]["format"] == "date"
    assert "status" in tools["update_goal"]["properties"]
    assert set(tools["create_goal"]["required"]) == {
        "domain",
        "title",
        "unit",
        "target_value",
        "deadline",
        "why",
    }


def test_unexpected_failures_are_logged_and_not_leaked(
    server: Any, monkeypatch: pytest.MonkeyPatch, caplog: pytest.LogCaptureFixture
) -> None:
    def boom(*_args: Any) -> Any:
        raise RuntimeError("SELECT secret FROM users host=db.internal")

    monkeypatch.setattr("lifecoach.service.CoachService.list_goals", boom)
    result = call(server, FULL, "list_goals")
    assert result.isError is True
    assert "secret" not in result.content[0].text
    assert "Internal error" in result.content[0].text
    assert "db.internal" in caplog.text


def test_check_smart_reports_dimensions_without_saving(server: Any) -> None:
    ok = call(server, FULL, "check_smart", goal_args(deadline=soon()))
    assert ok.structuredContent == {"is_smart": True, "issues": []}
    bad = call(
        server, FULL, "check_smart", goal_args(deadline="2000-01-01", why="", target_value=0)
    )
    issues = bad.structuredContent["issues"]
    assert {i["dimension"] for i in issues} == {"measurable", "time_bound", "relevant"}
    assert call(server, FULL, "list_goals").structuredContent["items"] == []
    unknown = call(server, FULL, "check_smart", goal_args(domain="nope", deadline=soon()))
    assert _error(unknown)["code"] == "NOT_FOUND"


def test_check_smart_reports_achievable_and_specific(server: Any) -> None:
    far = (date.today() + timedelta(days=800)).isoformat()
    result = call(server, FULL, "check_smart", goal_args(deadline=far, title=" "))
    assert {i["dimension"] for i in result.structuredContent["issues"]} == {
        "specific",
        "achievable",
    }


def test_plan_milestones_is_a_read_only_even_split_ending_at_target(server: Any) -> None:
    goal = make(server)
    plan = call(server, FULL, "plan_milestones", {"goal_id": goal["id"], "count": 5})
    items = plan.structuredContent["milestones"]
    assert plan.structuredContent["goal_id"] == goal["id"]
    assert [m["value"] for m in items] == [2.0, 4.0, 6.0, 8.0, 10.0]
    assert items[-1]["on"] == goal["deadline"]
    default = call(server, FULL, "plan_milestones", {"goal_id": goal["id"]})
    assert len(default.structuredContent["milestones"]) == 4
    assert call(server, FULL, "get_goal", {"goal_id": goal["id"]}).structuredContent == goal


@pytest.mark.parametrize("count", [0, -1, 13])
def test_plan_milestones_rejects_out_of_range_counts(server: Any, count: int) -> None:
    goal = make(server)
    result = call(server, FULL, "plan_milestones", {"goal_id": goal["id"], "count": count})
    assert _error(result)["code"] == "VALIDATION_FAILED"


def test_plan_milestones_errors_for_missing_and_archived_goals(server: Any) -> None:
    assert _error(call(server, FULL, "plan_milestones", {"goal_id": "x"}))["code"] == "NOT_FOUND"
    goal = make(server)
    call(server, FULL, "archive_goal", {"goal_id": goal["id"]})
    conflict = _error(call(server, FULL, "plan_milestones", {"goal_id": goal["id"]}))
    assert conflict["code"] == "CONFLICT"


def test_plan_milestones_works_for_a_paused_goal(server: Any) -> None:
    goal = make(server)
    call(server, FULL, "update_goal", {"goal_id": goal["id"], "status": "paused"})
    paused = call(server, FULL, "plan_milestones", {"goal_id": goal["id"]})
    assert paused.isError is False


def draft_it(tmp_path: Path, goal_id: str) -> None:
    """Flip a stored goal to the draft state, as a half-finished formatter run would leave it."""
    (path,) = tmp_path.glob("users/*/goals.json")
    rows = json.loads(path.read_text())
    for row in rows:
        if row["id"] == goal_id:
            row["state"] = "draft"
    path.write_text(json.dumps(rows))


@pytest.mark.parametrize("name", ["get_goal", "archive_goal"])
def test_a_draft_is_refused_with_the_format_gate_code(
    server: Any, tmp_path: Path, name: str
) -> None:
    goal = make(server)
    draft_it(tmp_path, goal["id"])
    result = call(server, FULL, name, {"goal_id": goal["id"]})
    assert result.isError is True
    assert "GOAL_NOT_FORMATTED" in result.content[0].text
    assert call(server, FULL, "list_goals").structuredContent["items"] == []
