"""Runtime configuration from the environment."""

from __future__ import annotations

import os
from collections.abc import Mapping
from pathlib import Path

DEFAULT_DATA_DIR = "userdata"


def data_dir(env: Mapping[str, str] | None = None) -> Path:
    """Directory holding ALL user data. Git-ignored; never commit anything inside it."""
    source = os.environ if env is None else env
    return Path(source.get("LIFECOACH_DATA_DIR", DEFAULT_DATA_DIR)).expanduser()
