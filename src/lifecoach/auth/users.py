"""Port for turning a verified identity-provider subject into a Life Coach user."""

from __future__ import annotations

from typing import Protocol


class UserDirectory(Protocol):
    """Finds or creates the user row of an identity-provider subject."""

    def ensure_user(self, subject: str) -> str:
        """The user id (UUID string) for ``subject``; the first call creates the user.

        Idempotent and safe under concurrent first logins: every caller gets the same id.
        """
        ...
