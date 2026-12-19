"""Idempotency-key validation and fingerprints."""

from datetime import date, datetime

import pytest

from lifecoach.errors import ValidationFailedError
from lifecoach.idempotency import checked_key, fingerprint


@pytest.mark.parametrize("key", [None, "a", "A-z_0.9:x", "k" * 128])
def test_well_formed_keys_pass_unchanged(key):
    assert checked_key(key) == key


@pytest.mark.parametrize("key", ["", "k" * 129, "has space", "slash/", "naïve", "a\n", "k\x00"])
def test_malformed_keys_are_validation_failures(key):
    with pytest.raises(ValidationFailedError, match="idempotency_key"):
        checked_key(key)


def test_a_fingerprint_ignores_key_order_and_formats_dates_canonically():
    one = fingerprint({"b": 1.5, "a": date(2026, 1, 2), "c": "é"})
    two = fingerprint({"c": "é", "a": date(2026, 1, 2), "b": 1.5})
    assert one == two
    assert len(one) == 64


@pytest.mark.parametrize(
    "other",
    [{"a": 1, "b": 2}, {"a": 1.0}, {"a": 1.0, "b": "2"}, {"a": 1.1, "b": 2}],
)
def test_a_fingerprint_changes_with_the_arguments(other):
    assert fingerprint({"a": 1.0, "b": 2}) != fingerprint(other)


def test_a_fingerprint_rejects_values_it_cannot_canonicalise():
    with pytest.raises(TypeError):
        fingerprint({"a": object()})


def test_a_fingerprint_accepts_dates_and_datetimes():
    assert fingerprint({"a": datetime(2026, 1, 2, 3)}) != fingerprint({"a": date(2026, 1, 2)})


def test_the_fingerprint_error_names_the_offending_type():
    with pytest.raises(TypeError, match="object"):
        fingerprint({"a": object()})
