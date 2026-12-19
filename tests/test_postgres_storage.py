"""PostgresRepository against a real, throwaway PostgreSQL (skipped unless one is configured)."""

from __future__ import annotations

import ast
import uuid
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
from datetime import date
from threading import Barrier

import pytest
from sqlalchemy import create_engine, event, text
from sqlalchemy.exc import ProgrammingError
from sqlalchemy.orm import Session, sessionmaker

from lifecoach.audit import AuditEvent
from lifecoach.errors import ConflictError, ValidationFailedError
from lifecoach.models import CheckIn, GoalSource
from lifecoach.storage import (
    PostgresRepository,
    Repository,
    StoreKind,
    StoreRegistry,
    postgres_factory,
)
from lifecoach.storage.base import Attempt, GoalQuery
from lifecoach.storage.postgres import CHECK_INS, GOALS, PostgresAuditSink, PostgresUserDirectory
from pg_support import ROOT, alembic, database_url, throwaway_database
from storage_contract import RepositoryContract, make_goal

pytestmark = pytest.mark.integration


@dataclass(frozen=True)
class Owner:
    user_id: str


@pytest.fixture(scope="module")
def sessions() -> Iterator[sessionmaker[Session]]:
    """Sessions on a migrated database, connected as a superuser on purpose.

    Isolation must come from the repository switching to the non-owner role, not from the
    connection being unprivileged.
    """
    with throwaway_database() as name:
        alembic(name, "upgrade", "head")
        engine = create_engine(database_url(name, "postgresql+psycopg"), pool_size=1)
        yield sessionmaker(bind=engine, expire_on_commit=False)
        engine.dispose()


@pytest.fixture(autouse=True)
def _empty_tables(sessions: sessionmaker[Session]) -> Iterator[None]:
    yield
    with sessions.begin() as session:
        session.execute(text("TRUNCATE users CASCADE"))


def provision_user(sessions: sessionmaker[Session], key: str) -> uuid.UUID:
    user_id = uuid.uuid5(uuid.NAMESPACE_DNS, f"{key}.example.test")
    with sessions.begin() as session:
        session.execute(
            text("INSERT INTO users (id, idp_subject) VALUES (:id, :sub) ON CONFLICT DO NOTHING"),
            {"id": user_id, "sub": f"sub-{key}"},
        )
    return user_id


class TestPostgresRepositoryContract(RepositoryContract):
    store_source = GoalSource.CLOUD

    @pytest.fixture
    def make_repo(self, sessions: sessionmaker[Session]):
        def build(user_key: str, clock=None) -> PostgresRepository:
            user_id = provision_user(sessions, user_key)
            return PostgresRepository(sessions, user_id, **({"clock": clock} if clock else {}))

        return build


def test_floats_and_unicode_survive(sessions: sessionmaker[Session]) -> None:
    repo = PostgresRepository(sessions, provision_user(sessions, "alice"))
    saved = repo.save_goal(make_goal(title="Café ☕", start_value=0.1, target_value=1e9))
    assert repo.list_goals() == [saved]
    assert (saved.start_value, saved.target_value) == (0.1, 1e9)


def test_the_goal_id_is_globally_unique_and_a_clash_reveals_nothing(
    sessions: sessionmaker[Session],
) -> None:
    alice = PostgresRepository(sessions, provision_user(sessions, "alice"))
    bob = PostgresRepository(sessions, provision_user(sessions, "bob"))
    goal = alice.save_goal(make_goal())
    with pytest.raises(ConflictError) as own:
        alice.save_goal(make_goal())
    with pytest.raises(ConflictError) as theirs:
        bob.save_goal(make_goal())
    assert str(own.value) == str(theirs.value)
    assert bob.list_goals() == []
    assert alice.list_goals() == [goal]


def test_two_concurrent_stale_writers_exactly_one_wins(sessions: sessionmaker[Session]) -> None:
    user_id = provision_user(sessions, "alice")
    base = PostgresRepository(sessions, user_id).save_goal(make_goal())
    gate = Barrier(2)

    def write(title: str) -> str:
        gate.wait()
        try:
            PostgresRepository(sessions, user_id).save_goal(replace(base, title=title))
        except ConflictError:
            return "conflict"
        return "saved"

    with ThreadPoolExecutor(2) as pool:
        outcomes = sorted(pool.map(write, ["one", "two"]))
    assert outcomes == ["conflict", "saved"]
    assert len(PostgresRepository(sessions, user_id).list_goals()) == 1


