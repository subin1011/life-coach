"""T26: the local stdio coach server, end to end on a temporary data dir."""

import asyncio
import json
import logging
import os
import sys
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client

from lifecoach.errors import StoreNotConfiguredError
from lifecoach.localfile import DraftGoal
from lifecoach.mcp import local
from lifecoach.settings import get_settings
from lifecoach.storage import LocalGoalStore, StoreKind, StoreRegistry
from lifecoach.storage.registry import LocalOwner


@pytest.fixture(autouse=True)
def _restore_root_logging(monkeypatch: pytest.MonkeyPatch) -> None:
    root = logging.getLogger()
    monkeypatch.setattr(root, "handlers", list(root.handlers))
    monkeypatch.setattr(root, "level", root.level)


@asynccontextmanager
async def _session(data: Path) -> AsyncIterator[ClientSession]:
    env = {**os.environ, "LIFECOACH_DATA_DIR": str(data)}
    params = StdioServerParameters(
        command=sys.executable, args=["-m", "lifecoach.mcp.local"], env=env
    )
    async with stdio_client(params) as (read, write), ClientSession(read, write) as session:
        await session.initialize()
        yield session


def _json(result: Any) -> Any:
    return json.loads(result.content[0].text)


async def _first_run(data: Path) -> dict[str, Any]:
    deadline = (date.today() + timedelta(days=60)).isoformat()
    async with _session(data) as session:
        created = _json(
            await session.call_tool(
                "create_goal",
                {
                    "domain": "career",
                    "title": "Ship a side project",
                    "unit": "commits",
                    "target_value": 20,
                    "deadline": deadline,
                    "why": "Build skill",
                },
            )
        )
        goal_id = created["id"]
        await session.call_tool("check_in", {"goal_id": goal_id, "value": 5})
        progress = _json(await session.call_tool("get_progress", {"goal_id": goal_id}))
        review = await session.call_tool("weekly_review", {})
        assert review.isError is False
        return {"id": goal_id, "progress": progress}


async def _second_run(data: Path, goal_id: str) -> tuple[list[str], Any]:
    async with _session(data) as session:
        listed = _json(await session.call_tool("list_goals", {}))
        refused = await session.call_tool("get_goal", {"goal_id": "d1"})
        got = _json(await session.call_tool("get_goal", {"goal_id": goal_id}))
        assert got["id"] == goal_id
        ids = [g["id"] for g in listed["items"]]
        return ids, refused


def test_goals_persist_across_restarts_and_drafts_are_gated(tmp_path: Path) -> None:
    data = tmp_path / "data"
    first = asyncio.run(asyncio.wait_for(_first_run(data), 60))
    assert first["progress"]["current"] == 5
    files = sorted(p.name for p in (data / "users").rglob("*.json"))
    assert "goals.json" in files
    store = LocalGoalStore(data)
    store.save_draft(DraftGoal(id="d1", title="Get fit"))
    ids, refused = asyncio.run(asyncio.wait_for(_second_run(data, first["id"]), 60))
    assert ids == [first["id"]]
    assert refused.isError is True
    assert "GOAL_NOT_FORMATTED" in refused.content[0].text


def test_local_registry_has_no_cloud_store(tmp_path: Path) -> None:
    registry = StoreRegistry.for_local(tmp_path)
    with pytest.raises(StoreNotConfiguredError, match="cloud store is not configured"):
        registry.get(StoreKind.CLOUD, LocalOwner())


def test_instructions_mention_drafts_and_local_data() -> None:
    assert "GOAL_NOT_FORMATTED" in local.LOCAL_INSTRUCTIONS
    assert "never sent to the cloud" in local.LOCAL_INSTRUCTIONS


def test_prepare_data_dir_creates_absolute_owner_only_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.chdir(tmp_path)
    root = local.prepare_data_dir(Path("rel/data"))
    assert root == (tmp_path / "rel" / "data").resolve()
    assert root.is_absolute()
    assert (root.stat().st_mode & 0o777) == local.DATA_DIR_MODE
    assert local.prepare_data_dir(root) == root  # existing is fine


def test_prepare_data_dir_rejects_a_file(tmp_path: Path) -> None:
    blocker = tmp_path / "file"
    blocker.write_text("x")
    with pytest.raises(local.LocalServerError, match="Cannot create"):
        local.prepare_data_dir(blocker / "sub")
    with pytest.raises(local.LocalServerError, match="Cannot create"):
        local.prepare_data_dir(blocker)


def test_prepare_data_dir_rejects_an_unwritable_dir(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    monkeypatch.setattr(os, "access", lambda *_a, **_k: False)
    with pytest.raises(local.LocalServerError, match="not a readable, writable folder"):
        local.prepare_data_dir(tmp_path)


def test_main_reports_startup_failure_on_stderr(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    blocker = tmp_path / "file"
    blocker.write_text("x")
    monkeypatch.setenv("LIFECOACH_DATA_DIR", str(blocker))
    assert local.main() == local.EXIT_STARTUP_ERROR
    captured = capsys.readouterr()
    assert captured.out == ""
    assert "lifecoach-mcp-local:" in captured.err


def test_main_reports_invalid_settings_as_a_startup_error(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch, capsys: pytest.CaptureFixture[str]
) -> None:
    monkeypatch.setenv("LIFECOACH_DATA_DIR", str(tmp_path))
    monkeypatch.setenv("LIFECOACH_LOCAL_USER_ID", "../escape")
    get_settings.cache_clear()
    try:
        assert local.main() == local.EXIT_STARTUP_ERROR
    finally:
        get_settings.cache_clear()
    assert "lifecoach-mcp-local:" in capsys.readouterr().err


async def _list_goals_error(data: Path) -> str:
    async with _session(data) as session:
        result = await session.call_tool("list_goals", {})
        assert result.isError is True
        return str(result.content[0].text)


def test_server_reports_bad_or_unavailable_preference_through_a_tool(tmp_path: Path) -> None:
    data = tmp_path / "data"
    data.mkdir()
    (data / "preferences.json").write_text("{broken")
    assert "VALIDATION_FAILED" in asyncio.run(asyncio.wait_for(_list_goals_error(data), 60))
    (data / "preferences.json").write_text('{"default_source": "cloud"}')
    assert "STORE_NOT_CONFIGURED" in asyncio.run(asyncio.wait_for(_list_goals_error(data), 60))
