"""T30: the switch UX: per-call ``source``, source preference tools and the ``source`` CLI."""

from __future__ import annotations

import asyncio
import json
from pathlib import Path
from typing import Any

import pytest
from mcp.shared.memory import create_connected_server_and_client_session

from lifecoach import cli
from lifecoach.auth import AuthMethod, Principal, principal_scope
from lifecoach.auth.scopes import ALL_SCOPES
from lifecoach.domains import DomainRegistry
from lifecoach.errors import CoachError, ErrorCode
from lifecoach.mcp import build_server
from lifecoach.mcp.goal_tools import service_factory_for
from lifecoach.routing import PREFERENCES_FILE, SourcePreferenceStore, routed_service_factory
from lifecoach.storage import StoreKind, StoreRegistry
from lifecoach.storage.registry import local_factory

L = StoreKind.LOCAL
C = StoreKind.CLOUD


def who() -> Principal:
    return Principal("alice", ALL_SCOPES, AuthMethod.TOKEN)


def call(server: Any, name: str, args: dict[str, Any] | None = None) -> Any:
    async def run() -> Any:
        async with create_connected_server_and_client_session(server._mcp_server) as client:  # noqa: SLF001
            return await client.call_tool(name, args or {})

    with principal_scope(who()):
        return asyncio.run(run())


def error_code(result: Any) -> str:
    assert result.isError
    text = result.content[0].text
    return json.loads(text[text.index("{") :])["code"]


def local_server(root: Path) -> Any:
    registry = StoreRegistry.for_local(root)
    preference = SourcePreferenceStore(root)
    factory = routed_service_factory(registry, DomainRegistry(root / "domains"), preference)
    return build_server(
        service_factory=factory,
        source_preference=preference,
        configured_sources=registry.configured,
    )


@pytest.fixture
def data(tmp_path: Path) -> Path:
    return tmp_path


def test_cloud_only_factory_refuses_another_store(tmp_path: Path) -> None:
    registry = StoreRegistry()
    registry.register(C, local_factory(tmp_path))  # stands in for the cloud store in tests
    build = service_factory_for(registry, C, DomainRegistry())
    with principal_scope(who()):
        assert build("cloud") is not None
        assert build(None) is not None
        with pytest.raises(CoachError) as caught:
            build("local")
        assert caught.value.code is ErrorCode.STORE_NOT_CONFIGURED
        with pytest.raises(CoachError) as bad:
            build("tape")
        assert bad.value.code is ErrorCode.VALIDATION_FAILED


def test_tools_take_source_and_schema_advertises_it(data: Path) -> None:
    server = local_server(data)

    async def schema() -> Any:
        async with create_connected_server_and_client_session(server._mcp_server) as client:  # noqa: SLF001
            tools = await client.list_tools()
            return {tool.name: tool.inputSchema for tool in tools.tools}

    with principal_scope(who()):
        schemas = asyncio.run(schema())
    assert "source" in schemas["list_goals"]["properties"]
    assert "source" in schemas["delete_my_data"]["properties"]
    assert "source" not in schemas["ping"]["properties"]


def test_naming_an_unconfigured_store_on_a_tool_fails(data: Path) -> None:
    server = local_server(data)
    assert error_code(call(server, "list_goals", {"source": "cloud"})) == "STORE_NOT_CONFIGURED"
    assert not call(server, "list_goals", {"source": "local"}).isError


def test_preference_tools_round_trip(data: Path) -> None:
    server = local_server(data)
    shown = json.loads(call(server, "get_source_preference").content[0].text)
    assert shown["saved_default"] is None
    assert shown["effective"] == "local"

    set_cloud = json.loads(
        call(server, "set_source_preference", {"source": "cloud"}).content[0].text
    )
    assert set_cloud["saved_default"] == "cloud"
    assert set_cloud["effective"] is None
    assert "clear" in set_cloud["note"]
    assert error_code(call(server, "list_goals")) == "STORE_NOT_CONFIGURED"

    cleared = json.loads(call(server, "clear_source_preference").content[0].text)
    assert cleared["saved_default"] is None
    assert cleared["effective"] == "local"


