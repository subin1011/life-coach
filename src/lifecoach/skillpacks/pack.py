"""The skill pack format and its strict loader (see docs/SKILL_PACKS.md).

A pack is a directory ``<key>/`` holding ``pack.json`` and markdown section files. Loading is
deterministic and defensive: packs may be user-authored, so every path, size and type is checked
and nothing outside the pack directory is read.
"""

from __future__ import annotations

import json
import os
import re
import stat
from dataclasses import dataclass
from pathlib import Path
from typing import Any, Final

SCHEMA_VERSION: Final = 1
MANIFEST: Final = "pack.json"
KEY_PATTERN: Final = re.compile(r"[a-z][a-z0-9_-]{0,39}")
VERSION_PATTERN: Final = re.compile(r"(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)\.(0|[1-9][0-9]*)")
MAX_MANIFEST_BYTES: Final = 16_000
MAX_SECTION_BYTES: Final = 20_000
MAX_PACK_BYTES: Final = 100_000
MAX_SECTIONS: Final = 20
MAX_DOMAINS: Final = 10
MAX_TITLE: Final = 80
MAX_DESCRIPTION: Final = 300
_TOP_FIELDS: Final = {
    "schema_version",
    "key",
    "title",
    "version",
    "description",
    "domains",
    "sections",
}
_SECTION_FIELDS: Final = {"id", "title", "file"}


class PackError(ValueError):
    """A pack is invalid; the message names the field or file but never an absolute path."""


@dataclass(frozen=True)
class PackSection:
    """One markdown section of a pack."""

    id: str
    title: str
    body: str


@dataclass(frozen=True)
class SkillPack:
    """A validated, fully loaded pack (held in memory; never re-read from disk)."""

    key: str
    title: str
    version: str
    description: str
    domains: tuple[str, ...]
    sections: tuple[PackSection, ...]


def _checked_path(directory: Path, name: str) -> Path:
    """``name`` as a path inside ``directory``, refusing odd names, traversal and symlinks."""
    if not name or name != name.strip() or "\\" in name or "\0" in name:
        raise PackError("invalid file name")
    relative = Path(name)
    if relative.is_absolute() or ".." in relative.parts:
        raise PackError(f"{name[:80]!r}: must be a relative path inside the pack")
    current = directory
    for part in relative.parts:
        current = current / part
        if current.is_symlink():
            raise PackError(f"{name}: symbolic links are not allowed")
    return current


def _read_file(directory: Path, name: str, limit: int) -> str:
    """Read one regular file inside ``directory`` as UTF-8, at most ``limit`` bytes."""
    path = _checked_path(directory, name)
    try:
        descriptor = os.open(
            path, os.O_RDONLY | getattr(os, "O_NOFOLLOW", 0) | getattr(os, "O_NONBLOCK", 0)
        )
        with os.fdopen(descriptor, "rb") as handle:
            if not stat.S_ISREG(os.fstat(handle.fileno()).st_mode):
                raise PackError(f"{name}: not a regular file")
            data = handle.read(limit + 1)
    except OSError as error:
        raise PackError(f"{name}: cannot be read") from error
    if len(data) > limit:
        raise PackError(f"{name}: larger than {limit} bytes")
    try:
        return data.decode("utf-8")
    except UnicodeDecodeError as error:
        raise PackError(f"{name}: not valid UTF-8") from error


def _reject_duplicates(pairs: list[tuple[str, Any]]) -> dict[str, Any]:
    keys = [k for k, _ in pairs]
    if len(keys) != len(set(keys)):
        raise PackError(f"{MANIFEST}: duplicate JSON key")
    return dict(pairs)


def _text(data: dict[str, Any], field: str, limit: int, where: str = MANIFEST) -> str:
    value = data.get(field)
    if (
        not isinstance(value, str)
        or not value.strip()
        or len(value) > limit
        or not value.isprintable()
    ):
        raise PackError(
            f"{where}: {field} must be a non-empty, single-line string of at most {limit} chars"
        )
    return value


