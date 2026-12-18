"""Persistence. Business logic depends only on :class:`Repository`."""

from lifecoach.storage.base import Repository
from lifecoach.storage.json_files import JsonFileRepository

__all__ = ["JsonFileRepository", "Repository"]
