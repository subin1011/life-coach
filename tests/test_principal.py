import asyncio
import inspect
import json
from pathlib import Path

import pytest

from lifecoach.auth import (
    AuthMethod,
    Principal,
    current_principal,
    local_principal,
    principal_scope,
    repository_for_principal,
)
from lifecoach.errors import (
    ErrorCode,
    ForbiddenError,
    StoreNotConfiguredError,
    UnauthenticatedError,
    ValidationFailedError,
)
from lifecoach.mcp import build_server
from lifecoach.service import CoachService
from lifecoach.storage import JsonFileRepository, StoreKind, StoreRegistry


def test_missing_principal_is_unauthenticated() -> None:
    with pytest.raises(UnauthenticatedError) as info:
        current_principal()
    assert info.value.code is ErrorCode.UNAUTHENTICATED


def test_scope_sets_and_resets_principal() -> None:
    alice = Principal("alice", frozenset(), AuthMethod.TOKEN)
    bob = Principal("bob", frozenset(), AuthMethod.TOKEN)
    with principal_scope(alice):
        with principal_scope(bob):
            assert current_principal() is bob
        assert current_principal() is alice
    with pytest.raises(UnauthenticatedError):
        current_principal()


def test_principal_reset_even_when_block_raises() -> None:
    with pytest.raises(RuntimeError), principal_scope(local_principal()):
        raise RuntimeError("boom")
    with pytest.raises(UnauthenticatedError):
        current_principal()


def test_principal_does_not_leak_between_concurrent_requests() -> None:
    async def request(user: str) -> str:
        with principal_scope(Principal(user, frozenset(), AuthMethod.TOKEN)):
            await asyncio.sleep(0)
            return current_principal().user_id

    async def run() -> list[str]:
        return list(await asyncio.gather(request("u1"), request("u2")))

    async def anonymous() -> str:
        await asyncio.sleep(0)
        try:
            current_principal()
        except UnauthenticatedError:
            return "anonymous"
        return "leaked"

    async def mixed() -> list[str]:
        return list(await asyncio.gather(request("u1"), anonymous()))

    assert asyncio.run(run()) == ["u1", "u2"]
    assert asyncio.run(mixed()) == ["u1", "anonymous"]
    with pytest.raises(UnauthenticatedError):
        current_principal()


def test_unsafe_user_id_rejected() -> None:
    with pytest.raises(ValidationFailedError):
        Principal("../etc", frozenset(), AuthMethod.TOKEN)


def test_scopes_are_immutable_and_checked() -> None:
    principal = Principal("alice", frozenset({"goals:read"}), AuthMethod.TOKEN)
    assert isinstance(principal.scopes, frozenset)
    assert principal.has_scope("goals:read")
    principal.require_scope("goals:read")
    with pytest.raises(ForbiddenError):
        principal.require_scope("goals:write")


def test_string_scopes_rejected() -> None:
    with pytest.raises(ValidationFailedError):
        Principal("alice", "goals:read", AuthMethod.TOKEN)  # type: ignore[arg-type]


def test_local_principal_defaults() -> None:
    principal = local_principal()
    assert (principal.user_id, principal.auth_method) == ("local", AuthMethod.LOCAL)
    assert local_principal("me", ["a"]).scopes == frozenset({"a"})


def test_repository_comes_only_from_the_current_principal(tmp_path: Path) -> None:
    registry = StoreRegistry.for_local(tmp_path)
    with pytest.raises(UnauthenticatedError):
        repository_for_principal(registry, StoreKind.LOCAL)
    with principal_scope(local_principal("alice")):
        repo = repository_for_principal(registry, StoreKind.LOCAL)
        assert isinstance(repo, JsonFileRepository)
        with pytest.raises(StoreNotConfiguredError):
            repository_for_principal(registry, StoreKind.CLOUD)


def test_no_service_or_tool_accepts_a_user_id() -> None:
    for name, member in inspect.getmembers(CoachService, inspect.isfunction):
        assert "user_id" not in inspect.signature(member).parameters, name
    tools = asyncio.run(build_server().list_tools())
    for tool in tools:
        assert "user_id" not in json.dumps(tool.inputSchema), tool.name