def test_identity_and_role_never_leak_to_the_next_user_of_the_connection(
    sessions: sessionmaker[Session],
) -> None:
    PostgresRepository(sessions, provision_user(sessions, "alice")).list_goals()
    with sessions.begin() as session:
        leaked = session.execute(
            text("SELECT current_setting('app.user_id', true), current_user = session_user")
        ).one()
    assert tuple(leaked) == ("", True)


def test_the_database_itself_hides_rows_even_if_the_repository_filter_were_missing(
    sessions: sessionmaker[Session],
) -> None:
    alice_id = provision_user(sessions, "alice")
    bob_id = provision_user(sessions, "bob")
    PostgresRepository(sessions, alice_id).save_goal(make_goal())
    bob = PostgresRepository(sessions, bob_id)
    with bob._transaction() as session:  # noqa: SLF001 - proving RLS, not the query filter
        assert session.execute(text("SELECT count(*) FROM goals")).scalar_one() == 0
        assert session.execute(text("SELECT current_user")).scalar_one() == "lifecoach_app"


def test_a_non_uuid_owner_is_rejected_by_the_cloud_factory(sessions: sessionmaker[Session]) -> None:
    with pytest.raises(ValidationFailedError):
        postgres_factory(sessions)(Owner("alice"))


def test_the_registry_serves_the_cloud_store_once_it_is_registered(
    sessions: sessionmaker[Session],
) -> None:
    registry = StoreRegistry()
    registry.register(StoreKind.CLOUD, postgres_factory(sessions))
    owner = Owner(str(provision_user(sessions, "alice")))
    repo = registry.get(StoreKind.CLOUD, owner)
    goal = repo.save_goal(make_goal())
    repo.add_check_in(CheckIn(goal.id, date(2026, 1, 2), 1.0))
    again = registry.get(StoreKind.CLOUD, owner)
    assert again.list_goals() == [goal]
    assert len(again.list_check_ins(goal.id)) == 1


@pytest.mark.parametrize(("table", "name"), [(GOALS, "goals"), (CHECK_INS, "check_ins")])
def test_the_table_definitions_match_the_migrated_schema(
    sessions: sessionmaker[Session], table, name: str
) -> None:
    with sessions() as session:
        columns = session.execute(
            text("SELECT column_name FROM information_schema.columns WHERE table_name = :t"),
            {"t": name},
        ).scalars()
        assert {c.name for c in table.columns} == set(columns)


def test_no_query_is_built_from_strings() -> None:
    tree = ast.parse((ROOT / "src/lifecoach/storage/postgres.py").read_text())
    imported = {a.name for n in ast.walk(tree) if isinstance(n, ast.ImportFrom) for a in n.names}
    assert "text" not in imported
    for node in ast.walk(tree):
        if isinstance(node, ast.Call) and getattr(node.func, "attr", "") == "execute":
            assert not isinstance(node.args[0], ast.Constant | ast.JoinedStr | ast.BinOp)


def test_first_login_creates_the_user_and_later_logins_reuse_it(
    sessions: sessionmaker[Session],
) -> None:
    directory = PostgresUserDirectory(sessions)
    first = directory.ensure_user("idp|alice")
    assert directory.ensure_user("idp|alice") == first
    assert directory.ensure_user("idp|bob") != first
    uuid.UUID(first)
    with sessions.begin() as session:
        assert session.execute(text("SELECT count(*) FROM users")).scalar_one() == 2


def test_concurrent_first_logins_agree_on_one_user(sessions: sessionmaker[Session]) -> None:
    directory = PostgresUserDirectory(sessions)
    with ThreadPoolExecutor(8) as pool:
        ids = set(pool.map(directory.ensure_user, ["idp|carol"] * 16))
    assert len(ids) == 1


def test_the_directory_cannot_see_or_touch_other_users(sessions: sessionmaker[Session]) -> None:
    other = provision_user(sessions, "someone-else")
    directory = PostgresUserDirectory(sessions)
    mine = directory.ensure_user("idp|dave")
    assert mine != str(other)
    with sessions.begin() as session:
        session.execute(text("SET LOCAL ROLE lifecoach_app"))
        assert session.execute(text("SELECT count(*) FROM users")).scalar_one() == 0


def test_audit_sink_appends_only_the_callers_metadata(sessions: sessionmaker[Session]) -> None:
    mine = provision_user(sessions, "audit-me")
    other = provision_user(sessions, "audit-other")
    sink = PostgresAuditSink(sessions)
    sink.record(AuditEvent(str(mine), "ping", "ok", "req-1"))
    sink.record(AuditEvent(str(other), "ping", "FORBIDDEN", "req-2"))
    with sessions.begin() as session:
        session.execute(text("SET LOCAL ROLE lifecoach_app"))
        session.execute(text(f"SELECT set_config('app.user_id', '{mine}', true)"))
        rows = session.execute(text("SELECT tool, outcome, request_id FROM audit_log")).all()
        assert [tuple(r) for r in rows] == [("ping", "ok", "req-1")]
        with pytest.raises(ProgrammingError):
            session.execute(text("DELETE FROM audit_log"))


