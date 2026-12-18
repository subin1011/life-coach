# ADR-0001: Two MCP servers, remote cloud and local stdio

Status: Accepted

## Context
Users want the coach inside AI hosts through MCP. A hosted MCP server cannot read a user's disk,
yet some users want goals to stay on their own machine. A single server cannot satisfy both.

## Decision
- **Remote cloud coach**: streamable-HTTP MCP server inside the existing FastAPI app, OAuth
  protected, backed by Postgres. It owns cloud goals.
- **Local coach**: stdio MCP server run on the user's machine. It owns the file-based store and
  also hosts the formatter (see ADR-0003). The formatter makes no network calls.
- The formatter is deterministic and lives in the shared code, so the remote server exposes the same
  formatter tool through `build_server`; cloud-only users do not need the local server.
- Both servers are built from one `build_server` factory so tool definitions, output schemas and
  error codes are shared rather than copied.

## Consequences
- Local goals reach our servers only when the user explicitly copies or moves them (ADR-0004); the user's AI provider still sees whatever the user shares
  in conversation, and docs must say so ("local" means not stored by us).
- Two deployment targets and a compatibility matrix across MCP clients to maintain.
- A combined view needs an explicit mechanism (open question D3, ADR-0004).
