"""OAuth 2.1 resource server: validate bearer JWTs from an external identity provider.

Life Coach never issues tokens. A token is accepted only if it is signed by a key in the
configured provider's JWKS with an allow-listed asymmetric algorithm (so ``alg=none`` and
HMAC-with-a-public-key confusion are impossible), and its issuer, audience, expiry and subject
check out. A token minted for another service (wrong audience) is rejected. Any failure yields no
access token, which the MCP SDK turns into ``401`` with a ``WWW-Authenticate`` header that points
at the protected-resource metadata. The reason is logged by type, never the token.
"""

from __future__ import annotations

import asyncio
import logging
from collections.abc import Collection
from dataclasses import dataclass
from typing import Any

import jwt
from mcp.server.auth.middleware.auth_context import get_access_token
from mcp.server.auth.provider import AccessToken, TokenVerifier

from lifecoach.auth.jwks import JwksCache, JwksFetcher, SigningKeyError, SigningKeys, http_fetcher
from lifecoach.auth.principal import AuthMethod, Principal
from lifecoach.auth.users import UserDirectory
from lifecoach.errors import UnauthenticatedError
from lifecoach.settings import Settings

logger = logging.getLogger(__name__)

MAX_TOKEN_LENGTH = 8192
REQUIRED_CLAIMS = ("exp", "iss", "aud", "sub")


class InvalidTokenError(Exception):
    """The bearer token is not acceptable (the reason is for logs, never for the client)."""


@dataclass(frozen=True)
class VerifiedClaims:
    """The facts a valid token established about the caller."""

    subject: str
    client_id: str
    scopes: tuple[str, ...]
    expires_at: int


class PrincipalAccessToken(AccessToken):
    """An access token that also carries the Life Coach user it resolved to."""

    user_id: str


class JwtValidator:
    """Cryptographic and claim validation of one bearer token."""

    def __init__(
        self,
        keys: SigningKeys,
        *,
        issuer: str,
        audience: str,
        algorithms: Collection[str],
        leeway_seconds: int = 60,
    ) -> None:
        """Accept tokens from ``issuer`` for ``audience`` signed with one of ``algorithms``."""
        self._keys = keys
        self._issuer = issuer
        self._audience = audience
        self._algorithms = list(algorithms)
        self._leeway = leeway_seconds

    def validate(self, token: str) -> VerifiedClaims:
        """Verify ``token`` and return its claims, or raise :class:`InvalidTokenError`."""
        if not token or len(token) > MAX_TOKEN_LENGTH:
            raise InvalidTokenError("malformed token")
        try:
            claims = self._decode(token)
        except (jwt.PyJWTError, SigningKeyError, TypeError, ValueError) as error:
            raise InvalidTokenError(type(error).__name__) from error
        subject = claims["sub"]
        if not isinstance(subject, str) or not subject.strip():
            raise InvalidTokenError("invalid subject")
        client = claims.get("azp") or claims.get("client_id") or subject
        return VerifiedClaims(
            subject=subject,
            client_id=str(client),
            scopes=_scopes(claims),
            expires_at=int(claims["exp"]),
        )

    def _decode(self, token: str) -> dict[str, Any]:
        # InvalidTokenError raised below is already the public type and passes through validate().
        header = jwt.get_unverified_header(token)
        kid = header.get("kid")
        if header.get("alg") not in self._algorithms or not isinstance(kid, str) or not kid:
            raise InvalidTokenError("unacceptable header")
        return jwt.decode(
            token,
            self._keys.key_for(kid),
            algorithms=self._algorithms,
            audience=self._audience,
            issuer=self._issuer,
            leeway=self._leeway,
            options={"require": list(REQUIRED_CLAIMS)},
        )


def _scopes(claims: dict[str, Any]) -> tuple[str, ...]:
    """Scopes from ``scope`` (space separated, RFC 9068) or ``scp`` (string or list)."""
    raw = claims.get("scope", claims.get("scp", ()))
    if isinstance(raw, str):
        raw = raw.split()
    if not isinstance(raw, list | tuple):
        return ()
    return tuple(dict.fromkeys(item for item in raw if isinstance(item, str) and item))


class OAuthTokenVerifier(TokenVerifier):
    """MCP SDK token verifier: validate the JWT, then find or create the user."""

    def __init__(self, validator: JwtValidator, users: UserDirectory, *, audience: str) -> None:
        """``audience`` is reported as the token's resource (it was already checked)."""
        self._validator = validator
        self._users = users
        self._audience = audience

    async def verify_token(self, token: str) -> AccessToken | None:
        """The access token for a valid bearer ``token``; ``None`` (HTTP 401) otherwise."""
        try:
            claims = await asyncio.to_thread(self._validator.validate, token)
        except InvalidTokenError as error:
            logger.info("Rejected bearer token: %s", error)
            return None
        try:
            user_id = await asyncio.to_thread(self._users.ensure_user, claims.subject)
        except Exception as error:
            # Deliberately not a 401: the token is fine and the client must keep it. The error
            # propagates (HTTP 500) so the outage is visible; only its type is logged.
            logger.error("User provisioning failed: %s", type(error).__name__)
            raise
        return PrincipalAccessToken(
            token=token,
            client_id=claims.client_id,
            scopes=list(claims.scopes),
            expires_at=claims.expires_at,
            resource=self._audience,
            subject=claims.subject,
            user_id=user_id,
        )


def principal_from_access_token(access_token: AccessToken | None) -> Principal:
    """The :class:`Principal` of a verified token; raises ``UnauthenticatedError`` without one."""
    if not isinstance(access_token, PrincipalAccessToken):
        raise UnauthenticatedError("Authentication is required.")
    return Principal(access_token.user_id, frozenset(access_token.scopes), AuthMethod.TOKEN)


def request_principal() -> Principal:
    """The principal of the HTTP request being served, taken from its verified bearer token."""
    return principal_from_access_token(get_access_token())


def verifier_from_settings(
    settings: Settings, users: UserDirectory, fetch: JwksFetcher | None = None
) -> OAuthTokenVerifier:
    """Build the production verifier from validated OAuth settings (``fetch`` is for tests)."""
    if not (settings.oauth_issuer and settings.oauth_jwks_url and settings.oauth_audience):
        raise ValueError("OAuth settings are not configured.")
    keys = JwksCache(
        fetch or http_fetcher(settings.oauth_jwks_url),
        ttl_seconds=settings.oauth_jwks_ttl_seconds,
        refetch_cooldown_seconds=settings.oauth_jwks_refetch_cooldown_seconds,
    )
    validator = JwtValidator(
        keys,
        issuer=settings.oauth_issuer,
        audience=settings.oauth_audience,
        algorithms=settings.oauth_algorithms,
        leeway_seconds=settings.oauth_clock_skew_seconds,
    )
    return OAuthTokenVerifier(validator, users, audience=settings.oauth_audience)