def _key(value: Any, field: str) -> str:
    if not isinstance(value, str) or not KEY_PATTERN.fullmatch(value):
        raise PackError(f"{MANIFEST}: {field} must match {KEY_PATTERN.pattern}")
    return value


def _manifest(directory: Path) -> dict[str, Any]:
    try:
        text = _read_file(directory, MANIFEST, MAX_MANIFEST_BYTES)
        data = json.loads(text, object_pairs_hook=_reject_duplicates)
    except PackError:
        raise
    except (ValueError, RecursionError) as error:  # JSONDecodeError, huge ints, deep nesting
        raise PackError(f"{MANIFEST}: invalid JSON") from error
    if not isinstance(data, dict) or set(data) != _TOP_FIELDS:
        raise PackError(f"{MANIFEST}: must be an object with exactly {sorted(_TOP_FIELDS)}")
    return data


def _domains(value: Any) -> tuple[str, ...]:
    if not isinstance(value, list) or not 1 <= len(value) <= MAX_DOMAINS:
        raise PackError(f"{MANIFEST}: domains must list 1 to {MAX_DOMAINS} domain keys")
    domains = tuple(_key(item, "domains[]") for item in value)
    if len(set(domains)) != len(domains):
        raise PackError(f"{MANIFEST}: domains must be unique")
    return domains


def _require_unique(values: list[str], what: str) -> None:
    if len(set(values)) != len(values):
        raise PackError(f"{MANIFEST}: {what} must be unique")


def _sections(directory: Path, value: Any) -> tuple[PackSection, ...]:
    if not isinstance(value, list) or not 1 <= len(value) <= MAX_SECTIONS:
        raise PackError(f"{MANIFEST}: sections must list 1 to {MAX_SECTIONS} sections")
    sections: list[PackSection] = []
    total = 0
    for item in value:
        if not isinstance(item, dict) or set(item) != _SECTION_FIELDS:
            raise PackError(f"{MANIFEST}: each section needs exactly {sorted(_SECTION_FIELDS)}")
        file = item["file"]
        if not isinstance(file, str) or not file.endswith(".md"):
            raise PackError(f"{MANIFEST}: section file must be a .md file name")
        body = _read_file(directory, file, MAX_SECTION_BYTES)
        if not body.strip():
            raise PackError(f"{file}: must not be empty")
        total += len(body.encode("utf-8"))
        sections.append(
            PackSection(_key(item["id"], "section id"), _text(item, "title", MAX_TITLE, file), body)
        )
    _require_unique([s.id for s in sections], "section ids")
    _require_unique([item["file"] for item in value], "section files")
    if total > MAX_PACK_BYTES:
        raise PackError(f"pack text is larger than {MAX_PACK_BYTES} bytes")
    return tuple(sections)


def load_pack(directory: Path) -> SkillPack:
    """Load and validate the pack in ``directory`` (its name must equal the pack key).

    Raises:
        PackError: for any format violation, naming the field or relative file at fault.
    """
    if directory.is_symlink() or not directory.is_dir():
        raise PackError(f"{directory.name}: not a pack directory")
    data = _manifest(directory)
    if type(data["schema_version"]) is not int or data["schema_version"] != SCHEMA_VERSION:
        raise PackError(f"{MANIFEST}: schema_version must be {SCHEMA_VERSION}")
    key = _key(data["key"], "key")
    if key != directory.name:
        raise PackError(f"{MANIFEST}: key {key!r} must equal the directory name")
    version = data["version"]
    if not isinstance(version, str) or not VERSION_PATTERN.fullmatch(version):
        raise PackError(f"{MANIFEST}: version must be semantic (X.Y.Z)")
    return SkillPack(
        key=key,
        title=_text(data, "title", MAX_TITLE),
        version=version,
        description=_text(data, "description", MAX_DESCRIPTION),
        domains=_domains(data["domains"]),
        sections=_sections(directory, data["sections"]),
    )
