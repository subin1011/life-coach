"""Persistence. Business logic depends only on :class:`Repository`."""

from lifecoach.storage.base import Repository
from lifecoach.storage.json_files import JsonFileRepository
from lifecoach.storage.postgres import PostgresRepository, postgres_factory
from lifecoach.storage.registry import (
    LocalOwner,
    RepositoryFactory,
    StoreKind,
    StoreOwner,
    StoreRegistry,
    local_factory,
)

__all__ = [
    "JsonFileRepository",
    "LocalOwner",
    "PostgresRepository",
    "Repository",
    "RepositoryFactory",
    "StoreKind",
    "StoreOwner",
    "StoreRegistry",
    "local_factory",
    "postgres_factory",
]
