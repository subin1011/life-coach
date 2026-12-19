"""Model Context Protocol servers for Life Coach (see docs/adr/0001-two-mcp-servers.md)."""

from lifecoach.mcp.server import build_server

__all__ = ["build_server"]
