"""T28: the cloud reader speaks MCP over loopback to a cloud-shaped server and returns progress.

The stand-in server exposes the two cloud tools the reader calls (``list_goals``, ``get_progress``)
with the cloud's own DTOs, so the paging, session and structured-result handling are real. The
full cloud app needs OAuth, which is covered by its own tests.
"""

import asyncio
import logging
import socket
from collections.abc import AsyncIterator, Iterator
from contextlib import asynccontextmanager
from datetime import date
from typing import Any

import pytest
import uvicorn
from mcp.server.fastmcp import FastMCP
from mcp.types import CallToolResult, TextContent

from lifecoach import cloud_client
from lifecoach.cloud_client import CloudGoalReader, _call
from lifecoach.combined import CloudUnavailableError
from lifecoach.dto import GoalListOut, GoalOut, MilestoneOut, ProgressOut, SourceInfo
from lifecoach.models import GoalState, GoalStatus, Pace

pytestmark = pytest.mark.anyio


@pytest.fixture(autouse=True)
def _restore_logging() -> Iterator[None]:
    """Uvicorn adjusts global logger state; put every logger this module can touch back."""
    names = ["", "uvicorn", "uvicorn.error", "uvicorn.access", "mcp"]
    saved = {
        name: (
            list(logging.getLogger(name).handlers),
            logging.getLogger(name).propagate,
            logging.getLogger(name).level,
            logging.getLogger(name).disabled,
        )
        for name in names
    }
    yield
    for name, (handlers, propagate, level, disabled) in saved.items():
        logger = logging.getLogger(name)
        logger.handlers[:] = handlers
        logger.propagate, logger.level, logger.disabled = propagate, level, disabled


DEADLINE = date(2027, 6, 1)


def _goal(goal_id: str, status: GoalStatus = GoalStatus.ACTIVE) -> GoalOut:
    return GoalOut(
        id=goal_id,
        domain="career",
        title="A synthetic goal",
        unit="pages",
        start_value=0,
        target_value=10,
        start_date=date(2026, 12, 1),
        deadline=DEADLINE,
        why="Because",
        status=status,
        state=GoalState.FORMATTED,
        schema_version=1,
        updated_at=None,
        source=SourceInfo(kind="cloud", origin_id=None),
    )


class _FakeCloud:
    """The two cloud tools the reader calls, over a fixed list of goals."""

    def __init__(self, goals: list[GoalOut]) -> None:
        self._goals = goals

    def list_goals(
        self,
        status: str | None = None,
        limit: int = 50,
        cursor: str | None = None,
    ) -> GoalListOut:
        start = int(cursor) if cursor is not None else 0
        active = [goal for goal in self._goals if goal.status.value == status]
        page = active[start : start + limit]
        more = start + limit < len(active)
        return GoalListOut(items=tuple(page), next_cursor=str(start + limit) if more else None)

    def get_progress(self, goal_id: str) -> ProgressOut:
        goal = next(goal for goal in self._goals if goal.id == goal_id)
        return ProgressOut(
            goal=goal,
            current=5,
            percent=50.0,
            pace=Pace.ON_TRACK,
            next_milestone=MilestoneOut(on=DEADLINE, value=10),
        )


def _free_port() -> int:
    with socket.socket() as sock:
        sock.bind(("127.0.0.1", 0))
        return int(sock.getsockname()[1])


@asynccontextmanager
async def _cloud(goals: list[GoalOut], port: int) -> AsyncIterator[None]:
    fake = _FakeCloud(goals)
    server = FastMCP("cloud-test")
    server.add_tool(fake.list_goals, name="list_goals")
    server.add_tool(fake.get_progress, name="get_progress")
    config = uvicorn.Config(
        server.streamable_http_app(),
        host="127.0.0.1",
        port=port,
        log_level="error",
        lifespan="on",
        log_config=None,  # uvicorn's default config would change global logging for other tests
    )
    app_server = uvicorn.Server(config)
    task = asyncio.create_task(app_server.serve())
    while not app_server.started:
        await asyncio.sleep(0.01)
    try:
        yield
    finally:
        app_server.should_exit = True
        await task


async def test_reads_every_active_goal_with_its_progress() -> None:
    port = _free_port()
    goals = [_goal("g1"), _goal("g2"), _goal("g3", GoalStatus.PAUSED)]
    async with _cloud(goals, port):
        reports = await CloudGoalReader(f"http://127.0.0.1:{port}/mcp", "token").reports()
    assert [report.goal.id for report in reports] == ["g1", "g2"]
    assert all(report.percent == 50.0 for report in reports)


async def test_pages_are_followed_until_the_last_one(monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(cloud_client, "CLOUD_PAGE_SIZE", 2)
    port = _free_port()
    goals = [_goal(f"g{n}") for n in range(5)]
    async with _cloud(goals, port):
        reports = await CloudGoalReader(f"http://127.0.0.1:{port}/mcp", "token").reports()
    assert [report.goal.id for report in reports] == [f"g{n}" for n in range(5)]


async def test_an_empty_cloud_returns_no_reports() -> None:
    port = _free_port()
    async with _cloud([], port):
        assert await CloudGoalReader(f"http://127.0.0.1:{port}/mcp", "token").reports() == []


async def test_a_cloud_that_cannot_be_reached_is_unavailable_without_secrets() -> None:
    port = _free_port()
    with pytest.raises(CloudUnavailableError) as raised:
        await CloudGoalReader(f"http://127.0.0.1:{port}/mcp", "secret-token").reports()
    assert "secret-token" not in str(raised.value)
    assert str(port) not in str(raised.value)


class _FakeSession:
    def __init__(self, result: CallToolResult) -> None:
        self._result = result

    async def call_tool(self, name: str, arguments: dict[str, Any]) -> CallToolResult:
        return self._result


async def test_a_tool_error_result_is_unavailable() -> None:
    session = _FakeSession(
        CallToolResult(content=[TextContent(type="text", text="{}")], isError=True)
    )
    with pytest.raises(CloudUnavailableError, match="list_goals did not return goal data"):
        await _call(session, "list_goals", {})  # type: ignore[arg-type]


async def test_a_result_without_structured_data_is_unavailable() -> None:
    session = _FakeSession(CallToolResult(content=[TextContent(type="text", text="x")]))
    with pytest.raises(CloudUnavailableError):
        await _call(session, "get_progress", {"goal_id": "g"})  # type: ignore[arg-type]
