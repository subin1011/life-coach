"""Store registry: the one place that turns (store kind, caller) into a user-scoped repository.

The service layer receives a :class:`~lifecoach.storage.base.Repository` and never a path or
DSN. A store with no registered factory (the cloud store until a database is configured) raises
:class:`~lifecoach.errors.StoreNotConfiguredError` instead of crashing. Enable the cloud store with
``registry.register(StoreKind.CLOUD, postgres_factory(sessions))``.
"""

from __future__ import annotations

from collections.abc import Callable, Mapping
from dataclasses import dataclass
from enum import Enum
from pathlib import Path
from threading import Lock
from typing import Protocol, TypeVar

from lifecoach.errors import StoreNotConfiguredError
from lifecoach.storage.base import Repository, validate_user_id
from lifecoach.storage.local_store import LOCAL_USER_ID, LocalGoalStore


class StoreKind(str, Enum):
    """Which store a repository belongs to (docs/adr/0004-multi-store-model.md)."""

    CLOUD = "cloud"
    LOCAL = "local"


class StoreOwner(Protocol):
    """Anything that identifies whose data a repository may touch.

    The authenticated ``Principal`` (T09) satisfies this; callers never pass a raw user id taken
    from client input.
    """

    @property
    def user_id(self) -> str:
        """Stable identifier of the user the repository is scoped to."""
        ...


@dataclass(frozen=True)
class LocalOwner:
    """The fixed owner of a single-user local store (CLI, stdio server)."""

    user_id: str = LOCAL_USER_ID


RepositoryFactory = Callable[[StoreOwner], Repository]
_R = TypeVar("_R")


def local_factory(root: Path) -> RepositoryFactory:
    """Factory for the file-backed store rooted at ``root``."""

    def build(owner: StoreOwner) -> Repository:
        return LocalGoalStore(root, owner.user_id)

    return build


def verified_once(
    factory: Callable[[StoreOwner], _R], verify: Callable[[], None]
) -> Callable[[StoreOwner], _R]:
    """Wrap ``factory`` so ``verify`` must pass before the first repository is handed out.

    Fails closed and lazily: nothing is checked at construction (no connection at import or
    startup), a failing ``verify`` raises on every call until it passes, and a pass is remembered so
    the check runs once per process. Thread safe: concurrent first calls run ``verify`` once.
    """
    lock = Lock()
    verified = False

    def build(owner: StoreOwner) -> _R:
        nonlocal verified
        with lock:
            if not verified:
                verify()
                verified = True
        return factory(owner)

    return build


class StoreRegistry:
    """Maps each :class:`StoreKind` to a factory that builds a user-scoped repository."""

    def __init__(self, factories: Mapping[StoreKind, RepositoryFactory] | None = None) -> None:
        """Start with the given factories (a copy is kept)."""
        self._factories: dict[StoreKind, RepositoryFactory] = dict(factories or {})

    @classmethod
    def for_local(cls, root: Path) -> StoreRegistry:
        """Registry with only the local file store configured."""
        return cls({StoreKind.LOCAL: local_factory(root)})

    def register(self, kind: StoreKind, factory: RepositoryFactory) -> None:
        """Configure (or replace) the factory for ``kind``."""
        self._factories[kind] = factory

    def configured(self) -> frozenset[StoreKind]:
        """The store kinds that have a factory."""
        return frozenset(self._factories)

    def get(self, kind: StoreKind, owner: StoreOwner) -> Repository:
        """Repository for ``kind`` scoped to ``owner``.

        The owner's id is validated here once, for every backend. Raises
        :class:`StoreNotConfiguredError` when ``kind`` has no factory and
        :class:`ValidationFailedError` when the id is unsafe.
        """
        validate_user_id(owner.user_id)
        factory = self._factories.get(kind)
        if factory is None:
            raise StoreNotConfiguredError(f"The {kind.value} store is not configured.")
        return factory(owner)
