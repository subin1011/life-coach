"""Globally unique ULID ids, so goals copied between stores cannot collide.

Ids sort by creation time to the millisecond. A ULID is 128 bits: a 48-bit millisecond
timestamp followed by 80 random bits, written as 26 Crockford base32 characters. Legacy
8-hex-character ids stay valid wherever they are stored; only newly created ids use this format.
"""

from __future__ import annotations

import os
import re
import time

_ALPHABET = "0123456789ABCDEFGHJKMNPQRSTVWXYZ"
_LENGTH = 26
_RANDOM_BYTES = 10
_MAX_TIMESTAMP_MS = (1 << 48) - 1
_ULID_PATTERN = re.compile(rf"[0-7][{_ALPHABET}]{{{_LENGTH - 1}}}")


def new_ulid(timestamp_ms: int | None = None, randomness: bytes | None = None) -> str:
    """Return a new ULID. Both parts can be injected for deterministic tests.

    Raises ``ValueError`` when ``timestamp_ms`` does not fit in 48 bits or ``randomness`` is not
    exactly 10 bytes.
    """
    millis = time.time_ns() // 1_000_000 if timestamp_ms is None else timestamp_ms
    entropy = os.urandom(_RANDOM_BYTES) if randomness is None else randomness
    if not 0 <= millis <= _MAX_TIMESTAMP_MS:
        raise ValueError(f"timestamp_ms must fit in 48 bits, got {millis}")
    if len(entropy) != _RANDOM_BYTES:
        raise ValueError(f"randomness must be {_RANDOM_BYTES} bytes, got {len(entropy)}")
    value = (millis << 80) | int.from_bytes(entropy, "big")
    return "".join(_ALPHABET[(value >> shift) & 31] for shift in range(125, -1, -5))


def is_ulid(candidate: str) -> bool:
    """Whether ``candidate`` is a well-formed (uppercase) ULID."""
    return _ULID_PATTERN.fullmatch(candidate) is not None
