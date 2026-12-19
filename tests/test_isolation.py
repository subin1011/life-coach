"""Cross-user isolation matrix against a real PostgreSQL (skipped unless one is configured).

Three layers, each proving something the others cannot:

* **SQL matrix**: for every table with Row Level Security, every statement kind, as the app role
  with each identity (owner, other user, nobody) *without any WHERE filter*, so only the policies
  can be what keeps users apart.
* **Repository matrix**: the same through ``Principal`` -> ``StoreRegistry`` ->
  ``PostgresRepository``, the only path tools use.
* **Guard**: ``verify_rls_enforced`` refuses a database that would not isolate users.
"""

from __future__ import annotations

import uuid
from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import replace
from datetime import date, timedelta
from typing import Any

import psycopg
import pytest
from psycopg import errors
from sqlalchemy import create_engine
from sqlalchemy.engine import make_url
from sqlalchemy.orm import Session, sessionmaker

from lifecoach.api.app import _cloud_service_factory
from lifecoach.auth.principal import (
    AuthMethod,
    Principal,
    local_principal,
    principal_scope,
    repository_for_principal,
)
from lifecoach.errors import ConflictError, NotFoundError, UnauthenticatedError
from lifecoach.models import CheckIn
from lifecoach.service import GoalSpec
from lifecoach.storage import (
    RlsNotEnforcedError,
    StoreKind,
    StoreRegistry,
    cloud_factory,
    verify_rls_enforced,
)
from pg_support import alembic, database_url, throwaway_database
from storage_contract import make_goal

pytestmark = pytest.mark.integration

ALICE, BOB = uuid.uuid4(), uuid.uuid4()
TABLES = ("users", "domains", "goals", "check_ins", "reminders", "audit_log")
# Tables whose rows carry ``user_id``; ``users`` is keyed by ``id`` and is covered separately.
OWNED = tuple(t for t in TABLES if t != "users")


def seed(conn: psycopg.Connection[Any]) -> None:
    """One of everything for each of Alice and Bob, written as the table owner."""
    for user, subject in ((ALICE, "alice"), (BOB, "bob")):
        conn.execute(
            "INSERT INTO users (id, idp_subject) VALUES (%s, %s)", (user, f"sub-{subject}")
        )
        conn.execute(
            "INSERT INTO domains (user_id, key, name) VALUES (%s, %s, %s)",
            (user, f"d-{subject}", subject),
        )
        conn.execute(
            """INSERT INTO goals (id, user_id, domain_key, title, unit, start_value, target_value,
                                  start_date, deadline)
               VALUES (%s, %s, 'career', 't', 'u', 0, 1, '2026-01-01', '2026-06-01')""",
            (f"g-{subject}", user),
        )
        conn.execute(
            "INSERT INTO check_ins (user_id, goal_id, on_date, value) "
            "VALUES (%s, %s, '2026-01-02', 1)",
            (user, f"g-{subject}"),
        )
        conn.execute(
            "INSERT INTO reminders (user_id, goal_id, channel, cadence) "
            "VALUES (%s, %s, 'pull', '{}')",
            (user, f"g-{subject}"),
        )
        conn.execute(
            "INSERT INTO audit_log (user_id, tool, outcome, request_id) "
            "VALUES (%s, 't', 'ok', 'r')",
            (user,),
        )
    conn.execute("INSERT INTO domains (user_id, key, name) VALUES (NULL, 'built-in', 'Built-in')")


@pytest.fixture(scope="module")
def dbname() -> Iterator[str]:
    with throwaway_database() as name:
        alembic(name, "upgrade", "head")
        yield name


@pytest.fixture
def conn(dbname: str) -> Iterator[psycopg.Connection[Any]]:
    """Superuser connection with seeded data; the whole test is rolled back."""
    with psycopg.connect(database_url(dbname, "postgresql")) as connection:
        seed(connection)
        yield connection
        connection.rollback()


