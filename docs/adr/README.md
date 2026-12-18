# Architecture decision records

Short records of the decisions behind the MCP epic. Each is one page: context, decision,
consequences. Later work cites these instead of re-deriving them.

| ADR | Decision | Status |
| --- | --- | --- |
| [0001](0001-two-mcp-servers.md) | Two MCP servers: remote cloud coach and local stdio server | Accepted |
| [0002](0002-login-required-local-data.md) | Login is required everywhere; only goal data stays local | Accepted |
| [0003](0003-formatter-never-calls-an-llm.md) | The formatter returns structured gaps and never calls an LLM | Accepted |
| [0004](0004-multi-store-model.md) | A goal belongs to exactly one store; copies carry provenance | Accepted |

## Open questions and chosen defaults

Defaults are assumptions the product owner can overturn. Work proceeds on the default unless a
question is marked as blocking.

| Id | Question | Default | Status | Blocks |
| --- | --- | --- | --- | --- |
| D1 | One server or several? | Two goal servers (remote cloud, local stdio) plus a formatter in the shared code, exposed by both servers; shared tool code via one `build_server` factory | Default chosen | none |
| D2 | Is login required for local-only users? | Yes. The token never authorises uploading local goals | Default chosen | none |
| D3 | How do users see local and cloud goals together? | The local server optionally calls the cloud API with the user's own token and merges the views. Fallback: the host model composes the two servers using skill instructions | **Assumption, awaiting product-owner confirmation** | T28 (do not start before it is confirmed) |
| D4 | How does the formatter ask the user questions? | It returns deterministic gaps; the host model relays them, or MCP elicitation where the client supports it | Default chosen | none |
| D5 | Who issues tokens? | An external identity provider. We validate tokens as an OAuth 2.1 resource server and do not build an authorization server | Default chosen | none |
| D6 | What do reminders contain? | No goal text by default. Local-only users get calendar (ICS) or OS notifications | Default chosen | none |
