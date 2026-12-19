"""Scopes and tool-level authorization (T11)."""

from __future__ import annotations

import asyncio
import json
from typing import Any

import pytest
from fastapi.testclient import TestClient
from mcp.server.auth.settings import AuthSettings
from mcp.shared.memory import create_connected_server_and_client_session
from tests.oauth_support import AUDIENCE, ISSUER, USER_ID, FakeUsers, claims, token
from tests.test_oauth import HEADERS, INITIALIZE, verifier

from lifecoach.auth import (
    ALL_SCOPES,
    AuthMethod,
    Principal,
    authorize,
    current_principal,
    principal_scope,
    public_tool,
    requires_scope,
)
from lifecoach.auth.scopes import SCOPE_ATTRIBUTE, SCOPE_DESCRIPTIONS, declared_scope
from lifecoach.errors import ForbiddenError, UnauthenticatedError
from lifecoach.mcp import build_server
from lifecoach.mcp.server import HttpAuth, add_tool, unprotected_tools


def principal(*scopes: str, user: str = "alice") -> Principal:
    return Principal(user, frozenset(scopes), AuthMethod.TOKEN)


@requires_scope("goals:read")
def read_goals() -> str:
    """Return the current user id."""
    return current_principal().user_id


@requires_scope("goals:write")
async def write_goal(title: str) -> str:
    """Pretend to write a goal."""
    return f"{current_principal().user_id}:{title}"


def test_scope_catalogue_is_documented_and_namespaced() -> None:
    assert frozenset(SCOPE_DESCRIPTIONS) == ALL_SCOPES
    assert all(":" in scope and SCOPE_DESCRIPTIONS[scope] for scope in ALL_SCOPES)


def test_unknown_scope_is_refused_at_definition_time() -> None:
    with pytest.raises(ValueError, match="Unknown scope"):
        requires_scope("goals:everything")


def test_tool_runs_with_the_scope_and_sees_the_principal() -> None:
    with principal_scope(principal("goals:read")):
        assert read_goals() == "alice"


def test_tool_without_the_scope_is_forbidden_and_names_it() -> None:
    with principal_scope(principal("goals:write")), pytest.raises(ForbiddenError) as info:
        read_goals()
    assert "goals:read" in info.value.message


def test_a_similar_scope_does_not_grant_access() -> None:
    with (
        principal_scope(principal("goals:read:all", "goals", "goals:")),
        pytest.raises(ForbiddenError),
    ):
        read_goals()


def test_no_principal_is_unauthenticated() -> None:
    with pytest.raises(UnauthenticatedError):
        read_goals()


def test_async_tools_are_guarded_too() -> None:
    with principal_scope(principal("goals:write")):
        assert asyncio.run(write_goal("x")) == "alice:x"
    with principal_scope(principal("goals:read")), pytest.raises(ForbiddenError):
        asyncio.run(write_goal("x"))


def test_guard_preserves_the_tool_signature_and_docs() -> None:
    assert write_goal.__name__ == "write_goal"
    assert write_goal.__doc__ == "Pretend to write a goal."
    assert declared_scope(write_goal) == "goals:write"


def test_public_tool_is_marked_without_a_scope_check() -> None:
    @public_tool
    def open_tool() -> str:
        return "ok"

    assert open_tool() == "ok"  # no principal at all
    assert declared_scope(open_tool) == ""
    assert declared_scope(lambda: None) is None


def test_authorize_returns_the_principal() -> None:
    with principal_scope(principal("goals:read")) as current:
        assert authorize("goals:read") is current


def test_add_tool_refuses_an_undeclared_tool() -> None:
    def sneaky() -> str:
        return "no"

    with pytest.raises(ValueError, match="sneaky"):
        add_tool(build_server(), sneaky)


def test_audit_flags_tools_registered_around_add_tool() -> None:
    server = build_server()
    assert unprotected_tools(server) == []
    server.add_tool(lambda: "x", name="backdoor")
    assert unprotected_tools(server) == ["backdoor"]


def test_scope_attribute_name_is_stable() -> None:
    assert SCOPE_ATTRIBUTE == "__lifecoach_scope__"


async def _call(server: Any, name: str) -> Any:
    async with create_connected_server_and_client_session(server._mcp_server) as client:  # noqa: SLF001
        return await client.call_tool(name, {})


def test_a_denied_call_is_a_tool_error_over_mcp() -> None:
    server = build_server()
    add_tool(server, read_goals)
    with principal_scope(principal("progress:read")):
        result = asyncio.run(_call(server, "read_goals"))
    assert result.isError is True
    assert "goals:read" in result.content[0].text


# --- over HTTP: the principal comes from the verified bearer token ----------------------------


def _http_call(scope: str, tool: str) -> dict[str, Any]:
    users = FakeUsers()
    metadata = AuthSettings(
        issuer_url=ISSUER, resource_server_url=AUDIENCE, validate_token_resource=False
    )
    server = build_server(allowed_hosts=["testserver"], auth=HttpAuth(metadata, verifier(users)))
    add_tool(server, read_goals)
    headers = {**HEADERS, "Authorization": f"Bearer {token(claims(scope=scope))}"}
    with TestClient(server.streamable_http_app()) as http:
        init = http.post("/mcp", json=INITIALIZE, headers=headers)
        headers["mcp-session-id"] = init.headers["mcp-session-id"]
        http.post(
            "/mcp", json={"jsonrpc": "2.0", "method": "notifications/initialized"}, headers=headers
        )
        reply = http.post(
            "/mcp",
            json={
                "jsonrpc": "2.0",
                "id": 2,
                "method": "tools/call",
                "params": {"name": tool, "arguments": {}},
            },
            headers=headers,
        )
    data = next(
        line.removeprefix("data: ") for line in reply.text.splitlines() if line.startswith("data:")
    )
    return json.loads(data)["result"]  # type: ignore[no-any-return]


def test_http_token_with_the_scope_reaches_the_tool_as_its_user() -> None:
    result = _http_call("goals:read", "read_goals")
    assert result["isError"] is False
    assert result["content"][0]["text"] == USER_ID


def test_http_token_without_the_scope_is_denied() -> None:
    result = _http_call("progress:read", "read_goals")
    assert result["isError"] is True
    assert "goals:read" in result["content"][0]["text"]


def test_http_token_with_no_scopes_can_still_ping_but_nothing_else() -> None:
    assert _http_call("", "ping")["content"][0]["text"] == "pong"
    assert _http_call("", "read_goals")["isError"] is True