@contextmanager
def acting_as(conn: psycopg.Connection[Any], identity: str | None) -> Iterator[None]:
    """The non-owner role with ``app.user_id`` set to ``identity`` (``None`` = never set)."""
    conn.execute("SET ROLE lifecoach_app")
    if identity is not None:
        conn.execute("SELECT set_config('app.user_id', %s, false)", (identity,))
    try:
        yield
    finally:
        conn.execute("RESET ROLE")
        conn.execute("RESET app.user_id")


def rows(conn: psycopg.Connection[Any], table: str) -> int:
    row = conn.execute(f"SELECT count(*) FROM {table}").fetchone()  # noqa: S608
    assert row
    return int(row[0])


SETS: dict[str, str | None] = {
    "users": "timezone = 'Asia/Kolkata'",
    "domains": "name = 'changed'",
    "goals": "title = 'changed'",
    "check_ins": "note = 'changed'",
    "reminders": "enabled = false",
    "audit_log": None,  # append-only: no UPDATE / DELETE grant at all
}


def owner_column(table: str) -> str:
    return "id" if table == "users" else "user_id"


# ---- SQL matrix ---------------------------------------------------------------------------


@pytest.mark.parametrize("table", TABLES)
@pytest.mark.parametrize(
    ("identity", "known"),
    [(str(ALICE), True), (str(BOB), True), (str(uuid.uuid4()), False), (None, False), ("", False)],
    ids=["alice", "bob", "stranger", "unset", "empty"],
)
def test_select_sees_only_the_callers_own_rows_without_any_filter(
    conn: psycopg.Connection[Any], table: str, identity: str | None, known: bool
) -> None:
    shared = 1 if table == "domains" else 0  # the built-in domain is readable by everyone
    with acting_as(conn, identity):
        assert rows(conn, table) == (1 if known else 0) + shared


@pytest.mark.parametrize("table", TABLES)
def test_a_malformed_identity_fails_closed_instead_of_matching_anything(
    conn: psycopg.Connection[Any], table: str
) -> None:
    with (
        acting_as(conn, "not-a-uuid"),
        pytest.raises(errors.InvalidTextRepresentation),
        conn.transaction(),
    ):
        conn.execute(f"SELECT * FROM {table}")  # noqa: S608


@pytest.mark.parametrize("table", TABLES)
def test_update_and_delete_touch_only_the_callers_rows(
    conn: psycopg.Connection[Any], table: str
) -> None:
    with acting_as(conn, str(ALICE)):
        if SETS[table] is None:
            for statement in (f"UPDATE {table} SET tool = 'x'", f"DELETE FROM {table}"):  # noqa: S608
                with pytest.raises(errors.InsufficientPrivilege), conn.transaction():
                    conn.execute(statement)
            return
        assert conn.execute(f"UPDATE {table} SET {SETS[table]}").rowcount == 1  # noqa: S608
        assert conn.execute(f"DELETE FROM {table}").rowcount == 1  # noqa: S608
    # Bob's data is untouched (checked as the owner of the tables).
    survivors = conn.execute(
        f"SELECT count(*) FROM {table} WHERE {owner_column(table)} = %s",
        (BOB,),  # noqa: S608
    ).fetchone()
    assert survivors == (1,)


@pytest.mark.parametrize("table", [t for t in OWNED if t != "audit_log"])  # audit_log: append-only
@pytest.mark.parametrize("identity", [str(BOB), None, ""], ids=["other-user", "unset", "empty"])
def test_nobody_can_update_or_delete_a_row_they_do_not_own(
    conn: psycopg.Connection[Any], table: str, identity: str | None
) -> None:
    with acting_as(conn, identity):
        target = f"WHERE {owner_column(table)} = '{ALICE}'"
        assert conn.execute(f"UPDATE {table} SET {SETS[table]} {target}").rowcount == 0  # noqa: S608
        assert conn.execute(f"DELETE FROM {table} {target}").rowcount == 0  # noqa: S608
    assert conn.execute(
        f"SELECT count(*) FROM {table} WHERE {owner_column(table)} = %s",
        (ALICE,),  # noqa: S608
    ).fetchone() == (1,)


