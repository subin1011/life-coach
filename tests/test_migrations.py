"""Migrations 0002 to 0004 against a throwaway PostgreSQL (skipped unless one is configured)."""

from __future__ import annotations

import subprocess
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from datetime import datetime, timezone
from typing import Any

import psycopg
import pytest
from psycopg import errors

from pg_support import ADMIN_URL, ROOT, alembic, database_url, throwaway_database

pytestmark = pytest.mark.integration

USER_TABLES = (
    "users",
    "domains",
    "goals",
    "check_ins",
    "reminders",
    "audit_log",
    "idempotency_keys",
)
A, B = uuid.uuid4(), uuid.uuid4()
BASE = datetime(2026, 1, 1, tzinfo=timezone.utc)

SNAPSHOT_QUERIES = {
    "columns": """
        SELECT table_name, column_name, data_type, is_nullable, column_default, identity_generation
        FROM information_schema.columns
        WHERE table_schema = 'public' AND table_name <> 'alembic_version' ORDER BY 1, 2""",
    "constraints": """
        SELECT conrelid::regclass::text, conname, pg_get_constraintdef(oid) FROM pg_constraint
        WHERE connamespace = 'public'::regnamespace
          AND conrelid::regclass::text <> 'alembic_version' ORDER BY 1, 2""",
    "indexes": """
        SELECT tablename, indexname, indexdef FROM pg_indexes
        WHERE schemaname = 'public' AND tablename <> 'alembic_version' ORDER BY 1, 2""",
    "policies": """
        SELECT tablename, policyname, cmd, roles::text, qual, with_check FROM pg_policies
        WHERE schemaname = 'public' ORDER BY 1, 2""",
    "rls": """
        SELECT relname, relrowsecurity, relforcerowsecurity, relowner::regrole::text FROM pg_class
        WHERE relnamespace = 'public'::regnamespace AND relkind = 'r'
          AND relname <> 'alembic_version' ORDER BY 1""",
    "grants": """
        SELECT table_name, privilege_type FROM information_schema.role_table_grants
        WHERE table_schema = 'public' AND grantee = 'lifecoach_app' ORDER BY 1, 2""",
    "functions": """
        SELECT proname, pg_get_functiondef(oid) FROM pg_proc
        WHERE pronamespace = 'public'::regnamespace ORDER BY 1""",
}


def connect(name: str) -> psycopg.Connection[tuple[Any, ...]]:
    return psycopg.connect(database_url(name, "postgresql"))


def snapshot(name: str) -> dict[str, list[tuple[Any, ...]]]:
    with connect(name) as conn:
        return {key: conn.execute(sql).fetchall() for key, sql in SNAPSHOT_QUERIES.items()}


@pytest.fixture(scope="module")
def migrated() -> Iterator[str]:
    with throwaway_database() as name:
        alembic(name, "upgrade", "head")
        yield name


@pytest.fixture
def db(migrated: str) -> Iterator[psycopg.Connection[tuple[Any, ...]]]:
    """A superuser connection in a transaction that is always rolled back."""
    with connect(migrated) as conn:
        yield conn
        conn.rollback()


def add_user(conn: psycopg.Connection[Any], subject: str) -> uuid.UUID:
    row = conn.execute(
        "INSERT INTO users (idp_subject) VALUES (%s) RETURNING id", (subject,)
    ).fetchone()
    assert row
    return row[0]


def add_goal(
    conn: psycopg.Connection[Any], user: uuid.UUID, goal_id: str, updated_at: datetime = BASE
) -> None:
    conn.execute(
        """INSERT INTO goals (id, user_id, domain_key, title, unit, start_value, target_value,
                              start_date, deadline, updated_at)
           VALUES (%s, %s, 'career', 'synthetic goal', 'units', 0, 10,
                   '2026-01-01', '2026-06-01', %s)""",
        (goal_id, user, updated_at),
    )


