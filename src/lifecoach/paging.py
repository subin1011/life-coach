"""Opaque list cursors and page-size validation.

A cursor is a plain bookmark: ``v1.`` plus the url-safe base64 of the last returned goal id. It
carries no user data and is not a security token; the store scopes every query by principal
regardless of what a client sends. The id is not required to be a ULID (legacy ids exist).
"""

from __future__ import annotations

import base64
import binascii

from lifecoach.errors import ValidationFailedError

DEFAULT_PAGE_SIZE = 50
MAX_PAGE_SIZE = 100
_PREFIX = "v1."
_MAX_ID_LENGTH = 128


def encode_cursor(last_id: str) -> str:
    """The cursor that resumes listing after ``last_id``."""
    token = base64.urlsafe_b64encode(last_id.encode("utf-8")).decode("ascii").rstrip("=")
    return _PREFIX + token


def decode_cursor(cursor: str) -> str:
    """The id a cursor points after. Raises :class:`ValidationFailedError` if it is malformed."""
    problem = ValidationFailedError(["cursor is not valid; use next_cursor from a previous page."])
    if not cursor.startswith(_PREFIX):
        raise problem
    token = cursor[len(_PREFIX) :]
    try:
        last_id = base64.b64decode(
            token + "=" * (-len(token) % 4), altchars=b"-_", validate=True
        ).decode("utf-8")
    except (binascii.Error, UnicodeDecodeError):
        raise problem from None
    if not 0 < len(last_id) <= _MAX_ID_LENGTH or not last_id.isprintable():
        raise problem
    if encode_cursor(last_id) != cursor:  # reject non-canonical encodings of the same id
        raise problem
    return last_id


def check_limit(limit: int) -> int:
    """``limit`` if it is a valid page size, else :class:`ValidationFailedError`."""
    if not 1 <= limit <= MAX_PAGE_SIZE:
        raise ValidationFailedError([f"limit must be between 1 and {MAX_PAGE_SIZE}."])
    return limit
