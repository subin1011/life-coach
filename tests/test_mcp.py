import asyncio
import json
import os
import sys
from typing import Any

import pytest
from fastapi.testclient import TestClient
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.server.fastmcp import FastMCP
from mcp.shared.memory import create_connected_server_and_client_session

from lifecoach.api import create_app
from lifecoach.auth import ALL_SCOPES, current_principal, local_principal, principal_scope
from lifecoach.errors import UnauthenticatedError
from lifecoach.mcp import build_server, local
from lifecoach.mcp.server import DEFAULT_INSTRUCTIONS, DEFAULT_NAME
from lifecoach.settings import (
    DEFAULT_MCP_ALLOWED_HOSTS,
    DEFAULT_MCP_ALLOWED_ORIGINS,
    Settings,
    get_settings,
)

HEADERS = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}
INITIALIZE = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {
        "protocolVersion": "2025-06-18",
        "capabilities": {},
        "clientInfo": {"name": "test", "version": "0"},
    },
}


async def _ping_over_memory(server: FastMCP) -> tuple[Any, Any, Any]:
    async with create_connected_server_and_client_session(server._mcp_server) as client:  # noqa: SLF001
        tools = await client.list_tools()
        result = await client.call_tool("ping", {})
        return client.get_server_capabilities(), tools, result


def test_build_server_defaults() -> None:
    server = build_server()
    assert server.name == DEFAULT_NAME
    assert server.instructions == DEFAULT_INSTRUCTIONS


def test_build_server_accepts_name_and_instructions() -> None:
    server = build_server("custom", "be kind")
    assert (server.name, server.instructions) == ("custom", "be kind")


def test_ping_is_listed_read_only_and_answers_pong() -> None:
    _, tools, result = asyncio.run(_ping_over_memory(build_server()))
    assert [t.name for t in tools.tools] == ["ping", "safety_check"]
    annotations = tools.tools[0].annotations
    assert annotations is not None
    assert (annotations.readOnlyHint, annotations.openWorldHint) == (True, False)
    assert result.isError is False
    assert result.content[0].text == "pong"


def test_local_main_serves_stdio(monkeypatch: pytest.MonkeyPatch, tmp_path: Any) -> None:
    calls: list[str] = []
    seen: list[str] = []

    def fake_run(_self: FastMCP, transport: str) -> None:
        calls.append(transport)
        seen.append(current_principal().user_id)
        assert current_principal().scopes == ALL_SCOPES

    monkeypatch.setattr(FastMCP, "run", fake_run)
    monkeypatch.setenv("LIFECOACH_LOCAL_USER_ID", "solo")
    monkeypatch.setenv("LIFECOACH_DATA_DIR", str(tmp_path / "data"))
    get_settings.cache_clear()
    try:
        assert local.main() == 0
    finally:
        get_settings.cache_clear()
    assert calls == ["stdio"]
    assert seen == ["solo"]
    with pytest.raises(UnauthenticatedError):
        current_principal()


async def _stdio_roundtrip(command: list[str]) -> tuple[str, list[str]]:
    params = StdioServerParameters(command=command[0], args=command[1:], env=dict(os.environ))
    async with stdio_client(params) as (read, write), ClientSession(read, write) as session:
        init = await session.initialize()
        tools = await session.list_tools()
        return init.serverInfo.name, [t.name for t in tools.tools]


def test_local_module_answers_initialize_and_tools_list_over_stdio(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Any
) -> None:
    monkeypatch.setenv("LIFECOACH_DATA_DIR", str(tmp_path / "data"))
    name, tools = asyncio.run(
        asyncio.wait_for(_stdio_roundtrip([sys.executable, "-m", "lifecoach.mcp.local"]), 60)
    )
    assert name == local.LOCAL_NAME
    assert sorted(tools) == [
        "accountability_status",
        "archive_goal",
        "check_in",
        "check_smart",
        "clear_source_preference",
        "combined_progress",
        "create_goal",
        "create_reminder",
        "delete_my_data",
        "delete_reminder",
        "due_reminders",
        "export_my_data",
        "get_goal",
        "get_progress",
        "get_source_preference",
        "list_goals",
        "list_reminders",
        "ping",
        "plan_milestones",
        "safety_check",
        "set_source_preference",
        "snooze_reminder",
        "update_goal",
        "update_reminder",
        "weekly_review",
    ]


