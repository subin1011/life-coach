"""T27: source resolution, the preference file and the routed service factory."""

from pathlib import Path

import pytest

from lifecoach.auth import local_principal, principal_scope
from lifecoach.domains import DomainRegistry
from lifecoach.errors import (
    ErrorCode,
    SourceRequiredError,
    StoreNotConfiguredError,
    ValidationFailedError,
)
from lifecoach.routing import (
    PREFERENCES_FILE,
    SourcePreferenceStore,
    parse_source,
    resolve_source,
    routed_service_factory,
)
from lifecoach.storage import StoreKind, StoreRegistry
from lifecoach.storage.registry import local_factory

L, C = StoreKind.LOCAL, StoreKind.CLOUD


def test_source_required_has_its_own_code() -> None:
    assert SourceRequiredError.code is ErrorCode.SOURCE_REQUIRED


@pytest.mark.parametrize(
    ("explicit", "preferred", "configured", "expected"),
    [
        ("cloud", L, {L, C}, C),
        (L, C, {L, C}, L),
        (None, C, {L, C}, C),
        (None, None, {L}, L),
        (None, None, {C}, C),
        (None, L, {L}, L),
    ],
)
def test_resolution_order(explicit, preferred, configured, expected) -> None:  # type: ignore[no-untyped-def]
    assert resolve_source(explicit, preferred, configured) is expected


def test_two_stores_and_no_choice_requires_a_source() -> None:
    with pytest.raises(SourceRequiredError):
        resolve_source(None, None, {L, C})


def test_named_or_preferred_store_that_is_missing_never_falls_back() -> None:
    with pytest.raises(StoreNotConfiguredError):
        resolve_source("cloud", None, {L})
    with pytest.raises(StoreNotConfiguredError):
        resolve_source(None, C, {L})


def test_no_store_at_all() -> None:
    with pytest.raises(StoreNotConfiguredError):
        resolve_source(None, None, set())


def test_unknown_source_is_validation_failed() -> None:
    with pytest.raises(ValidationFailedError):
        parse_source("dropbox")
    assert parse_source("local") is L


def test_preference_round_trip_and_clear(tmp_path: Path) -> None:
    store = SourcePreferenceStore(tmp_path / "data")
    assert store.get() is None
    assert store.set("cloud") is C
    assert store.get() is C
    assert store.set(L) is L
    assert store.get() is L
    assert sorted(p.name for p in (tmp_path / "data").iterdir()) == [PREFERENCES_FILE]
    store.clear()
    store.clear()
    assert store.get() is None


def test_set_rejects_unknown_and_leaves_file_alone(tmp_path: Path) -> None:
    store = SourcePreferenceStore(tmp_path)
    store.set("local")
    with pytest.raises(ValidationFailedError):
        store.set("nope")
    assert store.get() is L


@pytest.mark.parametrize(
    "content", ["{not json", '{"default_source": "mars"}', '{"default_source": 3}']
)
def test_corrupt_preference_names_the_file(tmp_path: Path, content: str) -> None:
    (tmp_path / PREFERENCES_FILE).write_text(content)
    with pytest.raises(ValidationFailedError) as caught:
        SourcePreferenceStore(tmp_path).get()
    assert PREFERENCES_FILE in caught.value.message


@pytest.mark.parametrize("content", ["[]", '"cloud"', "5"])
def test_non_object_preference_is_invalid_not_unset(tmp_path: Path, content: str) -> None:
    (tmp_path / PREFERENCES_FILE).write_text(content)
    with pytest.raises(ValidationFailedError, match=PREFERENCES_FILE):
        SourcePreferenceStore(tmp_path).get()


@pytest.mark.parametrize("content", ["{}", '{"default_source": null}'])
def test_empty_shapes_mean_unset(tmp_path: Path, content: str) -> None:
    (tmp_path / PREFERENCES_FILE).write_text(content)
    assert SourcePreferenceStore(tmp_path).get() is None


def test_unreadable_preference_is_validation_failed(tmp_path: Path) -> None:
    (tmp_path / PREFERENCES_FILE).mkdir()
    with pytest.raises(ValidationFailedError):
        SourcePreferenceStore(tmp_path).get()


def test_failed_write_leaves_no_temp_file(tmp_path: Path, monkeypatch: pytest.MonkeyPatch) -> None:
    def boom(*_: object) -> None:
        raise OSError("disk full")

    monkeypatch.setattr("lifecoach.routing.os.replace", boom)
    with pytest.raises(OSError, match="disk full"):
        SourcePreferenceStore(tmp_path).set("local")
    assert list(tmp_path.iterdir()) == []


def _factory(tmp_path: Path, *, cloud: bool = False):  # type: ignore[no-untyped-def]
    registry = StoreRegistry.for_local(tmp_path)
    if cloud:
        registry.register(C, local_factory(tmp_path / "cloud"))
    prefs = SourcePreferenceStore(tmp_path)
    return routed_service_factory(registry, DomainRegistry(tmp_path / "domains"), prefs), prefs


def test_routed_factory_local_only_works_without_preference(tmp_path: Path) -> None:
    factory, _ = _factory(tmp_path)
    with principal_scope(local_principal("me")):
        assert factory().list_goals().items == ()


def test_routed_factory_reads_preference_each_call(tmp_path: Path) -> None:
    factory, prefs = _factory(tmp_path, cloud=True)
    with principal_scope(local_principal("me")):
        with pytest.raises(SourceRequiredError):
            factory()
        prefs.set("local")
        factory()
        prefs.set("cloud")
        factory()
        prefs.clear()
        with pytest.raises(SourceRequiredError):
            factory()
        factory(source="local")


def test_local_only_server_with_cloud_preference_fails_loudly(tmp_path: Path) -> None:
    factory, prefs = _factory(tmp_path)
    prefs.set("cloud")
    with principal_scope(local_principal("me")), pytest.raises(StoreNotConfiguredError):
        factory()


def test_explicit_source_beats_preference_and_bad_source_fails(tmp_path: Path) -> None:
    factory, prefs = _factory(tmp_path, cloud=True)
    prefs.set("cloud")
    with principal_scope(local_principal("me")):
        factory(source="local")
        factory(source="cloud")
        with pytest.raises(ValidationFailedError):
            factory(source="mars")


def test_explicit_source_ignores_a_corrupt_preference(tmp_path: Path) -> None:
    factory, _ = _factory(tmp_path)
    (tmp_path / PREFERENCES_FILE).write_text("{broken")
    with principal_scope(local_principal("me")):
        factory(source="local")


def test_stale_preference_error_names_the_file_to_reset() -> None:
    with pytest.raises(StoreNotConfiguredError, match=PREFERENCES_FILE):
        resolve_source(None, C, {L})
