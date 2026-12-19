"""Compatibility alias: old name of LocalGoalStore."""

from lifecoach.storage.local_store import LOCAL_USER_ID, LocalGoalStore

JsonFileRepository = LocalGoalStore

__all__ = ["LOCAL_USER_ID", "JsonFileRepository"]