@contextmanager
def acting_as(conn: psycopg.Connection[Any], user: uuid.UUID | None) -> Iterator[None]:
    """Behave like the application: the non-owner role with ``app.user_id`` set."""
    conn.execute("SET ROLE lifecoach_app")
    conn.execute("SELECT set_config('app.user_id', %s, false)", (str(user) if user else "",))
    try:
        yield
    finally:
        conn.execute("RESET ROLE")


def count(conn: psycopg.Connection[Any], sql: str, *params: object) -> int:
    row = conn.execute(f"SELECT count(*) FROM ({sql}) AS q", params).fetchone()  # noqa: S608
    assert row
    return int(row[0])


def test_upgrade_downgrade_and_back_on_a_clean_database() -> None:
    with throwaway_database() as name:
        alembic(name, "upgrade", "head")
        alembic(name, "downgrade", "-1")
        alembic(name, "upgrade", "head")


@pytest.mark.parametrize(("revision", "steps"), [("0003", "-1"), ("0002", "-2"), ("0001", "-3")])
def test_downgrade_restores_the_earlier_schema(revision: str, steps: str) -> None:
    with throwaway_database() as earlier, throwaway_database() as roundtrip:
        alembic(earlier, "upgrade", revision)
        alembic(roundtrip, "upgrade", "head")
        alembic(roundtrip, "downgrade", steps)
        assert snapshot(roundtrip) == snapshot(earlier)


def test_schema_sql_matches_the_migrated_schema(migrated: str) -> None:
    with throwaway_database() as from_file:
        with connect(from_file) as conn:
            conn.execute((ROOT / "db" / "schema.sql").read_text())
        assert snapshot(from_file) == snapshot(migrated)


def test_rls_is_enabled_and_forced_and_the_app_role_owns_nothing(migrated: str) -> None:
    with connect(migrated) as conn:
        rows = conn.execute(
            "SELECT relname, relrowsecurity, relforcerowsecurity, relowner::regrole::text "
            "FROM pg_class WHERE relnamespace = 'public'::regnamespace AND relkind = 'r' "
            "AND relname <> 'alembic_version'"
        ).fetchall()
        role = conn.execute(
            "SELECT rolsuper, rolbypassrls, rolcanlogin FROM pg_roles "
            "WHERE rolname = 'lifecoach_app'"
        ).fetchone()
    assert {row[0] for row in rows} == set(USER_TABLES)
    assert all(rls and forced for _, rls, forced, _ in rows)
    assert all(owner != "lifecoach_app" for *_, owner in rows)
    assert role == (False, False, False)


def test_legacy_rows_survive_the_upgrade_and_a_downgrade() -> None:
    with throwaway_database() as name:
        alembic(name, "upgrade", "0001")
        with connect(name) as conn:
            conn.execute("INSERT INTO users (email) VALUES ('a@example.test')")
            conn.commit()
        alembic(name, "upgrade", "head")
        with connect(name) as conn:
            subject, email, tz = conn.execute(
                "SELECT idp_subject, email, timezone FROM users"
            ).fetchone() or ("", "", "")
            assert subject.startswith("legacy:")
            assert (email, tz) == ("a@example.test", "UTC")
            conn.execute("UPDATE users SET email = NULL")
            conn.commit()
        alembic(name, "downgrade", "0001")
        with connect(name) as conn:
            (email,) = conn.execute("SELECT email FROM users").fetchone() or ("",)
            assert email.endswith("@invalid.local")


def test_each_user_sees_only_their_own_rows(db: psycopg.Connection[Any]) -> None:
    alice, bob = add_user(db, "sub-alice"), add_user(db, "sub-bob")
    add_goal(db, alice, "g-alice")
    add_goal(db, bob, "g-bob")
    with acting_as(db, alice):
        assert [r[0] for r in db.execute("SELECT id FROM goals").fetchall()] == ["g-alice"]
        assert count(db, "SELECT 1 FROM users") == 1
        assert db.execute("UPDATE goals SET why = 'x' WHERE id = 'g-bob'").rowcount == 0
        assert db.execute("DELETE FROM goals WHERE id = 'g-bob'").rowcount == 0


