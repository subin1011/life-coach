"""Data portability and deletion (T51): file-store erasure, service, tools, CLI, audit."""

from __future__ import annotations

import asyncio
import json
import stat
from datetime import date, datetime, timezone
from pathlib import Path
from typing import Any

import pytest
from mcp.shared.memory import create_connected_server_and_client_session

from lifecoach import cli
from lifecoach.audit import InMemoryAuditSink
from lifecoach.auth import AuthMethod, Principal, principal_scope
from lifecoach.domains import DomainRegistry
from lifecoach.errors import ValidationFailedError
from lifecoach.localfile import DraftGoal
from lifecoach.mcp import build_server
from lifecoach.mcp.goal_tools import service_factory_for
from lifecoach.mcp.guardrails import Guardrails, erases_caller
from lifecoach.mcp.server import unprotected_tools
from lifecoach.models import CheckIn
from lifecoach.ratelimit import SlidingWindowRateLimiter
from lifecoach.service import ERASE_CONFIRMATION, CoachService
from lifecoach.storage import LocalGoalStore, StoreKind, StoreRegistry
from storage_contract import make_goal

NOW = datetime(2026, 3, 1, 9, 0, tzinfo=timezone.utc)
FULL = frozenset({"data:export", "data:delete", "goals:read"})


def user_dir(root: Path, user: str = "alice") -> Path:
    return root / "users" / user


def populate(root: Path, user: str = "alice") -> LocalGoalStore:
    store = LocalGoalStore(root, user)
    goal = store.save_goal(make_goal(1))
    store.save_goal(
        make_goal(1, title="Edited", updated_at=goal.updated_at),
    )
    store.add_check_in(CheckIn(goal.id, date(2026, 1, 5), 1.0, "a note"))
    store.add_check_in(CheckIn(goal.id, date(2026, 1, 6), 2.0))  # second write -> backup
    store.run_idempotent("create_goal", "k", "fp", lambda unit, attempt: {"v": 1})
    store.save_draft(DraftGoal(id="draft1", title="Half a thought"))
    return store


# -- LocalGoalStore -------------------------------------------------------------------------


def test_local_export_includes_drafts_and_check_ins(tmp_path: Path) -> None:
    store = populate(tmp_path)
    data = store.export_data()
    assert [g.title for g in data.goals] == ["Edited"]
    assert [c.value for c in data.check_ins] == [1.0, 2.0]
    assert [d["id"] for d in data.drafts] == ["draft1"]
    assert data.drafts[0]["title"] == "Half a thought"


def test_local_delete_removes_everything_but_the_empty_lock_file(tmp_path: Path) -> None:
    store = populate(tmp_path)
    assert list(user_dir(tmp_path).glob("*.bak.*"))
    nested = user_dir(tmp_path) / "stray" / "deep"
    nested.mkdir(parents=True)
    (nested / "x.json").write_text("{}", encoding="utf-8")
    (user_dir(tmp_path) / "dangling").symlink_to(tmp_path / "missing")
    report = store.delete_all_data()
    assert (report.goals, report.check_ins, report.drafts) == (1, 2, 1)
    assert [p.name for p in user_dir(tmp_path).iterdir()] == [".lock"]
    assert store.export_data().goals == ()
    assert store.delete_all_data().goals == 0


def test_local_delete_leaves_other_users_and_shared_folders(tmp_path: Path) -> None:
    (tmp_path / "domains").mkdir()
    (tmp_path / "domains" / "custom.json").write_text("{}", encoding="utf-8")
    populate(tmp_path, "bob")
    populate(tmp_path).delete_all_data()
    assert (tmp_path / "domains" / "custom.json").exists()
    assert len(LocalGoalStore(tmp_path, "bob").list_goals()) == 1


def test_local_delete_erases_a_corrupt_store_too(tmp_path: Path) -> None:
    store = populate(tmp_path)
    (user_dir(tmp_path) / "goals.json").write_text("{not json", encoding="utf-8")
    report = store.delete_all_data()
    assert (report.goals, report.check_ins, report.drafts) == (0, 2, 0)
    assert [p.name for p in user_dir(tmp_path).iterdir()] == [".lock"]


# -- service --------------------------------------------------------------------------------


def make_service(root: Path, user: str = "alice") -> CoachService:
    return CoachService(
        LocalGoalStore(root, user),
        DomainRegistry(root / "d"),
        today=NOW.date,
        now=lambda: NOW,
    )


