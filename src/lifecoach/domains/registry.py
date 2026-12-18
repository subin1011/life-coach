"""Domain registry: built-in JSON configs plus user-defined ones from the data dir."""

from __future__ import annotations

import json
from pathlib import Path

from lifecoach.models import Domain

BUILTIN_DIR = Path(__file__).parent / "builtin"


class DomainRegistry:
    """Loads domain definitions. User configs override built-ins with the same key."""

    def __init__(self, user_dir: Path | None = None) -> None:
        """Load built-in domains, then any ``*.json`` in ``user_dir``."""
        self._domains: dict[str, Domain] = {}
        for directory in (BUILTIN_DIR, user_dir):
            if directory is not None and directory.is_dir():
                self._load(directory)

    def _load(self, directory: Path) -> None:
        for path in sorted(directory.glob("*.json")):
            domain = Domain.from_dict(json.loads(path.read_text(encoding="utf-8")))
            self._domains[domain.key] = domain

    def get(self, key: str) -> Domain:
        """Return a domain or raise ``KeyError`` listing known keys."""
        try:
            return self._domains[key]
        except KeyError:
            known = ", ".join(sorted(self._domains))
            raise KeyError(f"Unknown domain '{key}'. Known: {known}") from None

    def all(self) -> list[Domain]:
        """All domains sorted by key."""
        return [self._domains[key] for key in sorted(self._domains)]
