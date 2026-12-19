"""T45: MCP client conformance, driven by the official ``mcp`` Python SDK client.

Each test asks what a real MCP host sees from one entry point: the local stdio coach, the
formatter stdio server, or the OAuth-protected ``/mcp`` endpoint over loopback HTTP. The
remote check stays off PostgreSQL (it only calls ``ping``) and uses synthetic data.
"""

from __future__ import annotations

import asyncio
import logging
import os
import socket
import subprocess
import sys
from collections.abc import AsyncIterator, Callable
from contextlib import asynccontextmanager
from pathlib import Path
from typing import Any

import httpx
import pytest
import uvicorn
from fastapi import FastAPI
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.client.streamable_http import streamable_http_client
from mcp.types import LATEST_PROTOCOL_VERSION, InitializeResult, Tool
from tests.oauth_support import AUDIENCE, ISSUER, KEY, KID, FakeUsers, claims, jwks, new_key, token

from lifecoach.api import create_app
from lifecoach.auth.oauth import verifier_from_settings
from lifecoach.mcp.local import EXIT_STARTUP_ERROR
from lifecoach.settings import Settings

TIMEOUT_SECONDS = 60
FRAMEWORK_LOGGERS = ("", "uvicorn", "uvicorn.error", "uvicorn.access", "mcp")


@pytest.fixture(autouse=True)
def _restore_logging(monkeypatch: pytest.MonkeyPatch) -> None:
    """create_app() configures logging process-wide; undo it so other tests are unaffected."""
    for name in FRAMEWORK_LOGGERS:
        logger = logging.getLogger(name)
        monkeypatch.setattr(logger, "handlers", list(logger.handlers))
        monkeypatch.setattr(logger, "level", logger.level)
        monkeypatch.setattr(logger, "propagate", logger.propagate)


COACH_TOOLS = {"create_goal", "list_goals", "get_goal", "check_in", "get_progress", "weekly_review"}
FORMATTER_TOOLS = {"start_draft", "list_drafts", "get_draft", "answer_questions", "finish_goal"}
HTTP_HEADERS = {"Accept": "application/json, text/event-stream", "Content-Type": "application/json"}
INITIALIZE_BODY = {
    "jsonrpc": "2.0",
    "id": 1,
    "method": "initialize",
    "params": {
        "protocolVersion": LATEST_PROTOCOL_VERSION,
        "capabilities": {},
        "clientInfo": {"name": "conformance", "version": "0"},
    },
}


def run(coro: Any) -> Any:
    """Run an async scenario with a hard timeout so a hung server fails the test, not the run."""
    return asyncio.run(asyncio.wait_for(coro, TIMEOUT_SECONDS))


@asynccontextmanager
async def stdio_client_session(module: str, env: dict[str, str]) -> AsyncIterator[ClientSession]:
    """A SDK client attached to ``python -m <module>`` over stdio (not yet initialized)."""
    params = StdioServerParameters(
        command=sys.executable, args=["-m", module], env={**os.environ, **env}
    )
    async with stdio_client(params) as (read, write), ClientSession(read, write) as session:
        yield session


def assert_tool_metadata(tools: list[Tool]) -> None:
    """Every host relies on the same metadata: unique names, a description, an object schema."""
    names = [tool.name for tool in tools]
    assert len(names) == len(set(names)), "tool names must be unique"
    for tool in tools:
        assert tool.description, f"{tool.name} has no description"
        assert tool.inputSchema.get("type") == "object", f"{tool.name} schema is not an object"
        assert tool.annotations is not None, f"{tool.name} has no annotations"


# --- Local stdio coach (T26) ----------------------------------------------------------------


def test_local_stdio_server_speaks_the_contract(tmp_path: Path) -> None:
    """initialize, tools, resources, prompts, and error results arrive as MCP results."""

    async def scenario() -> dict[str, Any]:
        env = {"LIFECOACH_DATA_DIR": str(tmp_path / "data")}
        async with stdio_client_session("lifecoach.mcp.local", env) as session:
            init = await session.initialize()
            return {
                "init": init,
                "tools": (await session.list_tools()).tools,
                "resources": (await session.list_resources()).resources,
                "prompts": (await session.list_prompts()).prompts,
                "ping": await session.call_tool("ping", {}),
                "unknown": await session.call_tool("no_such_tool", {}),
                "wrong_type": await session.call_tool("get_goal", {"goal_id": 42}),
            }

    got = run(scenario())
    init: InitializeResult = got["init"]
    assert init.protocolVersion == LATEST_PROTOCOL_VERSION
    assert init.serverInfo.name == "lifecoach-local"
    assert "GOAL_NOT_FORMATTED" in (init.instructions or "")
    assert_tool_metadata(got["tools"])
    names = {tool.name for tool in got["tools"]}
    assert COACH_TOOLS | {"ping", "safety_check"} <= names
    assert got["resources"], "the coaching guide resource must be listed"
    assert got["prompts"], "coaching prompts must be listed"
    assert got["ping"].isError is False
    assert got["ping"].content[0].text == "pong"
    # Failures are tool results with isError, never transport errors a host would drop.
    assert got["unknown"].isError is True
    assert got["wrong_type"].isError is True


# --- Formatter stdio server (T23) -------------------------------------------------------------


