"""Skill pack format, loader, registry and MCP exposure (T36)."""

from __future__ import annotations

import asyncio
import json
import os
from pathlib import Path
from typing import Any

import pytest
from mcp.shared.exceptions import McpError
from mcp.shared.memory import create_connected_server_and_client_session
from pydantic import AnyUrl

from lifecoach import skillpacks
from lifecoach.auth import AuthMethod, Principal, principal_scope
from lifecoach.dto import PACK_NOTICE
from lifecoach.mcp import build_server
from lifecoach.mcp.guidance import COACHING_FLOW
from lifecoach.mcp.server import unprotected_surfaces
from lifecoach.skillpacks import PackError, PackRegistry, load_pack
from lifecoach.skillpacks import pack as pack_module
from lifecoach.skillpacks import registry as registry_module


def manifest(**over: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "schema_version": 1,
        "key": "demo",
        "title": "Demo pack",
        "version": "1.2.3",
        "description": "Synthetic pack.",
        "domains": ["career"],
        "sections": [{"id": "intro", "title": "Intro", "file": "intro.md"}],
    }
    base.update(over)
    return base


def make_pack(root: Path, key: str = "demo", **over: Any) -> Path:
    directory = root / key
    directory.mkdir(parents=True)
    (directory / "intro.md").write_text("# Intro\nBe kind.\n", encoding="utf-8")
    (directory / "pack.json").write_text(json.dumps(manifest(key=key, **over)), encoding="utf-8")
    return directory


def test_loads_a_valid_pack(tmp_path: Path) -> None:
    pack = load_pack(make_pack(tmp_path))
    assert (pack.key, pack.version, pack.domains) == ("demo", "1.2.3", ("career",))
    assert pack.sections[0].id == "intro"
    assert "Be kind." in pack.sections[0].body


@pytest.mark.parametrize(
    "over",
    [
        {"schema_version": 2},
        {"schema_version": True},
        {"schema_version": 1.0},
        {"title": "A\nB"},
        {
            "sections": [
                {"id": "a", "title": "A", "file": "intro.md"},
                {"id": "b", "title": "B", "file": "intro.md"},
            ]
        },
        {"key": "Bad Key"},
        {"key": "other"},
        {"version": "1.2"},
        {"version": "1.2.3\n"},
        {"domains": ["career\n"]},
        {"version": 1},
        {"title": ""},
        {"title": "x" * 81},
        {"description": 5},
        {"domains": []},
        {"domains": "career"},
        {"domains": ["Career"]},
        {"domains": ["a", "a"]},
        {"sections": []},
        {"sections": "x"},
        {"sections": [{"id": "a", "title": "A"}]},
        {"sections": [{"id": "a", "title": "A", "file": "a.txt"}]},
        {"sections": [{"id": "a", "title": "A", "file": 3}]},
        {"sections": [{"id": "A!", "title": "A", "file": "intro.md"}]},
        {"sections": [{"id": "a", "title": "", "file": "intro.md"}]},
        {"sections": [{"id": "a", "title": "A", "file": "../x.md"}]},
        {"sections": [{"id": "a", "title": "A", "file": "/etc/x.md"}]},
        {"sections": [{"id": "a", "title": "A", "file": "a\\b.md"}]},
        {"sections": [{"id": "a", "title": "A", "file": " intro.md"}]},
        {"sections": [{"id": "a", "title": "A", "file": "missing.md"}]},
        {"sections": [{"id": "a", "title": "A", "file": "intro.md", "extra": 1}]},
        {
            "sections": [
                {"id": "a", "title": "A", "file": "intro.md"},
                {"id": "a", "title": "B", "file": "intro.md"},
            ]
        },
        {
            "sections": [
                {"id": f"s{i}", "title": "A", "file": "intro.md"}
                for i in range(pack_module.MAX_SECTIONS + 1)
            ]
        },
    ],
)
def test_rejects_invalid_manifest(tmp_path: Path, over: dict[str, Any]) -> None:
    directory = make_pack(tmp_path / "x", **{k: v for k, v in over.items() if k != "key"})
    if "key" in over:
        (directory / "pack.json").write_text(json.dumps(manifest(**over)), encoding="utf-8")
    with pytest.raises(PackError) as caught:
        load_pack(directory)
    assert str(tmp_path) not in str(caught.value)


