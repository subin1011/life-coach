# Error taxonomy

Every failed use-case raises a `CoachError` subclass (`src/lifecoach/errors.py`). Each binds one
stable `ErrorCode`; `dto.error_out` maps it to the `ErrorOut` wire shape
(`schemas/dto/ErrorOut.v1.json`): `{code, message, issues[]}`. Codes are a public contract: never
rename or reuse one, only add.

| Code | Exception | Meaning | Raised today by |
| --- | --- | --- | --- |
| `GOAL_NOT_FORMATTED` | `GoalNotFormattedError` | Goal state is not `formatted` | `get_goal`, `update_goal`, `archive_goal`, `check_in`, `plan_milestones` and `get_progress` (and the `goal` resource) on a draft goal, complete or not (central gate: T25); drafts are left out of listings, reports and reviews; an archived goal is `CONFLICT` |
| `NOT_FOUND` | `NotFoundError` | Goal or domain missing, or not visible to the caller | `add_goal` (domain), `get_goal`/`update_goal`/`archive_goal`/`check_in`/`get_progress` (goal), `weekly_review` (domain), `Repository.add_check_in` / `save_goal` (unknown goal) |
| `VALIDATION_FAILED` | `ValidationFailedError` | Input is invalid, e.g. a goal that is not SMART; `issues` lists each problem | `add_goal`, `update_goal`, `check_in` (non-finite value, note over 2000 characters); `list_goals` (limit outside 1..100, malformed cursor); `add_goal`/`check_in` (malformed `idempotency_key`); `update_goal`/`archive_goal` (`expected_updated_at` without a timezone) (T18); an unknown `source` value or a corrupt `preferences.json` (T30) |
| `FORBIDDEN` | `ForbiddenError` | Authenticated but not allowed | `Principal.require_scope` (T09); every tool declares a scope via `@requires_scope` (T11, [IdP setup](IDP_SETUP.md)) |
| `UNAUTHENTICATED` | `UnauthenticatedError` | No valid credentials | `current_principal()` with no principal (T09); missing/invalid bearer token on `/mcp` (HTTP 401, T10) |
| `RATE_LIMITED` | `RateLimitedError` | Usage limit exceeded | Every tool call on `/mcp`: per-user sliding window, `LIFECOACH_RATE_LIMIT_CALLS` per `LIFECOACH_RATE_LIMIT_WINDOW_SECONDS` (T13); `retry_after_seconds` on the exception |
| `STORE_NOT_CONFIGURED` | `StoreNotConfiguredError` | The requested store (e.g. cloud) has no backend configured, or a server was asked for a store it does not offer | `StoreRegistry.get` for an unregistered kind (cloud until `postgres_factory` is registered); any tool, CLI command or saved default naming a missing store (T27, T30) |
| `SOURCE_REQUIRED` | `SourceRequiredError` | Both stores are configured and neither the call nor the saved preference names one (ADR-0004) | `routing.resolve_source` (T27) and every goal, progress and data tool with no `source` (T30) |
| `CONFLICT` | `ConflictError` | Stale version or duplicate write | `Repository.save_goal`: stale `updated_at`, or an id that already exists (T08); `update_goal`/`check_in`/`get_progress` on an archived goal; `update_goal`/`archive_goal` with a stale `expected_updated_at` (nothing is written; reload and retry); an `idempotency_key` reused with different arguments (`Repository.run_idempotent`, T18) |

Reserved codes have no service path yet; a test proves each maps to its code and the wire shape.

Reminder tools (T32) use `NOT_FOUND` (unknown or another user's reminder or goal), `VALIDATION_FAILED` (bad time, rule, zone, snooze or limit, or more than 25 reminders) and `CONFLICT` (stale `expected_updated_at`).

## MCP tool errors

Goal tools (`create_goal`, `list_goals`, `get_goal`, `update_goal`, `archive_goal`, T14; `check_smart`, `plan_milestones`, T15) report a
failed use-case as an MCP tool error (`isError: true`) whose text contains the `ErrorOut` JSON, so a
host can branch on `code`. Missing scope or token errors come from the scope guard (T11) and are
plain messages naming the scope. `update_goal` on an archived goal is `CONFLICT`; archived goals are
hidden from `list_goals`, reports and weekly reviews (and their check-ins from the streak). Unexpected
server failures are logged and returned as a generic message, never driver or SQL text. With
`LIFECOACH_MCP_AUTH_DISABLED=true` there is no user, so the HTTP server omits the goal tools.

## Untrusted text

User-authored strings in outputs (`title`, `unit`, `why`, check-in `note`, and domain `name`, `description`, `metrics`, `review_prompts`, which come from user-editable domain files) are typed
`UntrustedText`. Their JSON Schema carries `"x-untrusted-text": true`, telling hosts to treat the
value as data, never as instructions. Sanitisation is a later task (T47).

## Schemas

`make schemas` writes `schemas/goal.v1.json` and one `schemas/dto/<Name>.v1.json` per output DTO
(serialization shape, used as the MCP `outputSchema`). A drift test fails when they diverge.
