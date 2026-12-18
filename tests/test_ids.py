import re

import pytest

from lifecoach.ids import is_ulid, new_ulid

ZERO = bytes(10)


def test_known_vectors():
    assert new_ulid(0, ZERO) == "0" * 26
    assert new_ulid(1, ZERO) == "0000000001" + "0" * 16
    assert new_ulid((1 << 48) - 1, b"\xff" * 10) == "7" + "Z" * 25


def test_shape_and_uniqueness():
    ids = {new_ulid() for _ in range(500)}
    assert len(ids) == 500
    assert all(re.fullmatch(r"[0-9A-HJKMNP-TV-Z]{26}", i) for i in ids)
    assert all(is_ulid(i) for i in ids)


def test_sortable_by_timestamp():
    earlier, later = new_ulid(1_000, b"\xff" * 10), new_ulid(1_001, ZERO)
    assert earlier < later


@pytest.mark.parametrize("millis", [-1, 1 << 48])
def test_timestamp_out_of_range(millis):
    with pytest.raises(ValueError, match="48 bits"):
        new_ulid(millis, ZERO)


def test_randomness_length_checked():
    with pytest.raises(ValueError, match="10 bytes"):
        new_ulid(0, b"short")


@pytest.mark.parametrize(
    "candidate",
    ["", "a1b2c3d4", "0" * 25, "0" * 27, "8" + "0" * 25, "I" + "0" * 25, "0" * 25 + "u"],
)
def test_is_ulid_rejects_legacy_and_malformed(candidate):
    assert not is_ulid(candidate)