def test_rejects_hostile_json_and_fifos(tmp_path: Path) -> None:
    directory = make_pack(tmp_path)
    for text in ['{"a": ' + "9" * 5000 + "}", "[" * 100_000]:
        write_manifest(directory, text)
        with pytest.raises(PackError):
            load_pack(directory)
    (directory / "pack.json").unlink()
    os.mkfifo(directory / "pack.json")
    with pytest.raises(PackError, match="regular"):
        load_pack(directory)


def write_manifest(directory: Path, text: str) -> None:
    (directory / "pack.json").write_text(text, encoding="utf-8")


def test_rejects_bad_manifest_files(tmp_path: Path) -> None:
    directory = make_pack(tmp_path)
    for text in ["{", "[]", '{"key": "demo", "key": "demo"}', json.dumps({**manifest(), "x": 1})]:
        write_manifest(directory, text)
        with pytest.raises(PackError):
            load_pack(directory)
    (directory / "pack.json").write_bytes(b"\xff\xfe")
    with pytest.raises(PackError, match="UTF-8"):
        load_pack(directory)
    write_manifest(directory, " " * (pack_module.MAX_MANIFEST_BYTES + 1))
    with pytest.raises(PackError, match="larger"):
        load_pack(directory)
    (directory / "pack.json").unlink()
    with pytest.raises(PackError, match="cannot be read"):
        load_pack(directory)


def test_rejects_bad_section_files(tmp_path: Path) -> None:
    directory = make_pack(tmp_path)
    intro = directory / "intro.md"
    intro.write_text("   \n", encoding="utf-8")
    with pytest.raises(PackError, match="empty"):
        load_pack(directory)
    intro.write_text("x" * (pack_module.MAX_SECTION_BYTES + 1), encoding="utf-8")
    with pytest.raises(PackError, match="larger"):
        load_pack(directory)
    intro.unlink()
    intro.mkdir()
    with pytest.raises(PackError, match="cannot be read"):
        load_pack(directory)


def test_rejects_symlinks_and_non_directories(tmp_path: Path) -> None:
    outside = tmp_path / "secret.md"
    outside.write_text("secret", encoding="utf-8")
    directory = make_pack(tmp_path / "p")
    (directory / "intro.md").unlink()
    os.symlink(outside, directory / "intro.md")
    with pytest.raises(PackError, match="symbolic"):
        load_pack(directory)
    link = tmp_path / "linked"
    os.symlink(directory, link)
    with pytest.raises(PackError, match="not a pack directory"):
        load_pack(link)
    with pytest.raises(PackError, match="not a pack directory"):
        load_pack(outside)