def test_no_user_context_reads_nothing_and_writes_nothing(db: psycopg.Connection[Any]) -> None:
    alice = add_user(db, "sub-alice")
    add_goal(db, alice, "g-alice")
    with acting_as(db, None):
        assert count(db, "SELECT 1 FROM goals") == 0
        assert count(db, "SELECT 1 FROM users") == 0
        with pytest.raises(errors.InsufficientPrivilege), db.transaction():
            add_goal(db, alice, "g-sneaky")


def test_cannot_write_rows_owned_by_someone_else(db: psycopg.Connection[Any]) -> None:
    alice, bob = add_user(db, "sub-alice"), add_user(db, "sub-bob")
    add_goal(db, bob, "g-bob")
    with acting_as(db, alice):
        with pytest.raises(errors.InsufficientPrivilege), db.transaction():
            add_goal(db, bob, "g-forged")
        with pytest.raises(errors.InsufficientPrivilege), db.transaction():
            db.execute("UPDATE users SET id = gen_random_uuid()")
        with pytest.raises(errors.ForeignKeyViolation), db.transaction():
            db.execute(
                "INSERT INTO check_ins (user_id, goal_id, on_date, value) "
                "VALUES (%s, 'g-bob', '2026-01-02', 1)",
                (alice,),
            )
        with pytest.raises(errors.ForeignKeyViolation), db.transaction():
            db.execute(
                "INSERT INTO reminders (user_id, goal_id, channel, cadence) "
                "VALUES (%s, 'g-bob', 'pull', '{}')",
                (alice,),
            )


def test_a_user_manages_their_own_check_ins_and_reminders(db: psycopg.Connection[Any]) -> None:
    alice = add_user(db, "sub-alice")
    add_goal(db, alice, "g-alice")
    with acting_as(db, alice):
        db.execute(
            "INSERT INTO check_ins (user_id, goal_id, on_date, value) "
            "VALUES (%s, 'g-alice', '2026-01-02', 1)",
            (alice,),
        )
        db.execute(
            "INSERT INTO reminders (user_id, goal_id, channel, cadence) "
            "VALUES (%s, 'g-alice', 'pull', '{}'), (%s, NULL, 'ics', '{}')",
            (alice, alice),
        )
        assert count(db, "SELECT 1 FROM check_ins") == 1
        assert count(db, "SELECT 1 FROM reminders") == 2
        db.execute("DELETE FROM goals WHERE id = 'g-alice'")
        assert count(db, "SELECT 1 FROM check_ins") == 0  # cascades with the goal
        assert count(db, "SELECT 1 FROM reminders") == 1  # goal-less reminder stays


def test_first_login_provisions_a_user_by_idp_subject(db: psycopg.Connection[Any]) -> None:
    add_user(db, "sub-existing")
    db.execute("SET ROLE lifecoach_app")
    db.execute("SELECT set_config('app.idp_subject', 'sub-new', false)")
    assert count(db, "SELECT 1 FROM users") == 0
    row = db.execute("INSERT INTO users (idp_subject) VALUES ('sub-new') RETURNING id").fetchone()
    assert row
    assert db.execute("SELECT id FROM users").fetchone() == row
    with pytest.raises(errors.InsufficientPrivilege), db.transaction():
        db.execute("INSERT INTO users (idp_subject) VALUES ('sub-other')")