def _settings(**overrides: Any) -> Settings:
    return Settings(
        _env_file=None, mcp_allowed_hosts=["testserver"], mcp_auth_disabled=True, **overrides
    )  # type: ignore[call-arg]


def test_http_mcp_answers_initialize_without_redirect() -> None:
    with TestClient(create_app(_settings())) as client:
        response = client.post("/mcp", json=INITIALIZE, headers=HEADERS, follow_redirects=False)
    assert response.status_code == 200
    data = next(ln for ln in response.text.splitlines() if ln.startswith("data:"))
    assert json.loads(data[5:])["result"]["serverInfo"]["name"] == DEFAULT_NAME


def test_http_mcp_rejects_unlisted_host() -> None:
    with TestClient(create_app(_settings()), base_url="http://evil.example") as client:
        response = client.post("/mcp", json=INITIALIZE, headers=HEADERS)
    assert response.status_code == 421


def test_existing_routes_still_win_over_the_mcp_mount() -> None:
    with TestClient(create_app(_settings())) as client:
        assert client.get("/health").json() == {"status": "ok", "environment": "local"}


def test_default_allowed_hosts_are_loopback_only() -> None:
    defaults = Settings(_env_file=None).mcp_allowed_hosts  # type: ignore[call-arg]
    assert defaults == list(DEFAULT_MCP_ALLOWED_HOSTS)
    assert {h.rsplit(":", 1)[0] for h in defaults} == {"127.0.0.1", "localhost", "[::1]"}


def test_http_mcp_allows_loopback_origin_and_rejects_others() -> None:
    with TestClient(create_app(_settings())) as client:
        ok = client.post(
            "/mcp", json=INITIALIZE, headers={**HEADERS, "Origin": "http://localhost:6274"}
        )
        bad = client.post(
            "/mcp", json=INITIALIZE, headers={**HEADERS, "Origin": "http://evil.example"}
        )
    assert (ok.status_code, bad.status_code) == (200, 403)


def test_trailing_slash_redirects_to_the_mcp_endpoint() -> None:
    with TestClient(create_app(_settings())) as client:
        response = client.post("/mcp/", json=INITIALIZE, headers=HEADERS, follow_redirects=False)
    assert (response.status_code, response.headers["location"].endswith("/mcp")) == (307, True)


def test_default_allowed_origins_are_loopback_only() -> None:
    origins = Settings(_env_file=None).mcp_allowed_origins  # type: ignore[call-arg]
    assert origins == list(DEFAULT_MCP_ALLOWED_ORIGINS)


def test_tool_handlers_see_the_active_principal() -> None:
    server = build_server()
    server.add_tool(lambda: current_principal().user_id, name="whoami")

    async def call() -> str:
        async with create_connected_server_and_client_session(server._mcp_server) as client:
            result = await client.call_tool("whoami", {})
            return str(result.content[0].text)  # type: ignore[union-attr]

    with principal_scope(local_principal("solo")):
        assert asyncio.run(call()) == "solo"


def test_http_goal_tools_are_omitted_when_auth_is_disabled() -> None:
    from lifecoach.api import app as app_module  # noqa: PLC0415

    seen: list[bool] = []
    real = app_module.build_server

    def spy(*args: Any, **kwargs: Any) -> FastMCP:
        seen.append(kwargs.get("service_factory") is not None)
        return real(*args, **kwargs)

    app_module.build_server = spy  # type: ignore[assignment]
    try:
        create_app(_settings())
    finally:
        app_module.build_server = real
    assert seen == [False]
