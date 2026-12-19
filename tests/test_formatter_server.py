"""T23: the formatter MCP server, its service and its entry point."""

from __future__ import annotations

import asyncio
import json
import os
import sys
from datetime import date, timedelta
from pathlib import Path
from typing import Any

import pytest
from mcp import ClientSession, StdioServerParameters
from mcp.client.stdio import stdio_client
from mcp.server.fastmcp import FastMCP
from mcp.shared.memory import create_connected_server_and_client_session

from lifecoach.auth import AuthMethod, Principal, current_principal, principal_scope
from lifecoach.domains import DomainRegistry
from lifecoach.errors import (
    ConflictError,
    NotFoundError,
    StoreNotConfiguredError,
    ValidationFailedError,
)
from lifecoach.format_service import (
    MAX_OPEN_DRAFTS,
    MAX_TRACKED_DRAFTS,
    FormatService,
    RoundCounter,
    as_draft,
    local_store_of,
)
from lifecoach.frameworks.formatter import MAX_ROUNDS
from lifecoach.localfile import DraftGoal
from lifecoach.mcp import formatter_server
from lifecoach.mcp.formatter_tools import format_service_factory_for
from lifecoach.mcp.server import build_server, unprotected_surfaces, unprotected_tools
from lifecoach.models import Goal, GoalState
from lifecoach.service import CoachService
from lifecoach.settings import get_settings
from lifecoach.storage import LocalGoalStore, StoreRegistry

TODAY = date.today()
TOOLS = {"start_draft", "list_drafts", "get_draft", "answer_questions", "finish_goal", "ping"}
FULL = Principal("alice", frozenset({"goals:read", "goals:write"}), AuthMethod.TOKEN)
READ_ONLY = Principal("alice", frozenset({"goals:read"}), AuthMethod.TOKEN)
SOON = (date.today() + timedelta(days=60)).isoformat()
ANSWERS: dict[str, Any] = {
    "domain": "fitness",
    "title": "Run 5k",
    "unit": "km",
    "start_value": "0",
    "target_value": 5,
    "start_date": date.today().isoformat(),
    "deadline": SOON,
    "why": "Energy",
}


@pytest.fixture
def store(tmp_path: Path) -> LocalGoalStore:
    return LocalGoalStore(tmp_path)


@pytest.fixture
def svc(store: LocalGoalStore) -> FormatService:
    ids = iter(f"d{n}" for n in range(100))
    return FormatService(store, "local", RoundCounter(), lambda: TODAY, lambda: next(ids))


# -- service ----------------------------------------------------------------------------------


def test_start_draft_asks_every_question_and_keeps_notes(svc: FormatService) -> None:
    out = svc.start_draft("  I want to run more  ")
    assert out.goal_id == "d0"
    assert out.notes == "I want to run more"
    assert out.answers == ()
    assert [g.field for g in out.gaps] == [
        "domain", "title", "unit", "start_value", "target_value", "start_date", "deadline", "why",
    ]  # fmt: skip
    assert (out.ready, out.rounds_used, out.rounds_left, out.exhausted) == (False, 0, 5, False)


@pytest.mark.parametrize("notes", [None, "", "   "])
def test_blank_notes_are_none(svc: FormatService, notes: str | None) -> None:
    assert svc.start_draft(notes).notes == ""


@pytest.mark.parametrize("notes", ["x" * 2001, "bad\x00text", "esc\x1b[0m"])
def test_bad_notes_are_rejected(svc: FormatService, notes: str) -> None:
    with pytest.raises(ValidationFailedError, match="notes"):
        svc.start_draft(notes)


def test_multiline_notes_are_allowed(svc: FormatService) -> None:
    assert svc.start_draft("a\n\tb").notes == "a\n\tb"
    assert svc.start_draft("a\r\nb").notes == "a\nb"
    assert svc.start_draft("\U0001f468\u200d\U0001f469").notes  # ZWJ sequence


def test_open_drafts_are_capped(svc: FormatService) -> None:
    for _ in range(MAX_OPEN_DRAFTS):
        svc.start_draft()
    with pytest.raises(ConflictError, match="unfinished drafts"):
        svc.start_draft()


def test_a_conflicting_save_keeps_the_round(svc: FormatService, store: LocalGoalStore) -> None:
    draft = svc.start_draft()
    stale = store.get(draft.goal_id)
    store.save_draft(DraftGoal(id=draft.goal_id, title="Changed", updated_at=stale.updated_at))
    real = store.get
    store.get = lambda _id: stale  # type: ignore[method-assign]
    try:
        with pytest.raises(ConflictError):
            svc.answer(draft.goal_id, {"unit": "km"})
    finally:
        store.get = real  # type: ignore[method-assign]
    assert svc.get_draft(draft.goal_id).rounds_used == 0