INSERTS: dict[str, Callable[[uuid.UUID], tuple[str, tuple[object, ...]]]] = {
    "domains": lambda u: ("INSERT INTO domains (user_id, key, name) VALUES (%s, 'k', 'n')", (u,)),
    "goals": lambda u: (
        """INSERT INTO goals (id, user_id, domain_key, title, unit, start_value, target_value,
                              start_date, deadline)
           VALUES ('g-new', %s, 'career', 't', 'u', 0, 1, '2026-01-01', '2026-06-01')""",
        (u,),
    ),
    "check_ins": lambda u: (
        "INSERT INTO check_ins (user_id, goal_id, on_date, value) "
        "VALUES (%s, 'g-alice', '2026-01-03', 1)",
        (u,),
    ),
    "reminders": lambda u: (
        "INSERT INTO reminders (user_id, channel, cadence) VALUES (%s, 'pull', '{}')",
        (u,),
    ),
    "audit_log": lambda u: (
        "INSERT INTO audit_log (user_id, tool, outcome, request_id) VALUES (%s, 't', 'ok', 'r')",
        (u,),
    ),
}


@pytest.mark.parametrize("table", INSERTS)
def test_a_user_can_insert_for_themselves_but_never_as_someone_else(
    conn: psycopg.Connection[Any], table: str
) -> None:
    sql, params = INSERTS[table](ALICE)
    with acting_as(conn, str(ALICE)):
        assert conn.execute(sql, params).rowcount == 1
        forged_sql, forged = INSERTS[table](BOB)
        with (
            pytest.raises((errors.InsufficientPrivilege, errors.ForeignKeyViolation)),
            conn.transaction(),
        ):
            conn.execute(forged_sql, forged)
    with acting_as(conn, None), pytest.raises(errors.InsufficientPrivilege), conn.transaction():
        conn.execute(sql, params)


@pytest.mark.parametrize("table", ["goals", "check_ins", "reminders", "domains"])
def test_a_row_cannot_be_handed_to_another_user_by_updating_user_id(
    conn: psycopg.Connection[Any], table: str
) -> None:
    with (
        acting_as(conn, str(ALICE)),
        pytest.raises(errors.InsufficientPrivilege),
        conn.transaction(),
    ):
        conn.execute(f"UPDATE {table} SET user_id = %s", (BOB,))  # noqa: S608


def test_a_check_in_cannot_point_at_another_users_goal(conn: psycopg.Connection[Any]) -> None:
    with acting_as(conn, str(ALICE)), pytest.raises(errors.ForeignKeyViolation), conn.transaction():
        conn.execute(
            "INSERT INTO check_ins (user_id, goal_id, on_date, value) "
            "VALUES (%s, 'g-bob', '2026-01-03', 1)",
            (ALICE,),
        )


def test_a_user_cannot_rewrite_their_own_identity_columns(conn: psycopg.Connection[Any]) -> None:
    with acting_as(conn, str(ALICE)):
        for column, value in (("id", str(uuid.uuid4())), ("idp_subject", "sub-bob")):
            with pytest.raises(errors.InsufficientPrivilege), conn.transaction():
                conn.execute(f"UPDATE users SET {column} = %s", (value,))  # noqa: S608


def test_built_in_domains_are_shared_read_only(conn: psycopg.Connection[Any]) -> None:
    with acting_as(conn, str(ALICE)):
        assert rows(conn, "domains") == 2  # her own plus the built-in
        assert conn.execute("UPDATE domains SET name = 'x' WHERE user_id IS NULL").rowcount == 0
        assert conn.execute("DELETE FROM domains WHERE user_id IS NULL").rowcount == 0
    with acting_as(conn, None):
        assert rows(conn, "domains") == 1  # no identity: only the shared built-ins


