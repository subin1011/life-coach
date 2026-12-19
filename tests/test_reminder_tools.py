"""MCP reminder tools (T32): scopes, errors, per-user isolation and the nudge flow."""

from __future__ import annotations

import asyncio
import json
from collections.abc import Callable
from typing import Any

import pytest
from mcp.shared.memory import create_connected_server_and_client_session

from lifecoach.auth import AuthMethod, Principal, principal_scope
from lifecoach.mcp import build_server
from lifecoach.mcp.guidance import COACHING_FLOW
from lifecoach.mcp.reminder_tools import reminder_service_factory_for
from lifecoach.mcp.server import unprotected_surfaces, unprotected_tools
from lifecoach.reminder_service import MAX_REMINDERS_PER_USER
from lifecoach.storage import local_reminder_factory
from lifecoach.storage.registry import StoreOwner
from reminder_support import MemoryReminders

TOOLS = {
    "create_reminder",
    "list_reminders",
    "update_reminder",
    "snooze_reminder",
    "delete_reminder",
    "due_reminders",
}


def who(user: str = "alice", *scopes: str) -> Principal:
    return Principal(user, frozenset(scopes or ("reminders:manage",)), AuthMethod.TOKEN)


@pytest.fixture
def stores() -> dict[str, MemoryReminders]:
    return {}


@pytest.fixture
def server(stores: dict[str, MemoryReminders]) -> Any:
    def repo_for(owner: StoreOwner) -> MemoryReminders:
        return stores.setdefault(owner.user_id, MemoryReminders("Asia/Kolkata"))

    return build_server(reminder_service_factory=reminder_service_factory_for(repo_for))


def call(server: Any, who_: Principal, name: str, args: dict[str, Any] | None = None) -> Any:
    async def run() -> Any:
        async with create_connected_server_and_client_session(server._mcp_server) as client:  # noqa: SLF001
            return await client.call_tool(name, args or {})

    with principal_scope(who_):
        return asyncio.run(run())


def data(result: Any) -> Any:
    assert not result.isError, result.content
    return result.structuredContent


def error_code(result: Any) -> str:
    assert result.isError
    text = result.content[0].text
    return json.loads(text[text.index("{") :])["code"]


def test_the_server_offers_the_six_tools_all_declaring_a_scope(server: Any) -> None:
    names = {t.name for t in server._tool_manager.list_tools()}  # noqa: SLF001
    assert names >= TOOLS
    assert unprotected_tools(server) == []
    assert unprotected_surfaces(server) == []


def test_without_a_factory_there_are_no_reminder_tools() -> None:
    names = {t.name for t in build_server()._tool_manager.list_tools()}  # noqa: SLF001
    assert not TOOLS & names


def test_annotations_tell_a_host_which_calls_change_things(server: Any) -> None:
    by_name = {t.name: t for t in server._tool_manager.list_tools()}  # noqa: SLF001
    assert by_name["list_reminders"].annotations.readOnlyHint is True
    assert by_name["delete_reminder"].annotations.destructiveHint is True
    assert by_name["due_reminders"].annotations.readOnlyHint is False
    assert "CHANGES state" in by_name["due_reminders"].description
    assert "at most 25" in by_name["create_reminder"].description
    assert MAX_REMINDERS_PER_USER == 25


@pytest.mark.parametrize("name", sorted(TOOLS))
def test_every_tool_needs_the_reminders_scope(server: Any, name: str) -> None:
    args = {"reminder_id": "x", "minutes": 5, "frequency": "daily", "at": "09:00"}
    result = call(server, who("alice", "goals:read"), name, args)
    assert result.isError
    assert "reminders:manage" in result.content[0].text


def test_the_full_flow_create_list_update_snooze_nudge_delete(
    server: Any, stores: dict[str, MemoryReminders]
) -> None:
    alice = who()
    made = data(
        call(
            server, alice, "create_reminder", {"frequency": "daily", "at": "09:00", "message": "Go"}
        )
    )
    assert made["timezone"] == "Asia/Kolkata"
    listed = data(call(server, alice, "list_reminders"))
    assert [i["id"] for i in listed["items"]] == [made["id"]]
    changed = data(
        call(
            server,
            alice,
            "update_reminder",
            {"reminder_id": made["id"], "enabled": True, "message": "Go now", "weekdays": []},
        )
    )
    assert changed["message"] == "Go now"
    snoozed = data(
        call(server, alice, "snooze_reminder", {"reminder_id": made["id"], "minutes": 60 * 24 * 2})
    )
    assert snoozed["snooze_until"]
    assert data(call(server, alice, "due_reminders", {"limit": 3}))["items"] == []
    gone = call(server, alice, "delete_reminder", {"reminder_id": made["id"]})
    assert not gone.isError
    assert stores["alice"].rows == {}


def test_errors_reach_the_client_with_a_stable_code(server: Any) -> None:
    alice = who()
    assert (
        error_code(call(server, alice, "delete_reminder", {"reminder_id": "nope"})) == "NOT_FOUND"
    )
    weekly = call(server, alice, "create_reminder", {"frequency": "weekly", "at": "09:00"})
    assert error_code(weekly) == "VALIDATION_FAILED"
    bad_time = call(server, alice, "create_reminder", {"frequency": "daily", "at": "9am"})
    assert bad_time.isError
    assert "pattern" in bad_time.content[0].text
    too_many = call(server, alice, "due_reminders", {"limit": 99})
    assert too_many.isError


def test_one_user_cannot_see_change_snooze_delete_or_claim_anothers_reminders(
    server: Any, stores: dict[str, MemoryReminders]
) -> None:
    alice, bob = who("alice"), who("bob")
    mine = data(call(server, alice, "create_reminder", {"frequency": "daily", "at": "09:00"}))
    assert data(call(server, bob, "list_reminders"))["items"] == []
    for name, args in (
        ("update_reminder", {"reminder_id": mine["id"], "message": "x"}),
        ("snooze_reminder", {"reminder_id": mine["id"], "minutes": 5}),
        ("delete_reminder", {"reminder_id": mine["id"]}),
    ):
        assert error_code(call(server, bob, name, args)) == "NOT_FOUND"
    stores["bob"].tz = "UTC"
    assert (
        data(call(server, bob, "create_reminder", {"frequency": "daily", "at": "09:00"}))[
            "timezone"
        ]
        == "UTC"
    )
    assert len(stores["alice"].rows) == 1


def test_the_coaching_flow_mentions_the_nudge_step_as_optional() -> None:
    assert "If due_reminders is available" in COACHING_FLOW


def test_the_factory_is_resolved_per_call_for_the_current_principal() -> None:
    seen: list[str] = []
    build: Callable[[StoreOwner], MemoryReminders] = lambda o: (  # noqa: E731
        seen.append(o.user_id) or MemoryReminders()
    )
    factory = reminder_service_factory_for(build)
    with principal_scope(who("carol")):
        factory()
    with principal_scope(who("dave")):
        factory()
    assert seen == ["carol", "dave"]


def test_the_tools_work_over_the_local_file_store(tmp_path: Any) -> None:
    server = build_server(
        reminder_service_factory=reminder_service_factory_for(local_reminder_factory(tmp_path))
    )
    me = who("local")
    made = data(call(server, me, "create_reminder", {"frequency": "daily", "at": "09:00"}))
    assert [i["id"] for i in data(call(server, me, "list_reminders"))["items"]] == [made["id"]]
    other = who("someone-else")
    assert data(call(server, other, "list_reminders"))["items"] == []
