"""Authentication context: who is making the current request."""

from lifecoach.auth.principal import (
    AuthMethod,
    Principal,
    current_principal,
    local_principal,
    principal_scope,
    repository_for_principal,
)
from lifecoach.auth.scopes import ALL_SCOPES, authorize, public_tool, requires_scope

__all__ = [
    "ALL_SCOPES",
    "authorize",
    "public_tool",
    "requires_scope",
    "AuthMethod",
    "Principal",
    "current_principal",
    "local_principal",
    "principal_scope",
    "repository_for_principal",
]
