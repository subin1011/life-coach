"""Dotted-path lookup into tool results (``milestones.0.title``)."""

from __future__ import annotations

from typing import Any


def lookup(data: Any, path: str) -> Any:
    """``data`` at the dotted ``path`` (list items by index); an empty path is ``data``.

    Raises:
        LookupError: a key or index on the path does not exist.
    """
    current = data
    for part in filter(None, path.split(".")):
        if isinstance(current, dict) and part in current:
            current = current[part]
        elif isinstance(current, list) and part.isdigit() and int(part) < len(current):
            current = current[int(part)]
        else:
            raise LookupError(part)
    return current
