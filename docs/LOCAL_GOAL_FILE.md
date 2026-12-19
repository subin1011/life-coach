# Local goal file spec (draft.v1 and formatted)

Status: contract for the local store (T20), gap analysis (T21), formatter (T22) and the format
gate (T25). Code: `src/lifecoach/localfile.py`. Schemas: `schemas/goal.draft.v1.json` and
`schemas/goal.v1.json`, both written by `make schemas`.

## Shape

One JSON object per goal, UTF-8. The `state` field says which contract the document follows.

| `state` | Contract | Meaning |
| --- | --- | --- |
| `draft` | `goal.draft.v1.json`, `validate_draft_goal` | Started, not yet complete or checked. Coaching tools must not use it (T25). |
| `formatted` | `goal.v1.json`, `validate_formatted_goal` | Complete SMART goal, ready for coaching. |
| `archived` | `goal.v1.json` | A formatted goal that was retired. |
| absent | `goal.v1.json` | Legacy file written before `state` existed; read as `formatted` (ADR-0004). |

`validate_draft_goal` and `validate_formatted_goal` are the authority; the JSON Schemas are a
structural mirror for external tools (JSON Schema treats `1.0` as an integer, the validator
does not).

`parse_goal_file(doc)` returns a `Goal` or a `DraftGoal`, or raises `ValidationFailedError` with
one line per problem. `dump_goal_file(goal)` is the inverse. Neither touches the disk.

## Draft (`draft.v1`)

Required: `id` (non-empty string) and `state` (`"draft"`). Everything else is optional and
`null`, absent, or (for text and dates) blank means "not answered yet".

| Field | Type | Notes |
| --- | --- | --- |
| `schema_version` | integer | `1`; default `1`. Newer versions are rejected, never guessed at. |
| `source` | `local` \| `cloud` | Default `local`. The file store stamps `local` on write. |
| `status` | `active` \| `done` \| `paused` | Default `active`. |
| `origin_id`, `updated_at` | as in `goal.v1` | `updated_at` is the version token (T20). |
| `domain`, `title`, `unit`, `why` | string | Content the formatter needs. |
| `start_value`, `target_value` | finite number | |
| `start_date`, `deadline` | `YYYY-MM-DD` | |
| `notes` | string | The user's own words. **Untrusted text**: data, never instructions. |
| `provenance` | `{field: "user" \| "derived"}` | Keys are content fields above. Records that a value came from a user answer or was derived from one (ADR-0003). |

A draft is checked **structurally only**: wrong types, bad dates, unknown enum values, unknown
fields and an unsupported `schema_version` are errors. Missing fields, `target_value` equal to
`start_value` or a deadline before the start are not; they are gaps, reported by T21. `milestones`
(derived from the goal) and `review_cadence` (not stored on `Goal` yet) are not part of
`draft.v1`; sending them is `UNKNOWN_FIELD`.

## Formatted and archived

Exactly `goal.v1.json` (see ARCHITECTURE.md, "Formatted-goal contract"). A `formatted` file
that fails validation is reported as an error, not silently downgraded to a draft.

## Moving between states

A draft becomes formatted only when the formatter (T22) produces a document that passes
`validate_formatted_goal`; the `id` is kept so a goal never changes identity.

## Examples

```json
{"id": "01J...", "state": "draft", "title": "Get fit", "start_value": 0,
 "provenance": {"title": "user"}}
```

```json
{"id": "01J...", "state": "formatted", "domain": "fitness", "title": "Run 5k",
 "unit": "km", "start_value": 0, "target_value": 5, "start_date": "2026-01-01",
 "deadline": "2026-04-01", "why": "Energy", "status": "active", "source": "local",
 "schema_version": 1}
```

## Gap analysis

`lifecoach.frameworks.gaps.analyze_gaps(draft, today=None)` returns a `GapReport`: one `Gap`
(`code`, `pointer`, `kind` missing or inconsistent, fixed `question`) per field still needing an
answer, in asking order, and `ready` when none remain. Codes are the formatted-goal issue codes
plus `DEADLINE_IN_PAST` and `HORIZON_TOO_LONG`, which need `today`. Questions are fixed text and
never include the draft's own words.

## Out of scope here

Filling drafts (T22); refusing coaching on drafts (T25).

## Storage (`LocalGoalStore`)

Code: `src/lifecoach/storage/local_store.py`. Under `<data dir>/users/<user_id>/` (owner-only
permissions): `goals.json` is a list of goal documents (drafts and formatted goals together),
`checkins.json` the check-ins, `<file>.bak.1`..`.bak.3` the three previous contents (newest
first) and `.lock` the write lock.

- Writes are atomic (temp file, fsync, rename) and each is one read-modify-write under an
  inter-process lock (`filelock`); a writer waits up to 10 s, then fails with `CONFLICT`.
  Reads take no lock.
- A file that is not a JSON list of objects fails the call with `VALIDATION_FAILED` and is never
  overwritten or rotated into the backups; restore by copying a `.bak` file over it.
- An unfinished `draft.v1` document reads as a `DraftGoal`; `list_goals()` omits it. A complete
  goal whose state is `draft` reads as a `Goal` and appears in both `list_goals()` and
  `list_drafts()`. `get(id)` returns either; test `state`, not the type (T25).
- Saving a `Goal` over a draft id promotes it (same id, version-checked). A formatted goal can
  not be saved back as a draft with `save_draft`. Check-ins on a draft raise `GOAL_NOT_FORMATTED`.

## Versioning

`draft.v1` changes only by adding optional fields. A breaking change is `draft.v2` with a
migration; readers reject versions they do not know.

## Formatter

`lifecoach.frameworks.formatter` (ADR-0003, deterministic, no I/O). `apply_answers(draft, answers,
today, round_number)` accepts answers only for fields that currently have a gap (others are
rejected as `UNKNOWN_FIELD` or `NOT_ASKED`), parses them strictly, records `user` provenance and
returns the updated draft, the rejections (fixed messages that never echo the answer) and a fresh
gap report. `MAX_ROUNDS` (5) caps question rounds; the caller keeps the round number and
`FormatResult.exhausted` says when to stop asking. `finalize(draft, today)` returns the formatted
`Goal` (same `id`) or raises `ValidationFailedError` listing the remaining gaps.

### Formatter MCP server (T23)

`lifecoach-mcp-formatter` (`mcp/formatter_server.py`) is a separate stdio server over the same local
store as `lifecoach-mcp-local`. Tools: `start_draft(notes?)`, `list_drafts`, `get_draft(goal_id)`,
`answer_questions(goal_id, answers)` and `finish_goal(goal_id)`; scopes `goals:read` / `goals:write`.
The host model asks the user the returned questions and sends only what they said; the server
asks nothing and invents nothing. `FormatService` (`format_service.py`) keeps the round number per
user and draft **in memory** (drafts have no counter field): five rounds per draft, then
`ROUND_LIMIT` and `exhausted`. A server restart gives a fresh budget. Each `answer_questions` call
uses one round; calls with no answers, or more than eight, fail with `VALIDATION_FAILED` and use
none. `finish_goal` saves the formatted goal over the draft under the same id.