def test_service_export_is_a_versioned_envelope(tmp_path: Path) -> None:
    populate(tmp_path)
    out = make_service(tmp_path).export_data()
    assert out.format == "lifecoach.export.v1"
    assert out.exported_at == NOW
    assert [g.title for g in out.goals] == ["Edited"]
    assert [c.note for c in out.check_ins] == ["a note", ""]
    assert out.drafts[0]["id"] == "draft1"
    json.loads(out.model_dump_json())


def test_service_delete_requires_the_exact_phrase_and_touches_nothing_otherwise(
    tmp_path: Path,
) -> None:
    populate(tmp_path)
    service = make_service(tmp_path)
    for wrong in ("", "delete all my data", "DELETE ALL MY DATA ", "yes"):
        with pytest.raises(ValidationFailedError, match="DELETE ALL MY DATA"):
            service.delete_all_data(wrong)
    assert len(LocalGoalStore(tmp_path, "alice").list_goals()) == 1


def test_service_delete_reports_counts(tmp_path: Path) -> None:
    populate(tmp_path)
    out = make_service(tmp_path).delete_all_data(ERASE_CONFIRMATION)
    assert (out.goals_deleted, out.check_ins_deleted, out.drafts_deleted) == (1, 2, 1)


# -- MCP tools ------------------------------------------------------------------------------


def principal(scopes: frozenset[str], user: str = "alice") -> Principal:
    return Principal(user, scopes, AuthMethod.TOKEN)


def build(root: Path, guardrails: Guardrails | None = None) -> Any:
    factory = service_factory_for(StoreRegistry.for_local(root), StoreKind.LOCAL, DomainRegistry())
    return build_server(service_factory=factory, guardrails=guardrails)


def call(server: Any, who: Principal, name: str, args: dict[str, Any] | None = None) -> Any:
    async def run() -> Any:
        async with create_connected_server_and_client_session(server._mcp_server) as client:  # noqa: SLF001
            return await client.call_tool(name, args or {})

    with principal_scope(who):
        return asyncio.run(run())


def test_tools_are_registered_protected_and_annotated(tmp_path: Path) -> None:
    server = build(tmp_path)

    async def listing() -> Any:
        async with create_connected_server_and_client_session(server._mcp_server) as client:  # noqa: SLF001
            return {t.name: t for t in (await client.list_tools()).tools}

    tools = asyncio.run(listing())
    assert unprotected_tools(server) == []
    assert tools["export_my_data"].annotations.readOnlyHint is True
    erase = tools["delete_my_data"]
    assert erase.annotations.destructiveHint is True
    assert erase.inputSchema["required"] == ["confirm"]
    assert ERASE_CONFIRMATION in (erase.description or "")
    assert "export_my_data" in (erase.description or "")


def test_export_needs_its_scope(tmp_path: Path) -> None:
    result = call(build(tmp_path), principal(frozenset({"goals:read"})), "export_my_data")
    assert result.isError is True
    assert "data:export" in result.content[0].text


def test_export_returns_the_users_data_only(tmp_path: Path) -> None:
    populate(tmp_path)
    populate(tmp_path, "bob")
    server = build(tmp_path)
    result = call(server, principal(frozenset({"data:export"})), "export_my_data")
    assert result.isError is False
    assert result.structuredContent["format"] == "lifecoach.export.v1"
    assert len(result.structuredContent["goals"]) == 1
    assert len(result.structuredContent["check_ins"]) == 2


def test_delete_needs_its_own_scope_and_the_export_scope_is_not_enough(tmp_path: Path) -> None:
    populate(tmp_path)
    result = call(
        build(tmp_path),
        principal(frozenset({"data:export"})),
        "delete_my_data",
        {"confirm": ERASE_CONFIRMATION},
    )
    assert result.isError is True
    assert "data:delete" in result.content[0].text
    assert len(LocalGoalStore(tmp_path, "alice").list_goals()) == 1


def test_delete_with_a_wrong_phrase_fails_with_a_stable_code_and_erases_nothing(
    tmp_path: Path,
) -> None:
    populate(tmp_path)
    result = call(build(tmp_path), principal(FULL), "delete_my_data", {"confirm": "please"})
    assert result.isError is True
    text = result.content[0].text
    assert json.loads(text[text.index("{") :])["code"] == "VALIDATION_FAILED"
    assert len(LocalGoalStore(tmp_path, "alice").list_goals()) == 1