def test_a_least_privilege_login_cannot_escape_rls_through_the_app_role(dbname: str) -> None:
    """The recommended production setup: a plain login that is only a member of the app role."""
    with psycopg.connect(database_url(dbname, "postgresql"), autocommit=True) as admin:
        admin.execute("CREATE ROLE lc_login LOGIN PASSWORD 'pw' NOSUPERUSER NOBYPASSRLS")
        admin.execute("GRANT lifecoach_app TO lc_login")
        admin.execute("CREATE ROLE lc_target NOLOGIN")
        try:
            url = make_url(database_url(dbname, "postgresql")).set(
                username="lc_login", password="pw"
            )
            with psycopg.connect(url.render_as_string(False)) as login:
                # Even before switching role (it inherits the app role) RLS applies: no identity,
                # no rows.
                assert login.execute("SELECT count(*) FROM goals").fetchone() == (0,)
                login.execute("SET ROLE lifecoach_app")
                login.execute("SELECT set_config('app.user_id', %s, false)", (str(ALICE),))
                for statement in (
                    "SET ROLE lc_target",
                    "ALTER TABLE goals DISABLE ROW LEVEL SECURITY",
                    "CREATE POLICY p ON goals USING (true)",
                    "TRUNCATE goals",
                    "ALTER ROLE lifecoach_app BYPASSRLS",
                ):
                    with pytest.raises(errors.InsufficientPrivilege), login.transaction():
                        login.execute(statement)
        finally:
            admin.execute("DROP OWNED BY lc_login")
            admin.execute("DROP ROLE lc_login, lc_target")


# ---- Repository matrix (Principal -> registry -> repository) -------------------------------


@pytest.fixture(scope="module")
def sessions(dbname: str) -> Iterator[sessionmaker[Session]]:
    """Sessions connected as a superuser on purpose: isolation must not rely on a weak login."""
    engine = create_engine(database_url(dbname, "postgresql+psycopg"), pool_size=1, max_overflow=0)
    yield sessionmaker(bind=engine, expire_on_commit=False)
    engine.dispose()


@pytest.fixture(autouse=True)
def _empty_tables(dbname: str) -> Iterator[None]:
    yield
    with psycopg.connect(database_url(dbname, "postgresql"), autocommit=True) as admin:
        admin.execute("TRUNCATE users CASCADE")


@pytest.fixture
def stores(sessions: sessionmaker[Session]) -> StoreRegistry:
    return StoreRegistry({StoreKind.CLOUD: cloud_factory(sessions)})


@pytest.fixture
def principals(dbname: str) -> tuple[Principal, Principal]:
    with psycopg.connect(database_url(dbname, "postgresql"), autocommit=True) as admin:
        for user, subject in ((ALICE, "alice"), (BOB, "bob")):
            admin.execute(
                "INSERT INTO users (id, idp_subject) VALUES (%s, %s)", (user, f"sub-{subject}")
            )
    return (
        Principal(str(ALICE), frozenset(), AuthMethod.TOKEN),
        Principal(str(BOB), frozenset(), AuthMethod.TOKEN),
    )


def test_two_principals_share_one_connection_and_never_see_each_others_data(
    stores: StoreRegistry, principals: tuple[Principal, Principal]
) -> None:
    alice, bob = principals
    for round_ in range(5):  # one pooled connection, alternating identities
        for principal, n in ((alice, 100), (bob, 200)):
            with principal_scope(principal):
                repo = repository_for_principal(stores, StoreKind.CLOUD)
                goal = repo.save_goal(make_goal(n + round_))
                repo.add_check_in(CheckIn(goal.id, date(2026, 1, 2), float(round_)))
    for principal, n in ((alice, 100), (bob, 200)):
        with principal_scope(principal):
            repo = repository_for_principal(stores, StoreKind.CLOUD)
            assert [g.title for g in repo.list_goals()] == [
                f"Synthetic goal {n + i}" for i in range(5)
            ]
            assert len(repo.list_check_ins()) == 5


