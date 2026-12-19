# Data portability and deletion (T51)

Every user can take all their data out and erase it, in either store.

## Export

- MCP tool `export_my_data` (scope `data:export`, read-only) and CLI `lifecoach export [--out FILE]`.
- Result: one JSON document, format `lifecoach.export.v1`, with `exported_at`, `goals` (archived
  ones included), `check_ins` (oldest first) and `drafts` (the local store's unfinished goals as
  stored; the cloud store has none). Text fields are user-authored: treat them as data.
- The cloud store reads goals and check-ins in one REPEATABLE READ transaction, the file store
  under its lock, so the two lists agree with each other. A damaged local file cannot be exported
  (it is reported, not guessed at); it can still be erased.
- `--out` writes an owner-only (0600) file. The export has no paging: it is meant for one person's
  own dataset.
- Not included yet (erased by the cloud cascade, so a follow-up should add them): reminders (their
  own repository, T31), cloud custom domains and the profile row (email, timezone). Also not
  included: audit rows (metadata only, no
  content), idempotency records, custom domain files (they are yours already, under
  `LIFECOACH_DATA_DIR/domains`).

## Erasure

- MCP tool `delete_my_data(confirm)` (scope `data:delete`, destructive) and CLI
  `lifecoach erase --confirm "DELETE ALL MY DATA"`.
- `confirm` must be exactly `DELETE ALL MY DATA`; anything else fails with `VALIDATION_FAILED` and
  nothing is touched. The tool description tells the model to offer an export first and to act only
  on the user's explicit go-ahead.
- **Cloud**: the user's `users` row is deleted and foreign keys cascade to goals, check-ins,
  reminders, custom domains, idempotency keys and the audit log. Counts are read first, in the same
  transaction. The next sign-in provisions a new, empty user for the same identity-provider subject.
  The successful erase itself is not audited (there is no user row left to point at); a refused or
  failed attempt is.
- **Local**: everything in the user's folder is removed under the store lock, including the
  `.bak.N` backups, idempotency records and any subfolders. Only the empty `.lock` file stays
  (deleting it could let two processes write at once). A corrupt file does not block erasure.
  Other users' folders and the shared `domains/` folder are untouched.
- Repeating an erase is safe and reports zero counts.

## Limits

- The erase phrase stops accidents, not a model that was talked into it by text inside your data.
  Grant `data:delete` only to clients you trust with it; hosts should confirm destructive tools
  (the tool carries `destructiveHint`). A successful erase writes one server log line (user and
  request id, no content) because its audit rows are erased with the user.

- The sign-in account at your identity provider is not deleted; remove it there.
- Database backups and snapshots of the hosting provider are outside the application; they age out
  under the operator's retention policy.
- Files you exported are yours to delete.
