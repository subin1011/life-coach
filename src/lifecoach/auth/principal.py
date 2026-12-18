"""The authenticated caller, carried in a context variable for the duration of a request.

Transports establish the principal (stdio from config, HTTP from a validated token, T10) and
tools read it with :func:`current_principal`. Nothing a client sends is ever used as a user id, so
reaching another user's data is structurally impossible: repositories are obtained only through
:func:`repository_for_principal`.
"""

from __future__ import annotations

from collections.abc import Iterable, Iterator
from contextlib import contextmanager
from contextvars import ContextVar
from dataclasses import dataclass
from enum import Enum

from lifecoach.errors import ForbiddenError, UnauthenticatedError, ValidationFailedError
from lifecoach.storage.base import Repository, validate_user_id
from lifecoach.storage.json_files import LOCAL_USER_ID
from lifecoach.storage.registry import StoreKind, StoreRegistry


class AuthMethod(str, Enum):
    """How the principal was established."""

    LOCAL = "local"
    TOKEN = "token"


@dataclass(frozen=True)
class Principal:
    """An authenticated caller: a safe user id, granted scopes and how they authenticated.

    Satisfies :class:`~lifecoach.storage.registry.StoreOwner`.
    """

    user_id: str
    scopes: frozenset[str]
    auth_method: AuthMethod

    def __post_init__(self) -> None:
        """Reject unsafe user ids and normalise scopes to an immutable set."""
        validate_user_id(self.user_id)
        if isinstance(self.scopes, str | bytes):
            raise ValidationFailedError(
                ["scopes must be a collection of scope names, not a string."]
            )
        object.__setattr__(self, "scopes", frozenset(self.scopes))

    def has_scope(self, scope: str) -> bool:
        """Whether ``scope`` was granted."""
        return scope in self.scopes

    def require_scope(self, scope: str) -> None:
        """Raise :class:`ForbiddenError` unless ``scope`` was granted."""
        if not self.has_scope(scope):
            raise ForbiddenError(f"Missing required scope: {scope}.")


_current: ContextVar[Principal | None] = ContextVar("lifecoach_principal", default=None)


def current_principal() -> Principal:
    """The principal of the current request; raises :class:`UnauthenticatedError` if none."""
    principal = _current.get()
    if principal is None:
        raise UnauthenticatedError("Authentication is required.")
    return principal


@contextmanager
def principal_scope(principal: Principal) -> Iterator[Principal]:
    """Make ``principal`` current for the block, restoring the previous state on exit."""
    token = _current.set(principal)
    try:
        yield principal
    finally:
        _current.reset(token)


def local_principal(user_id: str = LOCAL_USER_ID, scopes: Iterable[str] = ()) -> Principal:
    """The fixed principal of a single-user local process (stdio server, CLI)."""
    return Principal(user_id, frozenset(scopes), AuthMethod.LOCAL)


def repository_for_principal(registry: StoreRegistry, kind: StoreKind) -> Repository:
    """The repository of ``kind`` scoped to the current principal (the only way tools get one)."""
    return registry.get(kind, current_principal())
