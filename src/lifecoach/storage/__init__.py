"""Persistence. Business logic depends only on :class:`Repository`."""

from lifecoach.storage.base import Repository
from lifecoach.storage.isolation import RlsNotEnforcedError, cloud_factory, verify_rls_enforced
from lifecoach.storage.json_files import JsonFileRepository
from lifecoach.storage.local_store import LocalGoalStore
from lifecoach.storage.postgres import PostgresRepository, postgres_factory
from lifecoach.storage.registry import (
    LocalOwner,
    RepositoryFactory,
    StoreKind,
    StoreOwner,
    StoreRegistry,
    local_factory,
    verified_once,
)

__all__ = [
    "JsonFileRepository",
    "LocalGoalStore",
    "LocalOwner",
    "PostgresRepository",
    "Repository",
    "RepositoryFactory",
    "RlsNotEnforcedError",
    "StoreKind",
    "StoreOwner",
    "StoreRegistry",
    "cloud_factory",
    "local_factory",
    "postgres_factory",
    "verified_once",
    "verify_rls_enforced",
]
