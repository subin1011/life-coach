"""Opaque cursors and page-size validation."""

import base64

import pytest

from lifecoach.errors import ErrorCode, ValidationFailedError
from lifecoach.paging import MAX_PAGE_SIZE, check_limit, decode_cursor, encode_cursor


@pytest.mark.parametrize(
    "goal_id", ["01HZX0000000000000000000AB", "a1b2c3d4", "g1", "ünï", "x" * 128]
)
def test_a_cursor_round_trips_any_id_without_requiring_a_ulid(goal_id):
    cursor = encode_cursor(goal_id)
    assert cursor.startswith("v1.")
    assert "=" not in cursor
    assert decode_cursor(cursor) == goal_id


def _raw(text: bytes) -> str:
    return "v1." + base64.urlsafe_b64encode(text).decode().rstrip("=")


@pytest.mark.parametrize(
    "cursor",
    [
        "",
        "garbage",
        "v2." + "Zw",  # unknown version
        "v1.",  # empty id
        "v1.!!!",  # not base64
        "v1.Z",  # impossible length
        _raw(b"\xff\xfe"),  # not UTF-8
        _raw(b"x" * 129),  # too long to be an id
        "v1.Zw==Zw",  # padding in the middle
        "v1.Zh",  # non-canonical: trailing bits set, decodes to the same id as "v1.Zg"
        _raw(b"ab\x00cd"),  # NUL byte: not a printable id
        _raw(b"ab\ncd"),  # control character
    ],
)
def test_a_malformed_cursor_is_a_validation_failure(cursor):
    with pytest.raises(ValidationFailedError, match="cursor") as caught:
        decode_cursor(cursor)
    assert caught.value.code is ErrorCode.VALIDATION_FAILED


@pytest.mark.parametrize("limit", [1, 50, MAX_PAGE_SIZE])
def test_limits_inside_the_range_pass(limit):
    assert check_limit(limit) == limit


@pytest.mark.parametrize("limit", [0, -1, MAX_PAGE_SIZE + 1])
def test_limits_outside_the_range_are_validation_failures(limit):
    with pytest.raises(ValidationFailedError, match="between 1 and 100"):
        check_limit(limit)
