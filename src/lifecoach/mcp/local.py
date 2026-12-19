"""Local stdio MCP entry point: ``lifecoach-mcp-local`` or ``python -m lifecoach.mcp.local``.

stdout carries the protocol, so everything human-readable goes to stderr. Goals are stored under
``LIFECOACH_DATA_DIR`` (default ``userdata``), resolved to an absolute path at startup because an
MCP host starts the process from an arbitrary working directory.
"""

from __future__ import annotations

import functools
import logging
import os
import sys
from pathlib import Path

from pydantic import ValidationError

from lifecoach.auth import local_principal, principal_scope
from lifecoach.auth.scopes import ALL_SCOPES
from lifecoach.cloud_client import cloud_reader_from_settings
from lifecoach.config import data_dir
from lifecoach.domains import DomainRegistry
from lifecoach.errors import CoachError
from lifecoach.mcp.combined_tools import register_combined_tools
from lifecoach.mcp.guidance import COACHING_FLOW
from lifecoach.mcp.reminder_tools import reminder_service_factory_for
from lifecoach.mcp.server import build_server
from lifecoach.observability import configure_logging
from lifecoach.routing import SourcePreferenceStore, routed_service_factory
from lifecoach.settings import get_settings
from lifecoach.skillpacks import PackRegistry
from lifecoach.storage import StoreKind, StoreRegistry, local_reminder_factory

LOCAL_NAME = "lifecoach-local"
LOCAL_INSTRUCTIONS = (
    "Local Life Coach server. Goal data stays on this machine and is never sent to the cloud.\n\n"
    + COACHING_FLOW
    + "\n\nGoals that are still drafts cannot be coached: tools refuse them with "
    "GOAL_NOT_FORMATTED. Have the goal formatted first."
)
EXIT_STARTUP_ERROR = 2
DATA_DIR_MODE = 0o700

_log = logging.getLogger(__name__)


class LocalServerError(RuntimeError):
    """The local server cannot start (for example, the data directory is unusable)."""


def prepare_data_dir(path: Path) -> Path:
    """Absolute, existing, writable data directory; owner-only (0700) when newly created."""
    root = path.expanduser().resolve()
    try:
        root.mkdir(mode=DATA_DIR_MODE, parents=True, exist_ok=True)
    except OSError as error:
        raise LocalServerError(
            f"Cannot create the data directory {root}: {error.strerror}"
        ) from error
    if not os.access(root, os.R_OK | os.W_OK | os.X_OK):
        raise LocalServerError(f"The data directory {root} is not a readable, writable folder.")
    return root


def main() -> int:
    """Serve MCP over stdio until the client disconnects, as the configured local principal.

    The process owner is the only caller of a stdio server, so it holds every scope.
    Returns the process exit code: 0 after a normal stop, 2 when startup fails.
    """
    try:
        settings = get_settings()
        configure_logging(settings.log_level)
        root = prepare_data_dir(data_dir())
        _log.info("Serving local goals from %s", root)
        principal = local_principal(settings.local_user_id, ALL_SCOPES)
        registry = StoreRegistry.for_local(root)
        preference = SourcePreferenceStore(root)
        factory = routed_service_factory(registry, DomainRegistry(root / "domains"), preference)
        server = build_server(
            LOCAL_NAME,
            LOCAL_INSTRUCTIONS,
            service_factory=factory,
            reminder_service_factory=reminder_service_factory_for(local_reminder_factory(root)),
            packs=PackRegistry(root / "packs"),
            source_preference=preference,
            configured_sources=registry.configured,
        )
        register_combined_tools(
            server,
            local_service=functools.partial(factory, source=StoreKind.LOCAL),
            cloud=cloud_reader_from_settings(settings),
        )
    except (LocalServerError, ValidationError, CoachError) as error:
        print(f"lifecoach-mcp-local: {error}", file=sys.stderr)
        return EXIT_STARTUP_ERROR
    with principal_scope(principal):
        server.run(transport="stdio")
    return 0


if __name__ == "__main__":  # pragma: no cover
    raise SystemExit(main())