def test_built_in_domains_are_readable_but_only_own_domains_are_writable(
    db: psycopg.Connection[Any],
) -> None:
    alice = add_user(db, "sub-alice")
    db.execute("INSERT INTO domains (user_id, key, name) VALUES (NULL, 'career', 'Career')")
    with acting_as(db, alice):
        assert count(db, "SELECT 1 FROM domains") == 1
        assert db.execute("UPDATE domains SET name = 'x'").rowcount == 0
        with pytest.raises(errors.InsufficientPrivilege), db.transaction():
            db.execute("INSERT INTO domains (user_id, key, name) VALUES (NULL, 'k', 'N')")
        db.execute("INSERT INTO domains (user_id, key, name) VALUES (%s, 'mine', 'Mine')", (alice,))
        assert db.execute("UPDATE domains SET name = 'x' WHERE key = 'mine'").rowcount == 1
        assert db.execute("DELETE FROM domains WHERE key = 'mine'").rowcount == 1


def test_audit_log_is_append_only_for_the_app(db: psycopg.Connection[Any]) -> None:
    alice, bob = add_user(db, "sub-alice"), add_user(db, "sub-bob")
    with acting_as(db, alice):
        db.execute(
            "INSERT INTO audit_log (user_id, tool, outcome, request_id) "
            "VALUES (%s, 'create_goal', 'ok', 'r1')",
            (alice,),
        )
        with pytest.raises(errors.InsufficientPrivilege), db.transaction():
            db.execute("UPDATE audit_log SET outcome = 'error'")
        with pytest.raises(errors.InsufficientPrivilege), db.transaction():
            db.execute("DELETE FROM audit_log")
        with pytest.raises(errors.InsufficientPrivilege), db.transaction():
            db.execute(
                "INSERT INTO audit_log (user_id, tool, outcome, request_id) "
                "VALUES (%s, 't', 'ok', 'r2')",
                (bob,),
            )
        assert count(db, "SELECT 1 FROM audit_log") == 1


@pytest.mark.parametrize(
    "statement",
    [
        "UPDATE goals SET source = 'local'",
        "UPDATE goals SET state = 'bogus'",
        "UPDATE goals SET schema_version = 0",
        "UPDATE goals SET origin_id = ''",
        "UPDATE users SET idp_subject = ''",
        "UPDATE users SET timezone = ''",
        "INSERT INTO reminders (user_id, channel, cadence) SELECT user_id, 'fax', '{}' FROM goals",
        "INSERT INTO reminders (user_id, channel, cadence, message_template) "
        "SELECT user_id, 'pull', '{}', '' FROM goals",
    ],
)
def test_check_constraints_reject_invalid_values(
    db: psycopg.Connection[Any], statement: str
) -> None:
    add_goal(db, add_user(db, "sub-alice"), "g-alice")
    with pytest.raises(errors.CheckViolation), db.transaction():
        db.execute(statement)


def test_list_goals_query_is_served_by_the_user_updated_index(db: psycopg.Connection[Any]) -> None:
    users = [add_user(db, f"sub-{n}") for n in range(20)]
    db.execute(
        """INSERT INTO goals (id, user_id, domain_key, title, unit, start_value, target_value,
                              start_date, deadline, updated_at)
           SELECT 'g' || n, (%s::uuid[])[n %% 20 + 1], 'career', 't', 'u', 0, 1,
                  '2026-01-01', '2026-06-01', %s + n * interval '1 minute'
           FROM generate_series(1, 20000) AS n""",
        (users, BASE),
    )
    db.execute("ANALYZE goals")
    with acting_as(db, users[0]):
        plan = "\n".join(
            row[0]
            for row in db.execute(
                "EXPLAIN SELECT id FROM goals WHERE user_id = %s "
                "ORDER BY updated_at DESC, id DESC LIMIT 20",
                (users[0],),
            ).fetchall()
        )
    assert "goals_user_updated_idx" in plan, plan
    assert "Seq Scan" not in plan, plan
    assert "Sort" not in plan, plan