def test_another_users_goal_cannot_be_read_updated_or_checked_in_to(
    stores: StoreRegistry, principals: tuple[Principal, Principal]
) -> None:
    alice, bob = principals
    with principal_scope(alice):
        mine = repository_for_principal(stores, StoreKind.CLOUD).save_goal(make_goal())
    with principal_scope(bob):
        repo = repository_for_principal(stores, StoreKind.CLOUD)
        assert repo.list_goals() == []
        with pytest.raises(NotFoundError):  # an update of an id they cannot see: as if absent
            repo.save_goal(replace(mine, title="hijacked"))
        with pytest.raises(ConflictError):  # a create with a taken id: same as a clash of their own
            repo.save_goal(replace(mine, updated_at=None))
        with pytest.raises(NotFoundError):
            repo.add_check_in(CheckIn(mine.id, date(2026, 1, 2), 1.0))
        assert repo.list_check_ins(mine.id) == []
    with principal_scope(alice):
        repo = repository_for_principal(stores, StoreKind.CLOUD)
        assert repo.list_goals() == [mine]
        assert repo.list_check_ins() == []


def test_a_user_without_a_row_sees_nothing(stores: StoreRegistry) -> None:
    ghost = Principal(str(uuid.uuid4()), frozenset(), AuthMethod.TOKEN)
    with principal_scope(ghost):
        repo = repository_for_principal(stores, StoreKind.CLOUD)
        assert repo.list_goals() == []
        assert repo.list_check_ins() == []


def test_no_principal_means_no_repository(stores: StoreRegistry) -> None:
    with pytest.raises(UnauthenticatedError):
        repository_for_principal(stores, StoreKind.CLOUD)


def test_the_cloud_store_refuses_a_local_principal_with_a_non_uuid_id(
    stores: StoreRegistry,
) -> None:
    with principal_scope(local_principal()), pytest.raises(Exception, match="UUID"):
        repository_for_principal(stores, StoreKind.CLOUD)


# ---- Guard: verify_rls_enforced ------------------------------------------------------------


@contextmanager
def altered(dbname: str, apply: str, revert: str) -> Iterator[None]:
    with psycopg.connect(database_url(dbname, "postgresql"), autocommit=True) as admin:
        admin.execute(apply)
        try:
            yield
        finally:
            admin.execute(revert)


def test_the_guard_passes_on_a_migrated_database(sessions: sessionmaker[Session]) -> None:
    verify_rls_enforced(sessions)


@pytest.mark.parametrize(
    ("apply", "revert", "expected"),
    [
        (
            "ALTER TABLE goals NO FORCE ROW LEVEL SECURITY",
            "ALTER TABLE goals FORCE ROW LEVEL SECURITY",
            "table goals does not have RLS enabled and forced",
        ),
        (
            "ALTER TABLE check_ins DISABLE ROW LEVEL SECURITY",
            "ALTER TABLE check_ins ENABLE ROW LEVEL SECURITY",
            "table check_ins does not have RLS enabled and forced",
        ),
        (
            "ALTER ROLE lifecoach_app BYPASSRLS",
            "ALTER ROLE lifecoach_app NOBYPASSRLS",
            "SUPERUSER or BYPASSRLS",
        ),
        (
            "DROP POLICY reminders_owner ON reminders; "
            "DROP POLICY reminders_dispatch_select ON reminders; "
            "DROP POLICY reminders_dispatch_update ON reminders",
            "CREATE POLICY reminders_owner ON reminders USING (user_id = app_user_id()) "
            "WITH CHECK (user_id = app_user_id()); "
            "CREATE POLICY reminders_dispatch_select ON reminders FOR SELECT "
            "TO lifecoach_dispatcher USING (channel IN ('email', 'webhook')); "
            "CREATE POLICY reminders_dispatch_update ON reminders FOR UPDATE "
            "TO lifecoach_dispatcher USING (enabled AND next_due_at IS NOT NULL "
            "AND channel IN ('email', 'webhook')) WITH CHECK (channel IN ('email', 'webhook'))",
            "table reminders has no RLS policy",
        ),
        (
            "ALTER TABLE reminders OWNER TO lifecoach_app",
            "ALTER TABLE reminders OWNER TO CURRENT_USER",
            "role lifecoach_app owns table reminders",
        ),
        (
            "CREATE ROLE lc_boss NOLOGIN BYPASSRLS; GRANT lc_boss TO lifecoach_app",
            "REVOKE lc_boss FROM lifecoach_app; DROP ROLE lc_boss",
            "is a member of a SUPERUSER or BYPASSRLS role",
        ),
        (
            "CREATE ROLE lc_owner NOLOGIN; ALTER TABLE reminders OWNER TO lc_owner; "
            "GRANT lc_owner TO lifecoach_app",
            "ALTER TABLE reminders OWNER TO CURRENT_USER; "
            "REVOKE lc_owner FROM lifecoach_app; DROP ROLE lc_owner",
            "owns table reminders or is a member of its owner",
        ),
        (
            "CREATE TABLE notes (id int, user_id uuid)",
            "DROP TABLE notes",
            "table notes does not have RLS enabled and forced; table notes has no RLS policy",
        ),
    ],
    ids=[
        "not-forced",
        "disabled",
        "bypassrls",
        "no-policy",
        "app-owns-table",
        "member-of-privileged",
        "member-of-owner",
        "new-table",
    ],
)
def test_the_guard_refuses_a_database_that_would_not_isolate_users(
    dbname: str, sessions: sessionmaker[Session], apply: str, revert: str, expected: str
) -> None:
    with altered(dbname, apply, revert), pytest.raises(RlsNotEnforcedError, match=expected):
        verify_rls_enforced(sessions)
    verify_rls_enforced(sessions)  # and recovers once fixed


