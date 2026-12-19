"""Goal source routing (T27): which store a coach call touches, never guessed (ADR-0004).

Order: an explicit source, else the saved preference, else the only configured store, else
``SOURCE_REQUIRED``. A named or preferred store that is not configured fails with
``STORE_NOT_CONFIGURED``; there is no silent fallback to the other store. The preference lives in
``preferences.json`` in the data directory, so it is per machine, holds no goal content, and is
read on every call (the CLI may change it while a server runs).
"""

from __future__ import annotations

import json
import os
import tempfile
from collections.abc import Callable, Collection
from pathlib import Path

from lifecoach.auth.principal import repository_for_principal
from lifecoach.domains import DomainRegistry
from lifecoach.errors import (
    SourceRequiredError,
    StoreNotConfiguredError,
    ValidationFailedError,
)
from lifecoach.service import CoachService
from lifecoach.storage.registry import StoreKind, StoreRegistry

PREFERENCES_FILE = "preferences.json"
_KEY = "default_source"


def parse_source(value: str | StoreKind) -> StoreKind:
    """The :class:`StoreKind` named by ``value``; an unknown name is VALIDATION_FAILED."""
    try:
        return StoreKind(value)
    except ValueError:
        choices = ", ".join(kind.value for kind in StoreKind)
        raise ValidationFailedError([f"source must be one of: {choices}."]) from None


def resolve_source(
    explicit: str | StoreKind | None,
    preferred: StoreKind | None,
    configured: Collection[StoreKind],
) -> StoreKind:
    """Pick the store for one call (see the module docstring for the order)."""
    chosen = parse_source(explicit) if explicit is not None else preferred
    if chosen is not None:
        if chosen not in configured:
            hint = (
                ""
                if explicit is not None
                else f" It is the saved default source; clear it with `lifecoach source clear` or"
                f" the clear_source_preference tool (or delete {PREFERENCES_FILE})."
            )
            raise StoreNotConfiguredError(f"The {chosen.value} store is not configured.{hint}")
        return chosen
    if len(configured) == 1:
        return next(iter(configured))
    if not configured:
        raise StoreNotConfiguredError("No goal store is configured.")
    raise SourceRequiredError(
        "Both stores are configured: pass source ('local' or 'cloud') or set a default source."
    )


class SourcePreferenceStore:
    """The saved default source, one small JSON file in the data directory."""

    def __init__(self, root: Path) -> None:
        """Keep the preference under ``root`` (the data directory)."""
        self._path = root / PREFERENCES_FILE

    def get(self) -> StoreKind | None:
        """The saved default, ``None`` when unset. A corrupt file is VALIDATION_FAILED."""
        try:
            raw = json.loads(self._path.read_text(encoding="utf-8"))
        except FileNotFoundError:
            return None
        except (OSError, ValueError):
            raise self._invalid() from None
        if not isinstance(raw, dict):
            raise self._invalid()
        value = raw.get(_KEY)
        if value is None:
            return None
        if not isinstance(value, str):
            raise self._invalid()
        try:
            return StoreKind(value)
        except ValueError:
            raise self._invalid() from None

    def set(self, kind: str | StoreKind) -> StoreKind:
        """Save ``kind`` as the default (atomic replace) and return it."""
        chosen = parse_source(kind)
        self._path.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
        fd, tmp = tempfile.mkstemp(dir=self._path.parent, prefix=".preferences-")
        try:
            with os.fdopen(fd, "w", encoding="utf-8") as handle:
                json.dump({_KEY: chosen.value}, handle)
            os.replace(tmp, self._path)
        except BaseException:
            Path(tmp).unlink(missing_ok=True)
            raise
        return chosen

    def clear(self) -> None:
        """Remove the saved default (no error when none is saved)."""
        self._path.unlink(missing_ok=True)

    def _invalid(self) -> ValidationFailedError:
        return ValidationFailedError(
            [
                f"{PREFERENCES_FILE} in the data directory is invalid; "
                "delete it to reset the default source."
            ]
        )


RoutedServiceFactory = Callable[..., CoachService]


def routed_service_factory(
    registry: StoreRegistry,
    domains: DomainRegistry,
    preference: SourcePreferenceStore,
) -> RoutedServiceFactory:
    """A factory of services bound to the current principal and the routed store.

    Call it with no argument to use the saved preference, or ``source=`` to name a store. The
    preference is read on each call.
    """

    def build(source: str | StoreKind | None = None) -> CoachService:
        preferred = preference.get() if source is None else None
        kind = resolve_source(source, preferred, registry.configured())
        return CoachService(repository_for_principal(registry, kind), domains)

    return build
