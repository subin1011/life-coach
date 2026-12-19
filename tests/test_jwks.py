from typing import Any

import httpx
import pytest
from tests.oauth_support import KEY, KID, jwks, new_key

from lifecoach.auth import jwks as jwks_module
from lifecoach.auth.jwks import JwksCache, SigningKeyError, http_fetcher


class Source:
    """A scriptable JWKS endpoint with a call counter and a clock."""

    def __init__(self, *documents: Any) -> None:
        self.documents = list(documents)
        self.calls = 0
        self.now = 0.0

    def fetch(self) -> Any:
        self.calls += 1
        document = self.documents[min(self.calls, len(self.documents)) - 1]
        if isinstance(document, Exception):
            raise document
        return document

    def cache(self) -> JwksCache:
        return JwksCache(
            self.fetch, ttl_seconds=100, refetch_cooldown_seconds=10, clock=lambda: self.now
        )


def test_keys_are_fetched_once_and_reused_within_the_ttl() -> None:
    source = Source(jwks((KID, KEY)))
    cache = source.cache()
    first = cache.key_for(KID)
    source.now = 99
    assert cache.key_for(KID) is first
    assert source.calls == 1


def test_keys_are_refetched_after_the_ttl() -> None:
    source = Source(jwks((KID, KEY)))
    cache = source.cache()
    cache.key_for(KID)
    source.now = 100
    cache.key_for(KID)
    assert source.calls == 2


def test_unknown_kid_refetches_once_then_waits_out_the_cooldown() -> None:
    rotated = new_key()
    source = Source(jwks((KID, KEY)), jwks((KID, KEY), ("key-2", rotated)))
    cache = source.cache()
    cache.key_for(KID)
    source.now = 20
    assert cache.key_for("key-2") is not None
    assert source.calls == 2
    for _ in range(3):
        with pytest.raises(SigningKeyError):
            cache.key_for("random")
    assert source.calls == 2  # the refetch for key-2 started the cooldown
    source.now = 31
    with pytest.raises(SigningKeyError):
        cache.key_for("random")
    assert source.calls == 3


def test_failed_refresh_without_keys_raises() -> None:
    with pytest.raises(SigningKeyError):
        Source(OSError("down")).cache().key_for(KID)


def test_failed_refresh_keeps_serving_the_keys_already_held() -> None:
    source = Source(jwks((KID, KEY)), OSError("down"))
    cache = source.cache()
    cache.key_for(KID)
    source.now = 150
    assert cache.key_for(KID) is not None


def test_a_malformed_document_is_a_failed_refresh() -> None:
    with pytest.raises(SigningKeyError):
        Source({"keys": "nope"}).cache().key_for(KID)


def test_keys_without_kid_or_for_encryption_are_ignored() -> None:
    document = jwks((KID, KEY), use="enc")
    document["keys"].append({**jwks(("x", KEY))["keys"][0], "kid": ""})
    cache = Source(document).cache()
    with pytest.raises(SigningKeyError):
        cache.key_for(KID)


def test_http_fetcher_returns_the_json_object(monkeypatch: pytest.MonkeyPatch) -> None:
    seen: dict[str, Any] = {}

    def fake_get(url: str, **kwargs: Any) -> httpx.Response:
        seen.update(url=url, **kwargs)
        return httpx.Response(200, json={"keys": []}, request=httpx.Request("GET", url))

    monkeypatch.setattr(jwks_module.httpx, "get", fake_get)
    assert http_fetcher("https://idp.example.test/jwks")() == {"keys": []}
    assert seen["follow_redirects"] is False
    assert seen["timeout"] == jwks_module.FETCH_TIMEOUT_SECONDS


@pytest.mark.parametrize(("status", "body"), [(500, {"keys": []}), (200, ["not", "an", "object"])])
def test_http_fetcher_rejects_errors_and_non_objects(
    monkeypatch: pytest.MonkeyPatch, status: int, body: Any
) -> None:
    def fake_get(url: str, **_: Any) -> httpx.Response:
        return httpx.Response(status, json=body, request=httpx.Request("GET", url))

    monkeypatch.setattr(jwks_module.httpx, "get", fake_get)
    with pytest.raises((httpx.HTTPStatusError, ValueError)):
        http_fetcher("https://idp.example.test/jwks")()


def test_an_outage_after_expiry_does_not_refetch_on_every_request() -> None:
    source = Source(jwks((KID, KEY)), OSError("down"))
    cache = source.cache()
    cache.key_for(KID)
    source.now = 150  # expired; one failed attempt, then the cooldown applies
    for _ in range(5):
        cache.key_for(KID)
    assert source.calls == 2


def test_a_failed_first_load_is_not_retried_inside_the_cooldown() -> None:
    source = Source(OSError("down"), jwks((KID, KEY)))
    cache = source.cache()
    for _ in range(3):
        with pytest.raises(SigningKeyError):
            cache.key_for(KID)
    assert source.calls == 1
    source.now = 11
    assert cache.key_for(KID) is not None


def test_one_unusable_key_does_not_hide_the_others() -> None:
    document = jwks((KID, KEY))
    document["keys"].insert(0, {"kty": "bogus", "kid": "weird"})
    assert Source(document).cache().key_for(KID) is not None
