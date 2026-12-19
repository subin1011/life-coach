"""Idempotency-key validation and request fingerprints.

A key is chosen by the client (for example a UUID) and scoped per user, per store and per tool.
The fingerprint is a SHA-256 of the tool's validated arguments in canonical JSON (sorted keys, ISO
dates, shortest-round-trip floats), so the same call hashes the same everywhere. It never includes
the key itself.
"""

from __future__ import annotations

import hashlib
import json
import re
from datetime import date, datetime
from typing import Any

from lifecoach.errors import ValidationFailedError

MAX_KEY_LENGTH = 128
_KEY = re.compile(r"[A-Za-z0-9_.:-]{1,128}")


def checked_key(key: str | None) -> str | None:
    """``key`` unchanged when it is ``None`` or well formed, else :class:`ValidationFailedError`."""
    if key is not None and not _KEY.fullmatch(key):
        raise ValidationFailedError(
            [f"idempotency_key must be 1-{MAX_KEY_LENGTH} characters of A-Z a-z 0-9 _ . : -."]
        )
    return key


def fingerprint(args: dict[str, Any]) -> str:
    """Hash of the canonical JSON of ``args`` (dates must be ``date`` or JSON primitives).

    Raises :class:`TypeError` naming the type for any other value.
    """
    canonical = json.dumps(args, sort_keys=True, separators=(",", ":"), default=_json_default)
    return hashlib.sha256(canonical.encode("utf-8")).hexdigest()


def _json_default(value: object) -> str:
    if isinstance(value, date | datetime):
        return value.isoformat()
    raise TypeError(f"cannot fingerprint a value of type {type(value).__name__}")
