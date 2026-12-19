# ADR-0004: A goal belongs to exactly one store; copies carry provenance

Status: Accepted (the combined view was confirmed under D3 on 2026-12-19 and is built in T28)

## Context
With a cloud store and a local store, the same goal could exist twice, drift apart or be moved
without the user noticing.

## Decision
- Every goal lives in exactly one store, recorded as `source` (`cloud` or `local`). Every response
  states its source, and ambiguous calls fail with `SOURCE_REQUIRED` instead of guessing.
- Goal ids are ULIDs. A copy between stores is a new goal whose `origin_id` points at the
  original; copying is idempotent on `origin_id`.
- Moving a goal needs explicit confirmation and removes it from the source store.
- A combined view is a read-only merge by the local server using the user's own token (D3,
  confirmed by the product owner; see "Combined view (T28)" below).

## Consequences
- No silent sync or conflict resolution; divergence after a copy is expected and visible.
- The goal model (T03) gains `source`, `state`, `schema_version` and `origin_id`, while old files load
  with defaults (`source=local`, `state=formatted`).
- Export and delete must cover both stores.

## Source routing (T27)
`lifecoach.routing.resolve_source` picks the store: explicit source, else the saved default
(`preferences.json` in the data directory, per machine, read on every call), else the only
configured store, else `SOURCE_REQUIRED`. A named or preferred store that is not configured fails
with `STORE_NOT_CONFIGURED`; there is no fallback. Export and delete (T29) must include the file.
A file that is not a JSON object with a valid `default_source` is `VALIDATION_FAILED`, never a silent reset.

## Combined view (T28)
`lifecoach.combined.combined_view` lists every active, formatted goal from both stores, once each.
A copy (its `origin_id` names a goal in the other store) is dropped, and the original lists the
copy's store in `also_in`. Each store reports `ok`, `not_configured`, or `unavailable`; a cloud
failure shows local goals and a generic message, never the error text.

What leaves the machine: only when `LIFECOACH_CLOUD_URL` and `LIFECOACH_CLOUD_TOKEN` are both set,
the local server connects to the cloud `/mcp` endpoint with the user's own token and calls
`list_goals` (active only) and `get_progress` per goal. No local goal text is sent. Copy and move
(T29) are the only way goal text moves between stores.


## Source switch (T30)
- Goal, progress and data tools take an optional `source` argument (last). Omitted means the routing order above. The CLI has `--source` on goal commands and `lifecoach source show|set|clear`.
- The local server has `get_source_preference`, `set_source_preference` and `clear_source_preference`. They do not go through routing, so a corrupt file can still be read and cleared.
- Delete and erase with `source` erase only that store. Erasing both stores is T29's job; until then a delete covers only the store named.