def test_rejects_oversized_pack_in_total(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    monkeypatch.setattr(pack_module, "MAX_PACK_BYTES", 10)
    with pytest.raises(PackError, match="pack text"):
        load_pack(make_pack(tmp_path))


def test_registry_overrides_and_reports_problems(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    builtin = tmp_path / "builtin"
    user = tmp_path / "user"
    make_pack(builtin, "alpha", title="Built-in alpha")
    make_pack(builtin, "beta")
    make_pack(user, "alpha", title="My alpha")
    make_pack(user, "broken", version="nope")
    make_pack(user, "zz1")
    monkeypatch.setattr(registry_module, "MAX_PACKS", 3)
    make_pack(user, "zz2")
    (user / ".hidden").mkdir()
    (user / "note.txt").write_text("not a pack", encoding="utf-8")
    monkeypatch.setattr(registry_module, "BUILTIN_DIR", builtin)
    registry = PackRegistry(user)
    assert [p.key for p in registry.all()] == ["alpha", "beta", "zz1"]
    assert registry.get("alpha").title == "My alpha"  # type: ignore[union-attr]
    assert registry.get("zzz") is None
    assert {p.pack for p in registry.problems} == {"broken", "zz2"}
    assert str(tmp_path) not in registry.problems[0].reason


def test_registry_survives_an_unlistable_directory(
    tmp_path: Path, monkeypatch: pytest.MonkeyPatch
) -> None:
    (tmp_path / "packs").mkdir()
    real = Path.iterdir

    def broken(self: Path) -> Any:
        if self.name == "packs":
            raise PermissionError("denied")
        return real(self)

    monkeypatch.setattr(Path, "iterdir", broken)
    registry = PackRegistry(tmp_path / "packs")
    assert registry.problems[0].reason == "cannot list the packs directory"


def test_registry_builtin_is_valid_and_user_dir_optional(tmp_path: Path) -> None:
    assert PackRegistry().problems == []
    assert PackRegistry(tmp_path / "missing").all() == PackRegistry().all()
    assert skillpacks.BUILTIN_DIR.is_dir()
    make_pack(tmp_path / "u", "mine")
    assert "mine" in [p.key for p in PackRegistry(tmp_path / "u").all()]


def test_builtin_packs_ship_in_package_data() -> None:
    config = (Path(__file__).parents[1] / "pyproject.toml").read_text(encoding="utf-8")
    assert "skillpacks/builtin/**/*" in config


PRINCIPAL = Principal("alice", frozenset(), AuthMethod.TOKEN)


def run(server: Any, action: Any) -> Any:
    async def go() -> Any:
        async with create_connected_server_and_client_session(server._mcp_server) as client:  # noqa: SLF001
            return await action(client)

    with principal_scope(PRINCIPAL):
        return asyncio.run(go())


@pytest.fixture
def served(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> Any:
    monkeypatch.setattr(registry_module, "BUILTIN_DIR", tmp_path / "no-builtin")
    make_pack(tmp_path / "u", "demo")
    return build_server(packs=PackRegistry(tmp_path / "u"))


def read_json(server: Any, uri: str) -> Any:
    result = run(server, lambda c: c.read_resource(AnyUrl(uri)))
    assert result.contents[0].mimeType == "application/json"
    return json.loads(result.contents[0].text)


def test_packs_are_public_resources_without_scopes_or_a_service(served: Any) -> None:
    listing = read_json(served, "lifecoach://packs")
    assert listing["notice"] == PACK_NOTICE
    assert listing["packs"] == [
        {
            "key": "demo",
            "title": "Demo pack",
            "version": "1.2.3",
            "description": "Synthetic pack.",
            "domains": ["career"],
            "section_ids": ["intro"],
        }
    ]
    full = read_json(served, "lifecoach://packs/demo")
    assert full["notice"] == PACK_NOTICE
    assert full["sections"][0]["body"].startswith("# Intro")
    assert unprotected_surfaces(served) == []


def test_default_server_serves_only_builtin_packs() -> None:
    served_keys = [p["key"] for p in read_json(build_server(), "lifecoach://packs")["packs"]]
    assert served_keys == [p.key for p in PackRegistry().all()]
    assert "relationships" in served_keys


@pytest.mark.parametrize("key", ["nope", "Bad%20Key", "demo%0A"])
def test_unknown_pack_is_not_found(served: Any, key: str) -> None:
    async def go(client: Any) -> str:
        try:
            await client.read_resource(AnyUrl(f"lifecoach://packs/{key}"))
        except McpError as error:
            return str(error.error.message)
        raise AssertionError("expected an error")

    assert "NOT_FOUND" in run(served, go)


def test_instructions_point_at_packs_and_stay_short() -> None:
    assert "lifecoach://packs" in COACHING_FLOW
    assert len(COACHING_FLOW) <= 2000