def test_preference_tools_reject_bad_values_and_repair_corrupt_file(data: Path) -> None:
    server = local_server(data)
    assert error_code(call(server, "set_source_preference", {"source": "tape"})) == (
        "VALIDATION_FAILED"
    )
    (data / PREFERENCES_FILE).write_text("{not json", encoding="utf-8")
    assert error_code(call(server, "get_source_preference")) == "VALIDATION_FAILED"
    assert error_code(call(server, "list_goals")) == "VALIDATION_FAILED"
    assert not call(server, "clear_source_preference").isError
    assert not (data / PREFERENCES_FILE).exists()


# ---- CLI ----------------------------------------------------------------------------------


@pytest.fixture
def cli_root(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Path:
    monkeypatch.setenv("LIFECOACH_DATA_DIR", str(tmp_path))
    return tmp_path


def run(capsys: pytest.CaptureFixture[str], *argv: str) -> tuple[int, str]:
    code = cli.main(list(argv))
    return code, capsys.readouterr().out


def test_cli_show_set_and_clear(cli_root: Path, capsys: pytest.CaptureFixture[str]) -> None:
    _, out = run(capsys, "source", "show")
    assert "Saved default: none" in out
    assert "Calls without --source use: local" in out

    _, out = run(capsys, "source", "set", "local")
    assert "Default source set to local." in out
    _, out = run(capsys, "source", "show")
    assert "Saved default: local" in out

    code, out = run(capsys, "source", "clear")
    assert code == 0
    assert "Default source cleared." in out


def test_cli_saved_cloud_default_fails_loudly_until_cleared(
    cli_root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code, out = run(capsys, "source", "set", "cloud")
    assert code == 0
    assert "no cloud store" in out
    _, out = run(capsys, "source", "show")
    assert "Calls without --source: " in out
    code, out = run(capsys, "goals")
    assert code == 1
    assert out.startswith("Error:")
    code, _ = run(capsys, "goals", "--source", "local")
    assert code == 0
    run(capsys, "source", "clear")
    assert run(capsys, "goals")[0] == 0


def test_cli_rejects_unknown_source_and_corrupt_file(
    cli_root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    code, out = run(capsys, "source", "set", "tape")
    assert code == 1
    assert "source must be one of" in out
    assert run(capsys, "goals", "--source", "tape")[0] == 1

    (cli_root / PREFERENCES_FILE).write_text('{"default_source": 5}', encoding="utf-8")
    code, out = run(capsys, "source", "show")
    assert code == 1
    assert PREFERENCES_FILE in out
    assert run(capsys, "source", "clear")[0] == 0


def test_cli_source_flag_needs_the_real_stores(
    cli_root: Path, capsys: pytest.CaptureFixture[str]
) -> None:
    class Stub:
        pass

    code, out = cli.main(["goals", "--source", "local"], Stub()), capsys.readouterr().out  # type: ignore[arg-type]
    assert code == 1
    assert "--source cannot be used with an injected service" in out


TOOL_CALLS = [
    ("list_goals", {}),
    ("get_progress", {"goal_id": "missing"}),
    ("weekly_review", {}),
    ("export_my_data", {}),
]


@pytest.mark.parametrize(("name", "args"), TOOL_CALLS)
def test_bad_source_value_is_validation_failed_on_every_family(
    data: Path, name: str, args: dict[str, Any]
) -> None:
    server = local_server(data)
    assert error_code(call(server, name, {**args, "source": "tape"})) == "VALIDATION_FAILED"


@pytest.mark.parametrize(("name", "args"), TOOL_CALLS)
def test_corrupt_preference_fails_tools_that_use_no_explicit_source(
    data: Path, name: str, args: dict[str, Any]
) -> None:
    server = local_server(data)
    (data / PREFERENCES_FILE).write_text("[1]", encoding="utf-8")
    assert error_code(call(server, name, args)) == "VALIDATION_FAILED"
    # An explicit source does not read the preference, so the call is not blocked by it.
    assert error_code(call(server, name, {**args, "source": "cloud"})) == "STORE_NOT_CONFIGURED"


def test_explicit_source_beats_a_saved_default(data: Path) -> None:
    registry = StoreRegistry()
    registry.register(L, local_factory(data))
    registry.register(C, local_factory(data / "cloud-stand-in"))
    preference = SourcePreferenceStore(data)
    preference.set("cloud")
    factory = routed_service_factory(registry, DomainRegistry(data / "domains"), preference)
    with principal_scope(who()):
        assert factory("local") is not None  # named store wins over the saved cloud default
        assert factory() is not None  # no name: the saved cloud default is used
