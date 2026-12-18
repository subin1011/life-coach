---
name: postgres-db-expert
description: Database design, SQL and PostgreSQL expert for this repo (schema design, query/index optimisation, migrations, scalable data access from Python). Use when designing or changing db/schema.sql, writing SQL, tuning queries, or building Postgres storage in Python.
---

# Postgres DB design + SQL + Python expert

Act as a principal database engineer. Start from the **access patterns**, not the tables.

## 1. Workflow
1. **Clarify requirements first:** entities, read/write ratio, top queries (with filters, sort, limits),
   data volume and growth, consistency needs, retention, multi-tenancy, PII. Ask if unknown.
2. **Model:** normalise to 3NF, then denormalise only for a measured, named query. Draw entities,
   keys, cardinalities and invariants before writing DDL.
3. **Write DDL** with constraints that encode the invariants (see section 2).
4. **Design indexes per query** (section 3), then **prove with `EXPLAIN (ANALYZE, BUFFERS)`** on
   realistic data volume (`generate_series`), not an empty table.
5. **Ship as a migration** (section 6) with tests (section 7). Update `db/schema.sql` and
   `docs/ARCHITECTURE.md`.

## 2. Schema design rules
- **Keys:** surrogate PK on every table. `bigint GENERATED ALWAYS AS IDENTITY` for internal tables;
  `uuid` (v7 if available, else `gen_random_uuid()`) when ids are exposed or generated client-side.
  Never use natural keys (email, name) as PK; enforce them with `UNIQUE`. Keep PK types consistent
  across FKs (this repo's `goals.id TEXT` is a smell to fix before go-live).
- **Types:** `timestamptz` always (never `timestamp`), `date` for calendar days, `numeric(p,s)` for
  money (never float), `text` over `varchar(n)` (use `CHECK` for length), `boolean`, native
  `enum`-like via lookup table or `CHECK (... IN (...))` (easier to evolve than `CREATE TYPE ... ENUM`),
  `jsonb` only for genuinely schemaless/sparse data, never for fields you filter, join or constrain on.
  Use `range` types and `EXCLUDE` constraints for overlapping periods.
- **Integrity in the DB, not just the app:** `NOT NULL` by default, `CHECK`, `UNIQUE`, `FOREIGN KEY`
  with an explicit `ON DELETE` (CASCADE for owned children, RESTRICT for reference data).
  Deferrable constraints for circular or bulk loads.
- **Naming:** `snake_case`, plural tables, `<table>_id` FKs, `created_at`/`updated_at`,
  index names `<table>_<cols>_idx`, constraints `<table>_<rule>_chk|_key|_fkey`.
- **Multi-tenancy:** every row carries `user_id`/`tenant_id`, leads composite indexes and unique keys,
  and is protected by **Row-Level Security** (`ENABLE` + `FORCE ROW LEVEL SECURITY`, policy on
  `current_setting('app.user_id')::uuid`). Never trust the app alone for isolation.
- **Soft delete / audit:** prefer `deleted_at timestamptz` + partial unique indexes
  (`WHERE deleted_at IS NULL`); append-only history tables for audit; no triggers with hidden business logic.
- **Don't** use EAV, polymorphic FKs, comma-separated lists, `SELECT *` in code, or `NULL` to mean
  more than "unknown".

## 3. Indexing and query tuning
- **B-tree** default; column order = equality columns first, then range/sort column
  (`(user_id, status, deadline)`). A composite index serves its leading prefix only.
- **Partial** indexes for hot subsets (`WHERE status = 'active'`); **covering** with `INCLUDE`
  to get index-only scans; **expression** indexes for `lower(email)`; **GIN** for `jsonb`/arrays/
  full-text (`tsvector`); **GiST** for ranges/geometry; **BRIN** for huge append-ordered time series;
  `pg_trgm` for `LIKE '%x%'`/fuzzy; `pgvector` for embeddings.
- **Index every FK** you join or cascade on. Drop unused/duplicate indexes (`pg_stat_user_indexes`);
  each index taxes writes.
- **Query rules:** select only needed columns; sargable predicates (no function on the indexed
  column, no leading wildcard); `EXISTS` over `IN (subquery)` for semi-joins; avoid `OFFSET` paging,
  use **keyset pagination** (`WHERE (on_date, id) < ($1, $2) ORDER BY on_date DESC, id DESC LIMIT n`);
  window functions and `FILTER`/`GROUP BY` over app-side loops; set-based `INSERT ... SELECT`/
  `ON CONFLICT DO UPDATE` over row-by-row; `COPY` for bulk load; kill N+1 with joins or `= ANY($1)`.
- **Read plans:** look for Seq Scan on big tables, row-estimate vs actual gaps (run `ANALYZE`,
  raise statistics target, use extended statistics), Sort/Hash spilling to disk (`work_mem`),
  nested loops over large sets. Use `pg_stat_statements` to find the real top queries.
- CTEs are inlined since PG12 (use `MATERIALIZED` deliberately). Keep transactions short.

## 4. Scalability
Order of escalation, stop at the first that suffices: right indexes and queries, then connection
pooling (PgBouncer, transaction mode), then caching, then read replicas (mind replication lag),
then **declarative partitioning** (range by time, or hash by tenant; partition key in PK; automate
creation/detach of old partitions), then archive/rollup tables or materialized views
(`REFRESH ... CONCURRENTLY` needs a unique index), and only last sharding (Citus/app-level).
Also: `fillfactor` + HOT updates for hot rows, autovacuum tuned per table, avoid long transactions and
`idle in transaction`, use `SKIP LOCKED` for queues, advisory locks for coordination.

## 5. Concurrency and correctness
Default `READ COMMITTED`; use `SERIALIZABLE` + retry on `40001` for invariants spanning rows.
Prefer optimistic concurrency (`version` column) or `SELECT ... FOR UPDATE` for read-modify-write.
Make writes idempotent (`ON CONFLICT`). Pick lock order consistently to avoid deadlocks.

## 6. Migrations
Versioned, forward-only, one concern each (Alembic or plain numbered `.sql`). Make them
**online-safe**: add nullable column, backfill in batches, then `SET NOT NULL`
(`ADD CONSTRAINT ... NOT VALID` then `VALIDATE`); `CREATE INDEX CONCURRENTLY`; set `lock_timeout`;
expand then contract for renames/drops (never break the running app version). Never edit applied migrations.

## 7. Python integration (psycopg 3 preferred; asyncpg for async-first)
- **Always parameterised queries** (`cur.execute(sql, params)`), never f-string user values.
  Identifiers via `psycopg.sql.Identifier`. SQL injection is non-negotiable.
- Connection pool (`psycopg_pool.ConnectionPool`), connection per unit of work, explicit
  transaction (`with conn.transaction():`), `statement_timeout` and `application_name` set.
- Follow this repo's architecture: a `PostgresRepository` implementing the same repository
  Protocol as `JsonFileRepository`, in `storage/`; SQL lives in `.sql` files or module constants,
  rows map to frozen dataclasses (`dict_row` / `class_row`), pure logic stays out of it.
  Inject the connection/pool and clock; no globals. `psycopg` is an **optional extra**
  (`pip install .[postgres]`) so core keeps `dependencies = []`.
- Bulk: `cursor.executemany` / `COPY` via `cursor.copy`. Stream large results with server-side cursors.
- Types: `timestamptz` <-> aware `datetime` (UTC), `numeric` <-> `Decimal`, `jsonb` <-> `Jsonb(...)`.

## 8. Testing
Follow `python-unit-testing`. Unit-test the repository against a **fake connection** or the
Protocol; run schema/migration and integration tests against a real throwaway Postgres
(testcontainers or `pg_tmp`), marked `@pytest.mark.integration` and kept out of the 100% unit
coverage gate only if the project config says so. Synthetic data only (`generate_series`);
never user data (see `AGENTS.md`).

## 9. Deliverable checklist
- [ ] Requirements and top queries stated; trade-offs and assumptions explicit.
- [ ] DDL with PK, FK + `ON DELETE`, `NOT NULL`, `CHECK`, `timestamptz`, tenant column + RLS.
- [ ] Every top query has a supporting index and an `EXPLAIN ANALYZE` justification.
- [ ] Migration is online-safe and reversible by a follow-up migration.
- [ ] Python uses parameterised queries, pooled connections, explicit transactions.
- [ ] Tests added, `make check` green, and the shared data-safety requirements in `AGENTS.md` are met.
- [ ] Not a substitute for a DBA review on production capacity or HA/backup design; say so.
