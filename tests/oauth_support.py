"""Helpers for OAuth tests: a throwaway signing key, its JWKS and signed tokens."""

from __future__ import annotations

import json
import time
from typing import Any

import jwt
from cryptography.hazmat.primitives.asymmetric import rsa

ISSUER = "https://idp.example.test/"
AUDIENCE = "https://coach.example.test/mcp"
KID = "key-1"
USER_ID = "11111111-1111-1111-1111-111111111111"


def new_key() -> rsa.RSAPrivateKey:
    return rsa.generate_private_key(public_exponent=65537, key_size=2048)


KEY = new_key()


def jwks(*keys: tuple[str, rsa.RSAPrivateKey], use: str | None = "sig") -> dict[str, Any]:
    entries = []
    for kid, key in keys:
        jwk = json.loads(jwt.algorithms.RSAAlgorithm.to_jwk(key.public_key()))
        entries.append({**jwk, "kid": kid, **({"use": use} if use else {})})
    return {"keys": entries}


def claims(**overrides: Any) -> dict[str, Any]:
    base: dict[str, Any] = {
        "iss": ISSUER,
        "aud": AUDIENCE,
        "sub": "idp|alice",
        "exp": int(time.time()) + 300,
        "scope": "goals:read goals:write",
    }
    base.update(overrides)
    return {k: v for k, v in base.items() if v is not None}


def token(
    payload: dict[str, Any] | None = None,
    *,
    key: Any = KEY,
    kid: str | None = KID,
    alg: str = "RS256",
) -> str:
    headers = {"kid": kid} if kid else {}
    return jwt.encode(payload if payload is not None else claims(), key, alg, headers=headers)


class FakeUsers:
    """In-memory UserDirectory: one stable id per subject."""

    def __init__(self) -> None:
        self.calls: list[str] = []

    def ensure_user(self, subject: str) -> str:
        self.calls.append(subject)
        return USER_ID