def test_formatter_stdio_server_exposes_only_formatter_tools(tmp_path: Path) -> None:
    """The formatter is a separate server: its tool surface is exactly the formatter's."""

    async def scenario() -> tuple[InitializeResult, list[Tool]]:
        env = {"LIFECOACH_DATA_DIR": str(tmp_path / "data")}
        async with stdio_client_session("lifecoach.mcp.formatter_server", env) as session:
            init = await session.initialize()
            return init, (await session.list_tools()).tools

    init, tools = run(scenario())
    assert init.serverInfo.name == "lifecoach-formatter"
    assert_tool_metadata(tools)
    names = {tool.name for tool in tools}
    assert names == FORMATTER_TOOLS | {"ping"}
    assert not names & COACH_TOOLS, "coach tools must not leak into the formatter server"


# --- Startup failure contract (stdio) --------------------------------------------------------


def test_stdio_startup_failure_exits_2_with_nothing_on_stdout(tmp_path: Path) -> None:
    """stdout carries the protocol, so a failing start must write only to stderr."""
    blocker = tmp_path / "not-a-dir"
    blocker.write_text("x")
    env = {**os.environ, "LIFECOACH_DATA_DIR": str(blocker)}
    done = subprocess.run(  # noqa: S603 - fixed interpreter and module, no shell
        [sys.executable, "-m", "lifecoach.mcp.local"],
        capture_output=True,
        env=env,
        timeout=TIMEOUT_SECONDS,
        check=False,
    )
    assert done.returncode == EXIT_STARTUP_ERROR
    assert done.stdout == b""
    assert b"lifecoach-mcp-local:" in done.stderr


# --- Remote /mcp over HTTP with OAuth (T10) --------------------------------------------------


def _free_port() -> int:
    with socket.socket(socket.AF_INET, socket.SOCK_STREAM) as probe:
        probe.bind(("127.0.0.1", 0))
        return int(probe.getsockname()[1])


def _remote_app(port: int) -> FastAPI:
    """The app for ``serving``, allowing exactly the Host header the loopback client sends."""
    settings = Settings(  # type: ignore[call-arg]
        _env_file=None,
        mcp_allowed_hosts=[f"127.0.0.1:{port}"],
        oauth_issuer=ISSUER,
        oauth_jwks_url="https://idp.example.test/jwks.json",
        oauth_audience=AUDIENCE,
        oauth_resource_url=AUDIENCE,
    )
    verifier = verifier_from_settings(settings, FakeUsers(), fetch=lambda: jwks((KID, KEY)))
    return create_app(settings, token_verifier=verifier)


@asynccontextmanager
async def serving(build_app: Callable[[int], FastAPI]) -> AsyncIterator[str]:
    """Serve an app on loopback inside this event loop; yields the base URL.

    ``build_app`` receives the port, because the app's allowed Host headers must name it.
    """
    port = _free_port()
    config = uvicorn.Config(
        build_app(port), host="127.0.0.1", port=port, log_level="warning", lifespan="on"
    )
    server = uvicorn.Server(config)
    task = asyncio.create_task(server.serve())
    try:
        for _ in range(1000):
            if server.started:
                break
            await asyncio.sleep(0.01)
        else:
            raise RuntimeError("uvicorn did not start")
        yield f"http://127.0.0.1:{port}"
    finally:
        server.should_exit = True
        await task


def test_remote_endpoint_accepts_a_valid_bearer_through_the_sdk_client() -> None:
    """The SDK client authenticates with a bearer token and reaches initialize, tools and ping."""

    async def scenario() -> tuple[InitializeResult, list[Tool], Any]:
        async with serving(_remote_app) as base:
            headers = {"Authorization": f"Bearer {token()}"}
            async with httpx.AsyncClient(headers=headers) as http:
                read_write = streamable_http_client(f"{base}/mcp", http_client=http)
                async with read_write as (read, write, _), ClientSession(read, write) as session:
                    init = await session.initialize()
                    tools = (await session.list_tools()).tools
                    ping = await session.call_tool("ping", {})
                    return init, tools, ping

    init, tools, ping = run(scenario())
    assert init.protocolVersion == LATEST_PROTOCOL_VERSION
    assert init.serverInfo.name == "lifecoach"
    assert_tool_metadata(tools)
    assert {"ping", "create_goal"} <= {tool.name for tool in tools}
    assert ping.isError is False
    assert ping.content[0].text == "pong"


@pytest.mark.parametrize(
    "bearer",
    [
        None,
        "garbage",
        token(claims(exp=0)),
        token(key=new_key()),
    ],
    ids=["missing", "garbage", "expired", "wrong-signature"],
)
def test_remote_endpoint_challenges_bad_credentials(bearer: str | None) -> None:
    """Wire-level: a refused request gets 401 and a challenge pointing at the metadata URL."""

    async def scenario() -> httpx.Response:
        async with serving(_remote_app) as base, httpx.AsyncClient() as http:
            headers = {**HTTP_HEADERS, **({"Authorization": f"Bearer {bearer}"} if bearer else {})}
            return await http.post(f"{base}/mcp", json=INITIALIZE_BODY, headers=headers)

    response = run(scenario())
    assert response.status_code == 401
    challenge = response.headers["www-authenticate"]
    assert challenge.startswith("Bearer ")
    assert (
        'resource_metadata="https://coach.example.test/.well-known/oauth-protected-resource/mcp"'
        in challenge
    )
