"""Pack registry: built-in packs plus, optionally, one user directory (T36)."""

from __future__ import annotations

import logging
from dataclasses import dataclass
from pathlib import Path

from lifecoach.skillpacks.pack import PackError, SkillPack, load_pack

BUILTIN_DIR = Path(__file__).parent / "builtin"
MAX_PACKS = 50
_log = logging.getLogger(__name__)


@dataclass(frozen=True)
class PackProblem:
    """A pack that was skipped: its directory name and why (no absolute paths)."""

    pack: str
    reason: str


class PackRegistry:
    """Loads packs once; a user pack overrides a built-in one with the same key.

    An invalid pack is skipped and listed in :attr:`problems` instead of stopping the server.
    The remote server must pass no ``user_dir``: a process-wide directory would show one user's
    private packs to every other user.
    """

    def __init__(self, user_dir: Path | None = None) -> None:
        """Load built-in packs, then any in ``user_dir``."""
        self._packs: dict[str, SkillPack] = {}
        self.problems: list[PackProblem] = []
        for directory in (BUILTIN_DIR, user_dir):
            if directory is not None and directory.is_dir():
                self._load(directory)

    def _load(self, root: Path) -> None:
        try:
            entries = [
                p for p in sorted(root.iterdir()) if not p.name.startswith(".") and p.is_dir()
            ]
        except OSError:
            self.problems.append(PackProblem(root.name[:80], "cannot list the packs directory"))
            _log.warning("Cannot list skill pack directory %s", root.name)
            return
        for path in entries[MAX_PACKS:]:
            self.problems.append(PackProblem(path.name[:80], f"more than {MAX_PACKS} packs"))
        for path in entries[:MAX_PACKS]:
            try:
                pack = load_pack(path)
            except PackError as error:
                self.problems.append(PackProblem(path.name[:80], str(error)))
                _log.warning("Skipped skill pack %s: %s", path.name, error)
            else:
                if pack.key in self._packs:
                    _log.warning("Skill pack %s overrides an earlier pack", pack.key)
                self._packs[pack.key] = pack

    def get(self, key: str) -> SkillPack | None:
        """The pack with ``key``, or ``None``."""
        return self._packs.get(key)

    def all(self) -> list[SkillPack]:
        """All packs sorted by key."""
        return [self._packs[key] for key in sorted(self._packs)]