def test_a_failed_idempotent_operation_rolls_back_its_writes_and_the_key(
    sessions: sessionmaker[Session],
) -> None:
    repo = PostgresRepository(sessions, provision_user(sessions, "alice"))

    def failing(unit: Repository, attempt: Attempt) -> dict[str, object]:
        unit.save_goal(make_goal())
        raise ConflictError("boom")

    with pytest.raises(ConflictError):
        repo.run_idempotent("create_goal", "k1", "fp", failing)
    assert repo.list_goals() == []
    with sessions.begin() as session:
        assert session.execute(text("SELECT count(*) FROM idempotency_keys")).scalar_one() == 0


def test_the_key_row_stores_fingerprint_response_and_time(sessions: sessionmaker[Session]) -> None:
    user_id = provision_user(sessions, "alice")
    PostgresRepository(sessions, user_id).run_idempotent(
        "create_goal", "k1", "fp", lambda unit, attempt: {"a": 1}
    )
    with sessions.begin() as session:
        row = session.execute(
            text(
                "SELECT user_id, tool, key, fingerprint, response, created_at IS NOT NULL "
                "FROM idempotency_keys"
            )
        ).one()
    assert tuple(row) == (user_id, "create_goal", "k1", "fp", {"a": 1}, True)


def test_two_concurrent_calls_with_one_key_write_exactly_once(
    sessions: sessionmaker[Session],
) -> None:
    user_id = provision_user(sessions, "alice")
    gate = Barrier(2)

    def operation(unit: Repository, attempt: Attempt) -> dict[str, object]:
        goal = unit.save_goal(make_goal())
        unit.add_check_in(CheckIn(goal.id, date(2026, 1, 2), 1.0, "", "k1"))
        return {"id": goal.id}

    def call(_: int) -> dict[str, object]:
        gate.wait()
        return PostgresRepository(sessions, user_id).run_idempotent(
            "check_in", "k1", "fp", operation
        )

    with ThreadPoolExecutor(2) as pool:
        first, second = pool.map(call, range(2))
    repo = PostgresRepository(sessions, user_id)
    assert first == second
    assert len(repo.list_goals()) == 1
    assert len(repo.list_check_ins()) == 1


def test_the_app_role_cannot_delete_or_read_other_users_keys(
    sessions: sessionmaker[Session],
) -> None:
    alice = PostgresRepository(sessions, provision_user(sessions, "alice"))
    bob_id = provision_user(sessions, "bob")
    alice.run_idempotent("create_goal", "k1", "fp", lambda unit, attempt: {})
    with sessions.begin() as session:
        session.execute(text("SET LOCAL ROLE lifecoach_app"))
        session.execute(text("SELECT set_config('app.user_id', :u, true)"), {"u": str(bob_id)})
        assert session.execute(text("SELECT count(*) FROM idempotency_keys")).scalar_one() == 0
    with sessions.begin() as session:
        session.execute(text("SET LOCAL ROLE lifecoach_app"))
        with pytest.raises(ProgrammingError):
            session.execute(text("DELETE FROM idempotency_keys"))


def test_paging_by_code_point_does_not_depend_on_the_database_collation(
    sessions: sessionmaker[Session],
) -> None:
    repo = PostgresRepository(sessions, provision_user(sessions, "alice"))
    for goal_id in ("a", "B", "_x", "b", "A"):
        repo.save_goal(make_goal(id=goal_id))
    page = repo.query_goals(GoalQuery(limit=10))
    assert [g.id for g in page.items] == sorted(["a", "B", "_x", "b", "A"])


def test_a_page_query_uses_the_c_collated_user_index(sessions: sessionmaker[Session]) -> None:
    user_id = provision_user(sessions, "alice")
    with sessions.begin() as session:
        session.execute(
            text(
                "INSERT INTO goals (id, user_id, domain_key, title, unit, start_value, "
                "target_value, start_date, deadline, updated_at) "
                "SELECT 'g' || lpad(n::text, 6, '0'), :u, 'career', 't', 'u', 0, 1, "
                "'2026-01-01', '2026-06-01', now() FROM generate_series(1, 5000) AS n"
            ),
            {"u": user_id},
        )
        session.execute(text("ANALYZE goals"))
        session.execute(text("SET LOCAL enable_seqscan = off"))
        plan = "\n".join(
            row[0]
            for row in session.execute(
                text(
                    "EXPLAIN SELECT id FROM goals WHERE user_id = :u"
                    ' AND id COLLATE "C" > \'g000010\' ORDER BY id COLLATE "C" LIMIT 11'
                ),
                {"u": user_id},
            )
        )
    assert "goals_user_id_c_idx" in plan, plan
    assert "Sort" not in plan, plan