def test_reading_a_draft_keeps_its_counter_from_being_evicted() -> None:
    counter = RoundCounter()
    counter.take("u", "keep")
    for n in range(MAX_TRACKED_DRAFTS - 1):
        counter.take("u", f"g{n}")
    assert counter.used("u", "keep") == 1
    counter.take("u", "newest")
    assert counter.used("u", "keep") == 1


def test_refund_never_goes_below_zero() -> None:
    counter = RoundCounter()
    counter.refund("u", "g")
    assert counter.used("u", "g") == 0


def test_full_flow_ends_in_a_formatted_goal(svc: FormatService, store: LocalGoalStore) -> None:
    draft = svc.start_draft()
    first = svc.answer(draft.goal_id, {"title": "Run 5k", "unit": "km", "bogus": 1})
    assert first.applied == ("title", "unit")
    assert [(r.field, r.code) for r in first.rejected] == [("?", "UNKNOWN_FIELD")]
    assert first.draft.rounds_used == 1
    assert first.draft.rounds_left == 4
    assert {a.field: a.value for a in first.draft.answers} == {"title": "Run 5k", "unit": "km"}
    rest = {k: v for k, v in ANSWERS.items() if k not in ("title", "unit")}
    second = svc.answer(draft.goal_id, rest)
    assert second.draft.ready
    assert second.draft.gaps == ()
    goal = svc.finish(draft.goal_id)
    assert (goal.id, goal.state, goal.title) == ("d0", GoalState.FORMATTED, "Run 5k")
    stored = store.get_goal("d0")
    assert stored is not None
    assert stored.state is GoalState.FORMATTED
    assert store.list_drafts() == []


def test_a_finished_goal_is_usable_by_the_coach(svc: FormatService, store: LocalGoalStore) -> None:
    draft = svc.start_draft()
    svc.answer(draft.goal_id, ANSWERS)
    svc.finish(draft.goal_id)
    coach = CoachService(store, DomainRegistry(), today=lambda: TODAY)
    assert coach.get_goal("d0").title == "Run 5k"
    assert coach.check_in("d0", 1).goal_id == "d0"


def test_answer_with_nothing_accepted_writes_nothing(
    svc: FormatService, store: LocalGoalStore
) -> None:
    draft = svc.start_draft()
    before = store.get(draft.goal_id)
    out = svc.answer(draft.goal_id, {"title": ""})
    assert out.applied == ()
    assert out.rejected[0].code == "INVALID_VALUE"
    assert store.get(draft.goal_id) == before
    assert out.draft.rounds_used == 1


@pytest.mark.parametrize("answers", [{}, {f"k{n}": 1 for n in range(9)}])
def test_answer_count_is_checked_and_uses_no_round(svc: FormatService, answers: dict) -> None:
    draft = svc.start_draft()
    with pytest.raises(ValidationFailedError, match="between 1 and 8"):
        svc.answer(draft.goal_id, answers)
    assert svc.get_draft(draft.goal_id).rounds_used == 0


def test_rounds_run_out_after_five(svc: FormatService) -> None:
    draft = svc.start_draft()
    for n in range(MAX_ROUNDS):
        out = svc.answer(draft.goal_id, {"title": ""})
        assert out.draft.rounds_used == n + 1
    assert out.draft.exhausted
    assert out.draft.rounds_left == 0
    limited = svc.answer(draft.goal_id, {"title": "Run 5k"})
    assert limited.applied == ()
    assert [r.code for r in limited.rejected] == ["ROUND_LIMIT"]
    assert limited.draft.rounds_used == MAX_ROUNDS
    assert limited.draft.answers == ()
    assert svc.get_draft(draft.goal_id).exhausted


def test_round_counts_are_per_draft(svc: FormatService) -> None:
    a, b = svc.start_draft(), svc.start_draft()
    svc.answer(a.goal_id, {"title": ""})
    assert svc.get_draft(a.goal_id).rounds_used == 1
    assert svc.get_draft(b.goal_id).rounds_used == 0


def test_finish_lists_the_open_gaps(svc: FormatService) -> None:
    draft = svc.start_draft()
    with pytest.raises(ValidationFailedError, match="domain"):
        svc.finish(draft.goal_id)


def test_unknown_and_formatted_goals(svc: FormatService, store: LocalGoalStore) -> None:
    for call in (svc.get_draft, svc.finish, lambda i: svc.answer(i, {"title": "x"})):
        with pytest.raises(NotFoundError):
            call("nope")
    draft = svc.start_draft()
    svc.answer(draft.goal_id, ANSWERS)
    svc.finish(draft.goal_id)
    for call in (svc.get_draft, svc.finish, lambda i: svc.answer(i, {"title": "x"})):
        with pytest.raises(ConflictError, match="already formatted"):
            call("d0")