def test_upgrade_refuses_a_check_in_owned_by_another_user_than_its_goal() -> None:
    with throwaway_database() as name:
        alembic(name, "upgrade", "0001")
        with connect(name) as conn:
            conn.execute(
                "INSERT INTO users (id, email) VALUES (%s, 'a@x.test'), (%s, 'b@x.test')", (A, B)
            )
            conn.execute(
                "INSERT INTO goals (id, user_id, domain_key, title, unit, start_value,"
                " target_value, start_date, deadline)"
                " VALUES ('g', %s, 'c', 't', 'u', 0, 1, '2026-01-01', '2026-02-01')",
                (A,),
            )
            conn.execute(
                "INSERT INTO check_ins (user_id, goal_id, on_date, value)"
                " VALUES (%s, 'g', '2026-01-02', 1)",
                (B,),
            )
            conn.commit()
        with pytest.raises(subprocess.CalledProcessError) as raised:
            alembic(name, "upgrade", "head")
        assert "belong to a different user" in raised.value.stderr


def test_upgrade_refuses_a_preexisting_app_role_that_bypasses_rls() -> None:
    with throwaway_database() as name, psycopg.connect(ADMIN_URL or "", autocommit=True) as admin:
        admin.execute("ALTER ROLE lifecoach_app BYPASSRLS")
        try:
            with pytest.raises(subprocess.CalledProcessError) as raised:
                alembic(name, "upgrade", "head")
            assert "must not be SUPERUSER or BYPASSRLS" in raised.value.stderr
        finally:
            admin.execute("ALTER ROLE lifecoach_app NOBYPASSRLS")


def test_the_table_owner_is_subject_to_forced_rls() -> None:
    with throwaway_database() as name, connect(name) as conn:
        alembic(name, "upgrade", "head")
        conn.execute("CREATE ROLE lc_owner_probe LOGIN")
        conn.execute("ALTER TABLE goals OWNER TO lc_owner_probe")
        conn.commit()
        add_goal(conn, add_user(conn, "sub-alice"), "g-alice")
        conn.execute("SET ROLE lc_owner_probe")
        assert count(conn, "SELECT 1 FROM goals") == 0
        conn.execute("RESET ROLE")
        conn.rollback()
        conn.execute("ALTER TABLE goals OWNER TO CURRENT_USER")
        conn.execute("DROP ROLE lc_owner_probe")
        conn.commit()


def test_a_malformed_user_context_errors_instead_of_leaking(db: psycopg.Connection[Any]) -> None:
    add_goal(db, add_user(db, "sub-alice"), "g-alice")
    db.execute("SET ROLE lifecoach_app")
    db.execute("SELECT set_config('app.user_id', 'not-a-uuid', false)")
    with pytest.raises(errors.InvalidTextRepresentation), db.transaction():
        db.execute("SELECT 1 FROM goals").fetchall()


def test_other_users_reminders_and_audit_rows_are_invisible_and_user_id_is_immutable(
    db: psycopg.Connection[Any],
) -> None:
    alice, bob = add_user(db, "sub-alice"), add_user(db, "sub-bob")
    db.execute(
        "INSERT INTO reminders (user_id, channel, cadence) VALUES (%s, 'pull', '{}')", (bob,)
    )
    db.execute(
        "INSERT INTO audit_log (user_id, tool, outcome, request_id) VALUES (%s, 't', 'ok', 'r')",
        (bob,),
    )
    db.execute(
        "INSERT INTO reminders (user_id, channel, cadence) VALUES (%s, 'pull', '{}')", (alice,)
    )
    with acting_as(db, alice):
        assert count(db, "SELECT 1 FROM reminders") == 1
        assert count(db, "SELECT 1 FROM audit_log") == 0
        with pytest.raises(errors.InsufficientPrivilege), db.transaction():
            db.execute("UPDATE reminders SET user_id = %s", (bob,))


