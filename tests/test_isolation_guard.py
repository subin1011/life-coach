"""The RLS guard's decisions, without a database (the matrix in test_isolation.py uses a real one).

A scripted fake stands in for the session: it answers the guard's catalog queries in the order it
asks them, so every branch of the verdict logic is checked on every ``make test``.
"""

from __future__ import annotations

from collections.abc import Iterator
from contextlib import contextmanager
from types import SimpleNamespace
from typing import Any

import pytest

from lifecoach.storage import RlsNotEnforcedError, StoreKind, StoreRegistry, cloud_factory
from lifecoach.storage.isolation import verify_rls_enforced

ROLE = SimpleNamespace(role_oid=7, privileged=False, inherits_privileged=False)
GOOD_TABLE = SimpleNamespace(
    relname="goals", relrowsecurity=True, relforcerowsecurity=True, controls=False, has_policy=True
)


class Result:
    def __init__(self, rows: list[Any]) -> None:
        self._rows = rows

    def first(self) -> Any:
        return self._rows[0] if self._rows else None

    def all(self) -> list[Any]:
        return self._rows

    def scalar_one(self) -> Any:
        return self._rows[0]


class FakeSessions:
    """Answers: role row, table rows, then (if reached) the role switch and ``current_user``."""

    def __init__(
        self, role: Any, tables: list[Any], *, current_user: str = "lifecoach_app"
    ) -> None:
        self._answers: list[Any] = [
            Result([role] if role else []),
            Result(tables),
            Result([]),  # set_config
            Result([current_user]),
        ]
        self.calls = 0

    @contextmanager
    def begin(self) -> Iterator[FakeSessions]:
        yield self

    def execute(self, *_: Any, **__: Any) -> Result:
        self.calls += 1
        return self._answers.pop(0)


def problems(role: Any, tables: list[Any], **kwargs: Any) -> str:
    with pytest.raises(RlsNotEnforcedError) as raised:
        verify_rls_enforced(FakeSessions(role, tables, **kwargs))  # type: ignore[arg-type]
    return str(raised.value)


def test_a_correctly_configured_database_passes() -> None:
    verify_rls_enforced(FakeSessions(ROLE, [GOOD_TABLE]))  # type: ignore[arg-type]


def test_every_problem_is_reported_at_once() -> None:
    weak = SimpleNamespace(
        **{**vars(GOOD_TABLE), "relforcerowsecurity": False, "has_policy": False}
    )
    owned = SimpleNamespace(**{**vars(GOOD_TABLE), "relname": "notes", "controls": True})
    message = problems(
        SimpleNamespace(role_oid=7, privileged=True, inherits_privileged=False), [weak, owned]
    )
    assert "SUPERUSER or BYPASSRLS" in message
    assert "table goals does not have RLS enabled and forced" in message
    assert "table goals has no RLS policy" in message
    assert "role lifecoach_app owns table notes or is a member of its owner" in message


def test_membership_of_a_privileged_role_is_refused() -> None:
    role = SimpleNamespace(role_oid=7, privileged=False, inherits_privileged=True)
    assert "member of a SUPERUSER or BYPASSRLS role" in problems(role, [GOOD_TABLE])


def test_a_missing_role_and_no_tables_are_reported_and_the_switch_is_not_attempted() -> None:
    sessions = FakeSessions(None, [])
    with pytest.raises(RlsNotEnforcedError) as raised:
        verify_rls_enforced(sessions)  # type: ignore[arg-type]
    assert "role lifecoach_app does not exist" in str(raised.value)
    assert "no user-scoped tables found" in str(raised.value)
    assert sessions.calls == 2


def test_a_role_switch_that_has_no_effect_is_refused() -> None:
    message = problems(ROLE, [GOOD_TABLE], current_user="someone_else")
    assert "switching to role lifecoach_app had no effect" in message


def test_a_role_switch_that_errors_is_refused_without_leaking_the_driver_message() -> None:
    class Failing(FakeSessions):
        def execute(self, *args: Any, **kwargs: Any) -> Result:
            if self.calls >= 2:
                raise RuntimeError("password=hunter2")
            return super().execute(*args, **kwargs)

    with pytest.raises(RlsNotEnforcedError) as raised:
        verify_rls_enforced(Failing(ROLE, [GOOD_TABLE]))  # type: ignore[arg-type]
    assert "cannot switch to role lifecoach_app: RuntimeError" in str(raised.value)
    assert "hunter2" not in str(raised.value)


def test_the_cloud_factory_verifies_before_it_builds_anything() -> None:
    registry = StoreRegistry(
        {StoreKind.CLOUD: cloud_factory(FakeSessions(None, []))}  # type: ignore[arg-type]
    )
    with pytest.raises(RlsNotEnforcedError):
        registry.get(
            StoreKind.CLOUD, SimpleNamespace(user_id="3f2b9a52-6d7e-4c5e-9d6e-2f5d0c0f7a11")
        )
