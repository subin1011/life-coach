"""MCP resources for skill packs (T36): public, read from memory, never touching the disk.

Packs hold guidance text, not user goal data, so any authenticated client may read them (like
``lifecoach://guide/smart``). They are loaded once when the server is built.
"""

from __future__ import annotations

from mcp.server.fastmcp import FastMCP
from mcp.server.fastmcp.resources import FunctionResource

from lifecoach.auth.scopes import public_tool
from lifecoach.dto import PackListOut, PackOut, PackSectionOut, PackSummaryOut
from lifecoach.errors import NotFoundError
from lifecoach.mcp.resources import JSON, report_resource_errors
from lifecoach.skillpacks import PackRegistry, SkillPack
from lifecoach.skillpacks.pack import KEY_PATTERN

PACKS_URI = "lifecoach://packs"


def _summary(pack: SkillPack) -> PackSummaryOut:
    return PackSummaryOut(
        key=pack.key,
        title=pack.title,
        version=pack.version,
        description=pack.description,
        domains=list(pack.domains),
        section_ids=[s.id for s in pack.sections],
    )


def _full(pack: SkillPack) -> PackOut:
    return PackOut(
        key=pack.key,
        title=pack.title,
        version=pack.version,
        description=pack.description,
        domains=list(pack.domains),
        sections=[PackSectionOut(id=s.id, title=s.title, body=s.body) for s in pack.sections],
    )


def register_packs(server: FastMCP, registry: PackRegistry) -> None:
    """Register ``lifecoach://packs`` and the ``lifecoach://packs/{key}`` template."""

    @public_tool
    def packs() -> str:
        """The available coaching skill packs (guidance text per life domain)."""
        return PackListOut(packs=[_summary(p) for p in registry.all()]).model_dump_json()

    @public_tool
    def pack(key: str) -> str:
        """One skill pack with its sections of coaching guidance."""
        found = registry.get(key) if KEY_PATTERN.fullmatch(key) else None
        if found is None:
            raise NotFoundError("No such skill pack.")
        return _full(found).model_dump_json()

    server.add_resource(
        FunctionResource.from_function(
            report_resource_errors(packs),
            uri=PACKS_URI,
            name="packs",
            title="Skill packs",
            description=packs.__doc__,
            mime_type=JSON,
        )
    )
    server._resource_manager.add_template(  # noqa: SLF001 (mcp 1.30: no public template API)
        report_resource_errors(pack),
        uri_template=PACKS_URI + "/{key}",
        name="pack",
        title="A skill pack",
        description=pack.__doc__,
        mime_type=JSON,
    )