def test_the_app_cannot_rewrite_its_identity_columns(db: psycopg.Connection[Any]) -> None:
    alice = add_user(db, "sub-alice")
    with acting_as(db, alice):
        db.execute("UPDATE users SET timezone = 'Asia/Kolkata'")
        for column in ("idp_subject", "id"):
            with pytest.raises(errors.InsufficientPrivilege), db.transaction():
                db.execute(f"UPDATE users SET {column} = {column}")  # noqa: S608


def test_idempotency_keys_are_owned_per_user_and_cannot_be_deleted(
    db: psycopg.Connection[Any],
) -> None:
    alice, bob = add_user(db, "sub-alice"), add_user(db, "sub-bob")
    insert = (
        "INSERT INTO idempotency_keys (user_id, tool, key, fingerprint, response) "
        "VALUES (%s, 'create_goal', 'k1', 'fp', '{}')"
    )
    with acting_as(db, alice):
        db.execute(insert, (alice,))
        assert (
            db.execute(
                "UPDATE idempotency_keys SET response = '{\"a\": 1}' WHERE key = 'k1'"
            ).rowcount
            == 1
        )
        with pytest.raises(errors.UniqueViolation), db.transaction():
            db.execute(insert, (alice,))
        with pytest.raises(errors.InsufficientPrivilege), db.transaction():
            db.execute(insert, (bob,))
        with pytest.raises(errors.InsufficientPrivilege), db.transaction():
            db.execute("DELETE FROM idempotency_keys")
    with acting_as(db, bob):
        assert count(db, "SELECT 1 FROM idempotency_keys") == 0
        db.execute(insert, (bob,))  # the same key is free for another user
    with acting_as(db, None):
        assert count(db, "SELECT 1 FROM idempotency_keys") == 0


@pytest.mark.parametrize(
    "statement",
    [
        "UPDATE idempotency_keys SET key = ''",
        "UPDATE idempotency_keys SET key = repeat('k', 129)",
        "UPDATE idempotency_keys SET tool = ''",
        "UPDATE idempotency_keys SET fingerprint = ''",
        "UPDATE check_ins SET idempotency_key = ''",
    ],
)
def test_idempotency_check_constraints_reject_invalid_values(
    db: psycopg.Connection[Any], statement: str
) -> None:
    user = add_user(db, "sub-alice")
    add_goal(db, user, "g-alice")
    db.execute(
        "INSERT INTO check_ins (user_id, goal_id, on_date, value) VALUES (%s, 'g-alice', "
        "'2026-01-02', 1)",
        (user,),
    )
    db.execute(
        "INSERT INTO idempotency_keys (user_id, tool, key, fingerprint, response) "
        "VALUES (%s, 'create_goal', 'k1', 'fp', '{}')",
        (user,),
    )
    with pytest.raises(errors.CheckViolation), db.transaction():
        db.execute(statement)


def test_deleting_a_user_deletes_their_idempotency_keys(db: psycopg.Connection[Any]) -> None:
    user = add_user(db, "sub-alice")
    db.execute(
        "INSERT INTO idempotency_keys (user_id, tool, key, fingerprint, response) "
        "VALUES (%s, 'create_goal', 'k1', 'fp', '{}')",
        (user,),
    )
    db.execute("DELETE FROM users WHERE id = %s", (user,))
    assert count(db, "SELECT 1 FROM idempotency_keys") == 0


def test_the_code_point_goal_id_index_exists_and_orders_like_python(
    db: psycopg.Connection[Any],
) -> None:
    user = add_user(db, "sub-alice")
    for goal_id in ("b", "B", "_", "a1b2c3d4"):
        add_goal(db, user, goal_id)
    rows = db.execute(
        'SELECT id FROM goals WHERE user_id = %s ORDER BY id COLLATE "C"', (user,)
    ).fetchall()
    assert [r[0] for r in rows] == sorted(["b", "B", "_", "a1b2c3d4"])
    assert count(db, "SELECT 1 FROM pg_indexes WHERE indexname = 'goals_user_id_c_idx'") == 1
