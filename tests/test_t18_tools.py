"""T18 through the MCP server: paging, idempotency keys and expected_updated_at."""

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
from lifecoach.storage import StoreKind, StoreRegistry

SCOPES = ("goals:read", "goals:write", "progress:read", "progress:write")


def who(user: str = "alice") -> Principal:
    return Principal(user, frozenset(SCOPES), AuthMethod.TOKEN)


@pytest.fixture
def server(tmp_path: Path) -> Any:
    registry = StoreRegistry.for_local(tmp_path)
    return build_server(
        service_factory=service_factory_for(registry, StoreKind.LOCAL, DomainRegistry())
    )


def call(server: Any, name: str, args: dict[str, Any] | None = None, user: str = "alice") -> Any:
    async def run() -> Any:
        async with create_connected_server_and_client_session(server._mcp_server) as client:  # noqa: SLF001
            return await client.call_tool(name, args or {})

    with principal_scope(who(user)):
        return asyncio.run(run())


def goal_args(title: str = "Ship it", **over: Any) -> dict[str, Any]:
    deadline = (date.today() + timedelta(days=60)).isoformat()
    base = {
        "domain": "career",
        "title": title,
        "unit": "pages",
        "target_value": 10,
        "deadline": deadline,
        "why": "Because",
    }
    return {**base, **over}


def ok(result: Any) -> dict[str, Any]:
    assert result.isError is False, result.content
    return result.structuredContent  # type: ignore[no-any-return]


def error(result: Any) -> dict[str, Any]:
    assert result.isError is True
    text: str = result.content[0].text
    return json.loads(text[text.index("{") :])  # type: ignore[no-any-return]


def test_list_goals_pages_through_every_goal_with_next_cursor(server: Any) -> None:
    ids = [ok(call(server, "create_goal", goal_args(f"Goal {n}")))["id"] for n in range(5)]
    seen: list[str] = []
    args: dict[str, Any] = {"limit": 2}
    pages = 0
    while True:
        page = ok(call(server, "list_goals", args))
        seen += [g["id"] for g in page["items"]]
        pages += 1
        if page["next_cursor"] is None:
            break
        args = {"limit": 2, "cursor": page["next_cursor"]}
    assert (pages, seen) == (3, sorted(ids))


def test_list_goals_default_page_and_validation_errors(server: Any) -> None:
    ok(call(server, "create_goal", goal_args()))
    assert ok(call(server, "list_goals"))["next_cursor"] is None
    for bad in ({"limit": 0}, {"limit": 101}, {"cursor": "bogus"}):
        failed = error(call(server, "list_goals", bad))
        assert failed["code"] == "VALIDATION_FAILED"


def test_create_goal_with_a_key_is_retry_safe_and_isolated_per_user(server: Any) -> None:
    args = {**goal_args(), "idempotency_key": "req-1"}
    first = ok(call(server, "create_goal", args))
    assert ok(call(server, "create_goal", args)) == first
    assert len(ok(call(server, "list_goals"))["items"]) == 1
    changed = error(call(server, "create_goal", {**args, "title": "Other"}))
    assert changed["code"] == "CONFLICT"
    assert "different arguments" in changed["message"]
    bob = ok(call(server, "create_goal", {**args, "title": "Other"}, user="bob"))
    assert bob["id"] != first["id"]
    assert len(ok(call(server, "list_goals", user="bob"))["items"]) == 1


def test_a_malformed_key_is_a_validation_failure_at_the_tool(server: Any) -> None:
    failed = error(call(server, "create_goal", {**goal_args(), "idempotency_key": "bad key"}))
    assert failed["code"] == "VALIDATION_FAILED"
    goal = ok(call(server, "create_goal", goal_args()))
    bad = {"goal_id": goal["id"], "value": 1, "idempotency_key": ""}
    assert error(call(server, "check_in", bad))["code"] == "VALIDATION_FAILED"


def test_check_in_with_a_key_records_once(server: Any) -> None:
    goal = ok(call(server, "create_goal", goal_args()))
    args = {"goal_id": goal["id"], "value": 10, "note": "done", "idempotency_key": "c:1"}
    first = ok(call(server, "check_in", args))
    assert ok(call(server, "check_in", args)) == first
    assert ok(call(server, "get_goal", {"goal_id": goal["id"]}))["status"] == "done"
    progress = ok(call(server, "get_progress", {"goal_id": goal["id"]}))
    assert progress["current"] == 10.0
    clash = error(call(server, "check_in", {**args, "value": 9}))
    assert clash["code"] == "CONFLICT"


def test_update_and_archive_honour_expected_updated_at(server: Any) -> None:
    goal = ok(call(server, "create_goal", goal_args()))
    seen = goal["updated_at"]
    renamed = ok(
        call(
            server,
            "update_goal",
            {"goal_id": goal["id"], "title": "New", "expected_updated_at": seen},
        )
    )
    assert renamed["updated_at"] != seen
    stale = error(
        call(
            server,
            "update_goal",
            {"goal_id": goal["id"], "title": "Lost", "expected_updated_at": seen},
        )
    )
    assert stale["code"] == "CONFLICT"
    assert "reload" in stale["message"]
    assert (
        error(call(server, "archive_goal", {"goal_id": goal["id"], "expected_updated_at": seen}))[
            "code"
        ]
        == "CONFLICT"
    )
    assert ok(call(server, "get_goal", {"goal_id": goal["id"]}))["title"] == "New"
    archived = ok(
        call(
            server,
            "archive_goal",
            {"goal_id": goal["id"], "expected_updated_at": renamed["updated_at"]},
        )
    )
    assert archived["state"] == "archived"


def test_a_naive_expected_updated_at_is_rejected_by_the_tools(server: Any) -> None:
    goal = ok(call(server, "create_goal", goal_args()))
    naive = "2026-01-01T12:00:00"
    update = {"goal_id": goal["id"], "title": "New", "expected_updated_at": naive}
    assert error(call(server, "update_goal", update))["code"] == "VALIDATION_FAILED"
    archive = {"goal_id": goal["id"], "expected_updated_at": naive}
    assert error(call(server, "archive_goal", archive))["code"] == "VALIDATION_FAILED"


def test_retry_hints_stay_honest_and_new_arguments_are_in_the_schemas(server: Any) -> None:
    async def listing() -> Any:
        async with create_connected_server_and_client_session(server._mcp_server) as client:  # noqa: SLF001
            return (await client.list_tools()).tools

    tools = {t.name: t for t in asyncio.run(listing())}
    for name in ("create_goal", "check_in"):
        assert tools[name].annotations.idempotentHint is False  # type: ignore[union-attr]
        assert "idempotency_key" in tools[name].inputSchema["properties"]
        assert "idempotency_key" not in tools[name].inputSchema["required"]
    assert {"limit", "cursor"} <= set(tools["list_goals"].inputSchema["properties"])
    for name in ("update_goal", "archive_goal"):
        assert "expected_updated_at" in tools[name].inputSchema["properties"]
    assert "do not repeat it to retry" in (tools["check_in"].description or "")