def test_delete_erases_only_the_callers_data(tmp_path: Path) -> None:
    populate(tmp_path)
    populate(tmp_path, "bob")
    result = call(
        build(tmp_path), principal(FULL), "delete_my_data", {"confirm": ERASE_CONFIRMATION}
    )
    assert result.structuredContent == {
        "goals_deleted": 1,
        "check_ins_deleted": 2,
        "drafts_deleted": 1,
    }
    assert LocalGoalStore(tmp_path, "alice").list_goals() == []
    assert len(LocalGoalStore(tmp_path, "bob").list_goals()) == 1


def test_a_successful_erase_is_not_audited_but_a_refused_one_is(tmp_path: Path) -> None:
    populate(tmp_path)
    sink = InMemoryAuditSink()
    server = build(tmp_path, Guardrails(SlidingWindowRateLimiter(100, 60), sink))
    call(server, principal(FULL), "delete_my_data", {"confirm": "nope"})
    call(server, principal(FULL), "export_my_data")
    call(server, principal(FULL), "delete_my_data", {"confirm": ERASE_CONFIRMATION})
    assert [e.tool for e in sink.events] == ["delete_my_data", "export_my_data"]
    assert sink.events[0].outcome != "ok"
    assert sink.events[1].outcome == "ok"


def test_erases_caller_marks_only_the_tool_it_decorates() -> None:
    sink = InMemoryAuditSink()
    guardrails = Guardrails(None, sink)

    @erases_caller
    def erase() -> str:
        return "gone"

    def plain() -> str:
        return "kept"

    with principal_scope(principal(frozenset())):
        guardrails.wrap(erase)()
        guardrails.wrap(plain)()
    assert [e.tool for e in sink.events] == ["plain"]


# -- CLI ------------------------------------------------------------------------------------


def test_cli_export_to_stdout_and_to_an_owner_only_file(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    populate(tmp_path)
    service = make_service(tmp_path)
    assert cli.main(["export"], service) == 0
    assert json.loads(capsys.readouterr().out)["format"] == "lifecoach.export.v1"
    target = tmp_path / "out" / "export.json"
    target.parent.mkdir()
    target.write_text("old", encoding="utf-8")
    target.chmod(0o644)
    assert cli.main(["export", "--out", str(target)], service) == 0
    assert f"Exported to {target}" in capsys.readouterr().out
    assert json.loads(target.read_text(encoding="utf-8"))["goals"][0]["title"] == "Edited"
    assert stat.S_IMODE(target.stat().st_mode) == 0o600


def test_cli_erase_needs_the_phrase(tmp_path: Path, capsys: pytest.CaptureFixture[str]) -> None:
    populate(tmp_path)
    service = make_service(tmp_path)
    assert cli.main(["erase"], service) == 1
    assert "DELETE ALL MY DATA" in capsys.readouterr().out
    assert cli.main(["erase", "--confirm", ERASE_CONFIRMATION], service) == 0
    assert "Erased 1 goal(s), 1 draft(s) and 2 check-in(s)." in capsys.readouterr().out
    assert LocalGoalStore(tmp_path, "alice").list_goals() == []


def test_a_successful_erase_leaves_an_operator_log_line(
    tmp_path: Path, caplog: pytest.LogCaptureFixture
) -> None:
    populate(tmp_path)
    with caplog.at_level("WARNING", logger="lifecoach.mcp.guardrails"):
        call(
            build(tmp_path, Guardrails(None, InMemoryAuditSink())),
            principal(FULL),
            "delete_my_data",
            {"confirm": ERASE_CONFIRMATION},
        )
    assert [r.getMessage().split(" (")[0] for r in caplog.records] == ["erasure completed"]
    assert "Half a thought" not in caplog.text


def test_local_counts_survive_one_corrupt_file(tmp_path: Path) -> None:
    store = populate(tmp_path)
    (user_dir(tmp_path) / "checkins.json").write_text("nope", encoding="utf-8")
    report = store.delete_all_data()
    assert (report.goals, report.check_ins, report.drafts) == (1, 0, 1)


def test_cli_export_to_an_unwritable_path_is_a_clean_error(
    tmp_path: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code = cli.main(
        ["export", "--out", str(tmp_path / "missing" / "x.json")], make_service(tmp_path)
    )
    assert code == 1
    assert "Cannot write" in capsys.readouterr().out
