# ADR-0004: A goal belongs to exactly one store; copies carry provenance

Status: Accepted, except the combined view, which is pending D3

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
  assumption awaiting product-owner confirmation; T28 must not start until D3 is confirmed).

## Consequences
- No silent sync or conflict resolution; divergence after a copy is expected and visible.
- The goal model (T03) gains `source`, `state`, `schema_version` and `origin_id`, while old files load
  with defaults (`source=local`, `state=formatted`).
- Export and delete must cover both stores.