def test_list_drafts_includes_a_complete_goal_still_in_draft_state(
    svc: FormatService, store: LocalGoalStore
) -> None:
    svc.start_draft()
    complete = Goal("g9", "fitness", "Run", "km", 0, 5, TODAY, TODAY + timedelta(days=60), "Why")
    store.save_goal(Goal.from_dict({**complete.to_dict(), "state": "draft"}))
    drafts = svc.list_drafts().drafts
    assert [d.goal_id for d in drafts] == ["d0", "g9"]
    assert drafts[1].ready
    assert svc.finish("g9").state is GoalState.FORMATTED


def test_as_draft_keeps_a_draft_and_converts_a_goal() -> None:
    draft = DraftGoal(id="x", title="T")
    assert as_draft(draft) is draft
    goal = Goal("g", "d", "t", "u", 1, 2, date(2026, 1, 1), date(2026, 2, 1), "w")
    converted = as_draft(goal)
    assert (converted.id, converted.title, converted.target_value) == ("g", "t", 2)


def test_round_counter_forgets_the_oldest_draft() -> None:
    counter = RoundCounter()
    for n in range(MAX_TRACKED_DRAFTS + 1):
        counter.take("u", f"g{n}")
    assert counter.used("u", "g0") == 0
    assert counter.used("u", f"g{MAX_TRACKED_DRAFTS}") == 1


def test_round_counter_stops_past_the_limit() -> None:
    counter = RoundCounter()
    assert [counter.take("u", "g") for _ in range(8)] == [1, 2, 3, 4, 5, 6, 6, 6]


def test_formatter_needs_the_local_store(tmp_path: Path) -> None:
    assert isinstance(local_store_of(LocalGoalStore(tmp_path)), LocalGoalStore)
    with pytest.raises(StoreNotConfiguredError):
        local_store_of(object())  # type: ignore[arg-type]


# -- MCP tools --------------------------------------------------------------------------------


@pytest.fixture
def server(tmp_path: Path) -> FastMCP:
    factory = format_service_factory_for(StoreRegistry.for_local(tmp_path))
    return build_server(formatter_factory=factory, coach_surfaces=False)


def call(server: FastMCP, who: Principal, name: str, args: dict[str, Any] | None = None) -> Any:
    async def run() -> Any:
        async with create_connected_server_and_client_session(server._mcp_server) as client:  # noqa: SLF001
            return await client.call_tool(name, args or {})

    with principal_scope(who):
        return asyncio.run(run())


def test_the_server_offers_only_formatter_tools_and_all_are_protected(server: FastMCP) -> None:
    names = {t.name for t in server._tool_manager.list_tools()}  # noqa: SLF001
    assert names == TOOLS
    assert unprotected_tools(server) == []
    assert unprotected_surfaces(server) == []
    assert server._resource_manager.list_resources() == []  # noqa: SLF001
    assert server._prompt_manager.list_prompts() == []  # noqa: SLF001


def test_flow_over_mcp(server: FastMCP) -> None:
    started = call(server, FULL, "start_draft", {"notes": "run more"})
    assert started.isError is False
    goal_id = started.structuredContent["goal_id"]
    assert started.structuredContent["notes"] == "run more"
    answered = call(server, FULL, "answer_questions", {"goal_id": goal_id, "answers": ANSWERS})
    assert answered.structuredContent["draft"]["ready"] is True
    shown = call(server, READ_ONLY, "get_draft", {"goal_id": goal_id})
    assert shown.structuredContent["gaps"] == []
    listed = call(server, READ_ONLY, "list_drafts")
    assert [d["goal_id"] for d in listed.structuredContent["drafts"]] == [goal_id]
    done = call(server, FULL, "finish_goal", {"goal_id": goal_id})
    assert done.structuredContent["state"] == "formatted"
    assert call(server, READ_ONLY, "list_drafts").structuredContent["drafts"] == []


def _error(result: Any) -> dict[str, Any]:
    text = result.content[0].text
    return json.loads(text[text.index("{") :])  # type: ignore[no-any-return]


def test_failures_carry_the_error_code(server: FastMCP) -> None:
    result = call(server, FULL, "get_draft", {"goal_id": "nope"})
    assert result.isError is True
    assert _error(result)["code"] == "NOT_FOUND"
    started = call(server, FULL, "start_draft")
    goal_id = started.structuredContent["goal_id"]
    result = call(server, FULL, "finish_goal", {"goal_id": goal_id})
    assert _error(result)["code"] == "VALIDATION_FAILED"


