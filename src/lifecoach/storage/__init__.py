"""Persistence. Business logic depends only on :class:`Repository`."""

from lifecoach.storage.base import Repository
from lifecoach.storage.isolation import (
    RlsNotEnforcedError,
    cloud_factory,
    cloud_reminder_factory,
    verify_rls_enforced,
)
from lifecoach.storage.json_files import JsonFileRepository
from lifecoach.storage.local_reminders import LocalReminderStore, local_reminder_factory
from lifecoach.storage.local_store import LocalGoalStore
from lifecoach.storage.postgres import PostgresRepository, postgres_factory
from lifecoach.storage.postgres_reminders import PostgresReminderRepository, reminder_factory
from lifecoach.storage.registry import (
    LocalOwner,
    RepositoryFactory,
    StoreKind,
    StoreOwner,
    StoreRegistry,
    local_factory,
    verified_once,
)
from lifecoach.storage.reminders import ReminderRepository

__all__ = [
    "JsonFileRepository",
    "LocalGoalStore",
    "LocalOwner",
    "LocalReminderStore",
    "PostgresReminderRepository",
    "PostgresRepository",
    "ReminderRepository",
    "Repository",
    "RepositoryFactory",
    "RlsNotEnforcedError",
    "StoreKind",
    "StoreOwner",
    "StoreRegistry",
    "cloud_factory",
    "cloud_reminder_factory",
    "local_factory",
    "local_reminder_factory",
    "postgres_factory",
    "reminder_factory",
    "verified_once",
    "verify_rls_enforced",
]
