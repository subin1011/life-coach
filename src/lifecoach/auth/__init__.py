"""Authentication context: who is making the current request."""

from lifecoach.auth.principal import (
    AuthMethod,
    Principal,
    current_principal,
    local_principal,
    principal_scope,
    repository_for_principal,
)

__all__ = [
    "AuthMethod",
    "Principal",
    "current_principal",
    "local_principal",
    "principal_scope",
    "repository_for_principal",
]