def test_scopes_are_enforced(server: FastMCP) -> None:
    for name, args in (("start_draft", {}), ("finish_goal", {"goal_id": "x"})):
        result = call(server, READ_ONLY, name, args)
        assert result.isError is True
        assert "goals:write" in result.content[0].text
    result = call(server, Principal("a", frozenset(), AuthMethod.TOKEN), "list_drafts")
    assert result.isError is True


def test_users_cannot_see_each_others_drafts(server: FastMCP) -> None:
    goal_id = call(server, FULL, "start_draft").structuredContent["goal_id"]
    bob = Principal("bob", FULL.scopes, AuthMethod.TOKEN)
    assert call(server, bob, "list_drafts").structuredContent["drafts"] == []
    assert call(server, bob, "get_draft", {"goal_id": goal_id}).isError is True


def test_answers_for_unasked_fields_over_mcp(server: FastMCP) -> None:
    goal_id = call(server, FULL, "start_draft").structuredContent["goal_id"]
    call(server, FULL, "answer_questions", {"goal_id": goal_id, "answers": {"title": "A"}})
    again = call(server, FULL, "answer_questions", {"goal_id": goal_id, "answers": {"title": "B"}})
    assert again.structuredContent["rejected"][0]["code"] == "NOT_ASKED"
    shown = call(server, FULL, "get_draft", {"goal_id": goal_id})
    assert shown.structuredContent["answers"] == [{"field": "title", "value": "A"}]


def test_a_boolean_is_not_a_number(server: FastMCP) -> None:
    goal_id = call(server, FULL, "start_draft").structuredContent["goal_id"]
    result = call(
        server, FULL, "answer_questions", {"goal_id": goal_id, "answers": {"start_value": True}}
    )
    assert result.isError is True
    shown = call(server, FULL, "get_draft", {"goal_id": goal_id})
    assert shown.structuredContent["answers"] == []


def test_the_cloud_server_gets_no_formatter_by_default() -> None:
    names = {t.name for t in build_server()._tool_manager.list_tools()}  # noqa: SLF001
    assert not names & TOOLS - {"ping"}


# -- entry point ------------------------------------------------------------------------------


def test_main_serves_stdio_as_the_local_principal(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path
) -> None:
    seen: list[tuple[str, frozenset[str], str]] = []

    def fake_run(_self: FastMCP, transport: str) -> None:
        seen.append((current_principal().user_id, current_principal().scopes, transport))

    monkeypatch.setattr(FastMCP, "run", fake_run)
    monkeypatch.setenv("LIFECOACH_LOCAL_USER_ID", "solo")
    monkeypatch.setenv("LIFECOACH_DATA_DIR", str(tmp_path))
    get_settings.cache_clear()
    try:
        assert formatter_server.main() == 0
    finally:
        get_settings.cache_clear()
    assert seen == [("solo", frozenset({"goals:read", "goals:write"}), "stdio")]


def test_main_reports_an_unusable_data_dir(
    monkeypatch: pytest.MonkeyPatch, tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    blocker = tmp_path / "file"
    blocker.write_text("x")
    monkeypatch.setenv("LIFECOACH_DATA_DIR", str(blocker / "sub"))
    assert formatter_server.main() == formatter_server.EXIT_STARTUP_ERROR
    assert "lifecoach-mcp-formatter:" in capsys.readouterr().err


async def _stdio_session(data: Path) -> tuple[str, list[str], str, str]:
    env = {**os.environ, "LIFECOACH_DATA_DIR": str(data)}
    params = StdioServerParameters(
        command=sys.executable, args=["-m", "lifecoach.mcp.formatter_server"], env=env
    )
    async with stdio_client(params) as (read, write), ClientSession(read, write) as session:
        init = await session.initialize()
        tools = await session.list_tools()
        started = await session.call_tool("start_draft", {})
        goal_id = started.structuredContent["goal_id"]
        today = date.today()
        answers = {
            **ANSWERS,
            "start_date": today.isoformat(),
            "deadline": (today + timedelta(days=60)).isoformat(),
        }
        await session.call_tool("answer_questions", {"goal_id": goal_id, "answers": answers})
        done = await session.call_tool("finish_goal", {"goal_id": goal_id})
        return init.serverInfo.name, [t.name for t in tools.tools], goal_id, done.content[0].text


def test_formatter_module_works_end_to_end_over_stdio(tmp_path: Path) -> None:
    name, tools, goal_id, _ = asyncio.run(asyncio.wait_for(_stdio_session(tmp_path), 60))
    assert name == formatter_server.FORMATTER_NAME
    assert set(tools) == TOOLS
    stored = LocalGoalStore(tmp_path).get_goal(goal_id)
    assert stored is not None
    assert stored.title == "Run 5k"
