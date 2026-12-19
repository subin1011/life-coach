"""T28: the combined local and cloud view: merge rules, store status, the tool, settings."""

import json
from dataclasses import dataclass
from datetime import date, datetime, timezone
from typing import Any

import pytest
from mcp.server.fastmcp import FastMCP
from pydantic import ValidationError

from lifecoach.auth import local_principal, principal_scope
from lifecoach.auth.scopes import ALL_SCOPES, PROGRESS_READ, declared_scope
from lifecoach.cloud_client import cloud_reader_from_settings
from lifecoach.combined import (
    CLOUD_NOT_CONFIGURED_MESSAGE,
    CLOUD_UNAVAILABLE_MESSAGE,
    CloudUnavailableError,
    combined_view,
    merge_reports,
)
from lifecoach.dto import GoalOut, MilestoneOut, ProgressOut, SourceInfo
from lifecoach.mcp.combined_tools import register_combined_tools
from lifecoach.models import GoalState, GoalStatus, Pace
from lifecoach.settings import Settings
from lifecoach.storage import StoreKind

NOW = datetime(2026, 12, 19, tzinfo=timezone.utc)


pytestmark = pytest.mark.anyio


def _report(
    goal_id: str,
    kind: StoreKind,
    *,
    origin: str | None = None,
    deadline: date = date(2027, 6, 1),
) -> ProgressOut:
    goal = GoalOut(
        id=goal_id,
        domain="career",
        title="Ship it",
        unit="pages",
        start_value=0,
        target_value=10,
        start_date=date(2026, 12, 1),
        deadline=deadline,
        why="Because",
        status=GoalStatus.ACTIVE,
        state=GoalState.FORMATTED,
        schema_version=1,
        updated_at=NOW,
        source=SourceInfo(kind=kind.value, origin_id=origin),
    )
    return ProgressOut(
        goal=goal,
        current=2,
        percent=20.0,
        pace=Pace.ON_TRACK,
        next_milestone=MilestoneOut(on=date(2027, 1, 1), value=4),
    )


def test_goals_in_one_store_are_listed_in_deadline_then_id_order() -> None:
    later = _report("b", StoreKind.LOCAL, deadline=date(2027, 9, 1))
    sooner = _report("c", StoreKind.LOCAL, deadline=date(2027, 2, 1))
    tie = _report("a", StoreKind.LOCAL, deadline=date(2027, 9, 1))
    merged = merge_reports([later, sooner, tie], [])
    assert [item.report.goal.id for item in merged] == ["c", "a", "b"]
    assert all(item.also_in == () for item in merged)


def test_a_local_copy_of_a_cloud_goal_is_shown_once_on_the_cloud_original() -> None:
    original = _report("g1", StoreKind.CLOUD)
    copy = _report("g2", StoreKind.LOCAL, origin="g1")
    merged = merge_reports([copy], [original])
    assert len(merged) == 1
    assert merged[0].report.goal.id == "g1"
    assert merged[0].also_in == (StoreKind.LOCAL,)


def test_a_cloud_copy_of_a_local_goal_is_shown_once_on_the_local_original() -> None:
    original = _report("g1", StoreKind.LOCAL)
    copy = _report("g2", StoreKind.CLOUD, origin="g1")
    merged = merge_reports([original], [copy])
    assert [item.report.goal.id for item in merged] == ["g1"]
    assert merged[0].also_in == (StoreKind.CLOUD,)


def test_a_copy_whose_original_is_not_listed_stays_visible_on_its_own() -> None:
    copy = _report("g2", StoreKind.LOCAL, origin="gone")
    merged = merge_reports([copy], [])
    assert [item.report.goal.id for item in merged] == ["g2"]
    assert merged[0].also_in == ()


def test_several_copies_of_one_goal_are_all_recorded_on_the_original() -> None:
    original = _report("g1", StoreKind.CLOUD)
    first = _report("g2", StoreKind.LOCAL, origin="g1")
    second = _report("g3", StoreKind.LOCAL, origin="g1")
    merged = merge_reports([first, second], [original])
    assert [item.report.goal.id for item in merged] == ["g1"]
    assert merged[0].also_in == (StoreKind.LOCAL, StoreKind.LOCAL)