def _count(sessions: sessionmaker[Session], table: str, user_id: uuid.UUID) -> int:
    # Superuser connection: bypasses Row Level Security, so this sees what is really stored.
    with sessions.begin() as session:
        return session.execute(
            text(f"SELECT count(*) FROM {table} WHERE user_id = :u"),  # noqa: S608 (fixed names)
            {"u": user_id},
        ).scalar_one()


def test_erasure_cascades_to_every_table_and_leaves_other_users_alone(
    sessions: sessionmaker[Session],
) -> None:
    alice_id, bob_id = provision_user(sessions, "alice"), provision_user(sessions, "bob")
    alice, bob = PostgresRepository(sessions, alice_id), PostgresRepository(sessions, bob_id)
    for repo, n in ((alice, 1), (bob, 2)):
        goal = repo.save_goal(make_goal(n))
        repo.add_check_in(CheckIn(goal.id, date(2026, 1, 5), 1.0))
        repo.run_idempotent("create_goal", f"k{n}", "fp", lambda unit, attempt: {"v": 1})
    sink = PostgresAuditSink(sessions)
    sink.record(AuditEvent(str(alice_id), "get_goal", "ok", "r1"))
    sink.record(AuditEvent(str(bob_id), "get_goal", "ok", "r2"))
    with sessions.begin() as session:
        session.execute(
            text("INSERT INTO reminders (user_id, channel, cadence) VALUES (:u, 'pull', '{}')"),
            {"u": alice_id},
        )
    for table in ("goals", "check_ins", "idempotency_keys", "audit_log", "reminders"):
        assert _count(sessions, table, alice_id) == 1, table

    report = alice.delete_all_data()

    assert (report.goals, report.check_ins) == (1, 1)
    for table in ("users", "goals", "check_ins", "idempotency_keys", "audit_log", "reminders"):
        column = "id" if table == "users" else "user_id"
        with sessions.begin() as session:
            left = session.execute(
                text(f"SELECT count(*) FROM {table} WHERE {column} = :u"),  # noqa: S608
                {"u": alice_id},
            ).scalar_one()
        assert left == 0, table
    for table in ("goals", "check_ins", "idempotency_keys", "audit_log"):
        assert _count(sessions, table, bob_id) == 1, table
    assert len(bob.list_goals()) == 1


def test_a_user_can_sign_in_again_after_erasure_with_a_fresh_account(
    sessions: sessionmaker[Session],
) -> None:
    directory = PostgresUserDirectory(sessions)
    first = uuid.UUID(directory.ensure_user("sub-erased"))
    repo = PostgresRepository(sessions, first)
    repo.save_goal(make_goal(1))
    repo.delete_all_data()
    second = uuid.UUID(directory.ensure_user("sub-erased"))
    assert second != first
    assert PostgresRepository(sessions, second).export_data().goals == ()


def test_export_is_one_snapshot_of_goals_and_check_ins(sessions: sessionmaker[Session]) -> None:
    user_id = provision_user(sessions, "alice")
    repo = PostgresRepository(sessions, user_id)
    goal = repo.save_goal(make_goal(1))
    repo.add_check_in(CheckIn(goal.id, date(2026, 1, 5), 3.0, "before"))
    engine = sessions.kw["bind"]
    fired: list[bool] = []

    def commit_a_check_in_after_the_goals_read(conn, cursor, statement, *args):  # type: ignore[no-untyped-def]
        if fired or "FROM goals" not in statement:
            return
        fired.append(True)
        with engine.connect() as other:  # another connection, committed before the next read
            other.execute(
                text(
                    "INSERT INTO check_ins (user_id, goal_id, on_date, value, note) "
                    "VALUES (:u, :g, '2026-01-06', 9, 'during')"
                ),
                {"u": user_id, "g": goal.id},
            )
            other.commit()

    event.listen(engine, "after_cursor_execute", commit_a_check_in_after_the_goals_read)
    try:
        data = repo.export_data()
    finally:
        event.remove(engine, "after_cursor_execute", commit_a_check_in_after_the_goals_read)
    assert fired
    assert data.goals == (goal,)
    assert [c.note for c in data.check_ins] == ["before"]
    assert [c.note for c in repo.export_data().check_ins] == ["before", "during"]
