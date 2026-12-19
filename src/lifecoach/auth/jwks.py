"""Signing-key lookup for bearer-token validation: a JWKS cache with bounded refetching.

The identity provider's key set is fetched lazily, reused for ``ttl_seconds`` and refetched early
for an unknown ``kid`` at most once per ``refetch_cooldown_seconds``. That cooldown stops a client
that sends random key ids from turning every request into a request to the identity provider. If a
refresh fails, the keys already held keep working until the next attempt.
"""

from __future__ import annotations

import logging
import threading
import time
from collections.abc import Callable, Mapping
from typing import Any, Protocol

import httpx
import jwt

logger = logging.getLogger(__name__)

JwksFetcher = Callable[[], Mapping[str, Any]]
FETCH_TIMEOUT_SECONDS = 5.0


class SigningKeyError(Exception):
    """No usable signing key could be found for a token."""


class SigningKeys(Protocol):
    """Resolves the public key that should have signed a token."""

    def key_for(self, kid: str) -> Any:
        """The verification key for ``kid``; raises :class:`SigningKeyError` if there is none."""
        ...


def http_fetcher(url: str, timeout: float = FETCH_TIMEOUT_SECONDS) -> JwksFetcher:
    """Fetch the JWKS document at ``url`` (redirects are not followed)."""

    def fetch() -> Mapping[str, Any]:
        response = httpx.get(url, timeout=timeout, follow_redirects=False)
        response.raise_for_status()
        document = response.json()
        if not isinstance(document, dict):
            raise ValueError("The JWKS document is not a JSON object.")
        return document

    return fetch


class JwksCache:
    """Thread-safe cache of verification keys by ``kid``."""

    def __init__(
        self,
        fetch: JwksFetcher,
        *,
        ttl_seconds: float = 300.0,
        refetch_cooldown_seconds: float = 30.0,
        clock: Callable[[], float] = time.monotonic,
    ) -> None:
        """Use ``fetch`` to load the key set; ``clock`` is injectable for tests."""
        self._fetch = fetch
        self._ttl = ttl_seconds
        self._cooldown = refetch_cooldown_seconds
        self._clock = clock
        self._lock = threading.Lock()
        self._keys: dict[str, Any] | None = None
        self._last_attempt: float | None = None
        self._loaded_at = 0.0

    def key_for(self, kid: str) -> Any:
        """The key for ``kid``; reloads an expired set or one missing ``kid``, rate limited.

        Every network attempt, successful or not, starts the cooldown, so an identity-provider
        outage or a client sending random key ids cannot cause a fetch per request.
        """
        with self._lock:
            now = self._clock()
            expired = self._keys is None or now - self._loaded_at >= self._ttl
            if expired and self._cooldown_elapsed(now):
                self._refresh(now)
            key = self._lookup(kid)
            if key is None and self._cooldown_elapsed(now):
                self._refresh(now)
                key = self._lookup(kid)
        if key is None:
            raise SigningKeyError("No signing key matches the token's key id.")
        return key

    def _lookup(self, kid: str) -> Any:
        return None if self._keys is None else self._keys.get(kid)

    def _cooldown_elapsed(self, now: float) -> bool:
        return self._last_attempt is None or now - self._last_attempt >= self._cooldown

    def _refresh(self, now: float) -> None:
        self._last_attempt = now
        try:
            keys = _parse_keys(self._fetch())
        except Exception as error:  # noqa: BLE001 - any fetch/parse failure is handled the same
            logger.warning("JWKS refresh failed (%s)", type(error).__name__)
            if self._keys is None:
                raise SigningKeyError("The signing keys are unavailable.") from error
            return
        self._keys = keys
        self._loaded_at = now


def _parse_keys(document: Mapping[str, Any]) -> dict[str, Any]:
    """Map ``kid`` to key for every usable signing key; one bad entry never poisons the set."""
    entries = document.get("keys")
    if not isinstance(entries, list):
        raise ValueError("The JWKS document has no key list.")
    keys: dict[str, Any] = {}
    for entry in entries:
        try:
            jwk = jwt.PyJWK(entry)
        except (jwt.PyJWTError, TypeError, ValueError):
            continue
        if jwk.key_id and jwk.public_key_use in (None, "sig"):
            keys[jwk.key_id] = jwk.key
    return keys