def test_the_guard_reports_a_missing_role_and_an_unmigrated_database() -> None:
    with throwaway_database() as empty:
        engine = create_engine(database_url(empty, "postgresql+psycopg"))
        try:
            with pytest.raises(RlsNotEnforcedError) as raised:
                verify_rls_enforced(sessionmaker(bind=engine), role="lifecoach_missing")
        finally:
            engine.dispose()
    assert "does not exist" in str(raised.value)
    assert "no user-scoped tables" in str(raised.value)


def test_the_guard_refuses_a_connection_that_cannot_become_the_app_role(dbname: str) -> None:
    with psycopg.connect(database_url(dbname, "postgresql"), autocommit=True) as admin:
        admin.execute("CREATE ROLE lc_weak LOGIN PASSWORD 'pw'")
        try:
            url = make_url(database_url(dbname, "postgresql+psycopg")).set(
                username="lc_weak", password="pw"
            )
            engine = create_engine(url)
            with pytest.raises(RlsNotEnforcedError, match="cannot switch to role lifecoach_app"):
                verify_rls_enforced(sessionmaker(bind=engine))
            engine.dispose()
        finally:
            admin.execute("DROP ROLE lc_weak")


def test_the_cloud_factory_serves_nobody_until_the_database_isolates_users(
    dbname: str, sessions: sessionmaker[Session], principals: tuple[Principal, Principal]
) -> None:
    registry = StoreRegistry({StoreKind.CLOUD: cloud_factory(sessions)})
    with (
        altered(
            dbname, "ALTER ROLE lifecoach_app BYPASSRLS", "ALTER ROLE lifecoach_app NOBYPASSRLS"
        ),
        principal_scope(principals[0]),
        pytest.raises(RlsNotEnforcedError),
    ):
        repository_for_principal(registry, StoreKind.CLOUD)
    with principal_scope(principals[0]):
        assert repository_for_principal(registry, StoreKind.CLOUD).list_goals() == []


def test_the_servers_own_service_wiring_keeps_two_users_apart(
    sessions: sessionmaker[Session], principals: tuple[Principal, Principal]
) -> None:
    """The exact factory the HTTP server hands its goal tools, called per request."""
    build = _cloud_service_factory(sessions)
    deadline = date.today() + timedelta(days=60)
    created = {}
    for principal, title in zip(principals, ("Alice goal", "Bob goal"), strict=True):
        with principal_scope(principal):
            created[title] = build().add_goal(
                GoalSpec("career", title, "units", 10, deadline, 0, "Because it matters")
            )
    for principal, title, other in (
        (principals[0], "Alice goal", "Bob goal"),
        (principals[1], "Bob goal", "Alice goal"),
    ):
        with principal_scope(principal):
            service = build()
            assert [g.title for g in service.list_goals().items] == [title]
            with pytest.raises(NotFoundError):
                service.get_goal(created[other].id)