@dataclass
class _FakeCloud:
    reports_result: list[ProgressOut] | None = None
    error: Exception | None = None

    async def reports(self) -> list[ProgressOut]:
        if self.error is not None:
            raise self.error
        assert self.reports_result is not None
        return self.reports_result


async def test_view_without_a_cloud_store_reports_it_as_not_configured() -> None:
    view = await combined_view([_report("l1", StoreKind.LOCAL)], None)
    assert [item.report.goal.id for item in view.goals] == ["l1"]
    statuses = {source.kind: (source.status, source.message) for source in view.sources}
    assert statuses[StoreKind.LOCAL][0] == "ok"
    assert statuses[StoreKind.CLOUD] == ("not_configured", CLOUD_NOT_CONFIGURED_MESSAGE)


async def test_view_merges_both_stores_and_reports_both_as_ok() -> None:
    cloud = _FakeCloud(reports_result=[_report("c1", StoreKind.CLOUD)])
    view = await combined_view([_report("l1", StoreKind.LOCAL)], cloud)
    assert {item.report.goal.id for item in view.goals} == {"c1", "l1"}
    assert [source.status for source in view.sources] == ["ok", "ok"]


async def test_an_unreadable_cloud_shows_local_goals_with_a_generic_message() -> None:
    cloud = _FakeCloud(error=CloudUnavailableError("ConnectError"))
    view = await combined_view([_report("l1", StoreKind.LOCAL)], cloud)
    assert [item.report.goal.id for item in view.goals] == ["l1"]
    cloud_status = view.sources[1]
    assert cloud_status.kind is StoreKind.CLOUD
    assert cloud_status.status == "unavailable"
    assert cloud_status.message == CLOUD_UNAVAILABLE_MESSAGE
    assert "ConnectError" not in cloud_status.message


class _FakeLocal:
    def __init__(self, reports: list[ProgressOut]) -> None:
        self._reports = reports

    def reports(self) -> list[ProgressOut]:
        return self._reports


async def test_the_tool_is_read_only_scoped_to_progress_and_returns_the_merged_view() -> None:
    server = FastMCP("test")
    cloud = _FakeCloud(reports_result=[_report("c1", StoreKind.CLOUD)])
    register_combined_tools(
        server,
        local_service=lambda: _FakeLocal([_report("l1", StoreKind.LOCAL)]),  # type: ignore[arg-type,return-value]
        cloud=cloud,
    )
    tool = server._tool_manager.get_tool("combined_progress")  # noqa: SLF001
    assert tool is not None
    assert declared_scope(tool.fn) == PROGRESS_READ
    assert tool.annotations is not None
    assert tool.annotations.readOnlyHint is True
    with principal_scope(local_principal("local", ALL_SCOPES)):
        content, _ = await server.call_tool("combined_progress", {})
    payload: dict[str, Any] = json.loads(content[0].text)  # type: ignore[attr-defined]
    assert {goal["report"]["goal"]["id"] for goal in payload["goals"]} == {"c1", "l1"}


def _settings(**overrides: Any) -> Settings:
    return Settings(_env_file=None, **overrides)  # type: ignore[call-arg]


def test_cloud_settings_are_both_or_neither() -> None:
    assert _settings().cloud_url is None
    with pytest.raises(ValidationError, match="must be set together"):
        _settings(cloud_url="https://cloud.example.com/mcp")
    with pytest.raises(ValidationError, match="must be set together"):
        _settings(cloud_token="t0ken-value")


def test_cloud_url_must_be_https_except_on_localhost() -> None:
    _settings(cloud_url="https://cloud.example.com/mcp", cloud_token="t")
    _settings(cloud_url="http://localhost:8000/mcp", cloud_token="t")
    with pytest.raises(ValidationError, match="must be an https URL"):
        _settings(cloud_url="http://cloud.example.com/mcp", cloud_token="t")


def test_the_token_is_hidden_from_settings_output() -> None:
    settings = _settings(cloud_url="https://cloud.example.com/mcp", cloud_token="secret-token")
    assert "secret-token" not in repr(settings)
    assert cloud_reader_from_settings(_settings()) is None
    assert cloud_reader_from_settings(settings) is not None


def test_a_merged_view_round_trips_to_json() -> None:
    view = merge_reports([_report("l1", StoreKind.LOCAL)], [])
    assert json.loads(view[0].model_dump_json())["also_in"] == []
