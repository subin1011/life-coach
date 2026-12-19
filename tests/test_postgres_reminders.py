"""PostgresReminderRepository against a real, throwaway PostgreSQL (skipped without one)."""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from dataclasses import dataclass, replace
from datetime import date, datetime, time, timedelta, timezone
from threading import Barrier

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.exc import IntegrityError
from sqlalchemy.orm import Session, sessionmaker

from lifecoach.errors import ConflictError, NotFoundError, ValidationFailedError
from lifecoach.reminders import (
    Cadence,
    Frequency,
    Reminder,
    ReminderChannel,
    mark_sent,
    new_reminder,
)
from lifecoach.storage import PostgresRepository, reminder_factory
from lifecoach.storage.postgres_reminders import REMINDERS, PostgresReminderRepository
from pg_support import alembic, database_url, throwaway_database
from storage_contract import make_goal
from test_postgres_storage import provision_user

pytestmark = pytest.mark.integration

NOW = datetime(2026, 3, 1, 8, 0, tzinfo=timezone.utc)


@dataclass(frozen=True)
class Owner:
    user_id: str


@pytest.fixture(scope="module")
def sessions() -> Iterator[sessionmaker[Session]]:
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


def cadence(tz: str = "Asia/Kolkata") -> Cadence:
    return Cadence(Frequency.WEEKLY, time(9, 0), tz, date(2026, 1, 5), weekdays=(0, 2))


def repo(
    sessions: sessionmaker[Session], key: str = "alice", **kw: object
) -> PostgresReminderRepository:
    return PostgresReminderRepository(sessions, provision_user(sessions, key), **kw)  # type: ignore[arg-type]


def make(goal_id: str | None = None, at: datetime = NOW) -> Reminder:
    return new_reminder(cadence(), ReminderChannel.EMAIL, at, goal_id=goal_id)


def test_create_read_update_delete_round_trip(sessions: sessionmaker[Session]) -> None:
    reminders = repo(sessions)
    saved = reminders.save_reminder(make())
    assert saved.updated_at is not None
    assert saved.created_at is not None
    assert reminders.get_reminder(saved.id) == saved
    assert saved.cadence == cadence()
    changed = reminders.save_reminder(replace(saved, message_template="Time to check in."))
    assert changed.updated_at > saved.updated_at  # type: ignore[operator]
    assert changed.created_at == saved.created_at
    assert reminders.get_reminder(saved.id).message_template == "Time to check in."  # type: ignore[union-attr]
    reminders.delete_reminder(saved.id)
    assert reminders.get_reminder(saved.id) is None
    with pytest.raises(NotFoundError):
        reminders.delete_reminder(saved.id)


def test_stale_and_missing_tokens(sessions: sessionmaker[Session]) -> None:
    reminders = repo(sessions)
    saved = reminders.save_reminder(make())
    reminders.save_reminder(saved)
    with pytest.raises(ConflictError):
        reminders.save_reminder(saved)  # stale
    with pytest.raises(ConflictError):
        reminders.save_reminder(replace(saved, updated_at=None))  # id taken
    with pytest.raises(NotFoundError):
        reminders.save_reminder(replace(make(), updated_at=NOW))  # update of a missing one


def test_two_concurrent_stale_writers_exactly_one_wins(sessions: sessionmaker[Session]) -> None:
    user_id = provision_user(sessions, "alice")
    base = PostgresReminderRepository(sessions, user_id).save_reminder(make())
    gate = Barrier(2)

    def write(text_: str) -> str:
        gate.wait()
        try:
            PostgresReminderRepository(sessions, user_id).save_reminder(
                replace(base, message_template=text_)
            )
        except ConflictError:
            return "conflict"
        return "saved"

    with ThreadPoolExecutor(2) as pool:
        assert sorted(pool.map(write, ["one", "two"])) == ["conflict", "saved"]


def test_a_reminder_may_only_name_the_callers_own_goal(sessions: sessionmaker[Session]) -> None:
    alice_id = provision_user(sessions, "alice")
    goal = PostgresRepository(sessions, alice_id).save_goal(make_goal())
    alice = PostgresReminderRepository(sessions, alice_id)
    bob = repo(sessions, "bob")
    saved = alice.save_reminder(make(goal_id=goal.id))
    assert alice.list_reminders(goal.id) == [saved]
    assert alice.list_reminders("other") == []
    with pytest.raises(NotFoundError):
        bob.save_reminder(make(goal_id=goal.id))
    with pytest.raises(NotFoundError):
        alice.save_reminder(make(goal_id="no-such-goal"))


def test_a_goal_deleted_mid_save_is_not_found(sessions: sessionmaker[Session]) -> None:
    alice_id = provision_user(sessions, "alice")
    goal = PostgresRepository(sessions, alice_id).save_goal(make_goal())
    reminders = PostgresReminderRepository(sessions, alice_id)
    original = reminders._owns_goal  # noqa: SLF001

    def owns_then_vanishes(session: Session, goal_id: str) -> bool:
        owned = original(session, goal_id)
        with sessions.begin() as other:
            other.execute(text("DELETE FROM goals WHERE id = :id"), {"id": goal_id})
        return owned

    reminders._owns_goal = owns_then_vanishes  # type: ignore[method-assign]  # noqa: SLF001
    with pytest.raises(NotFoundError):
        reminders.save_reminder(make(goal_id=goal.id))


def test_deleting_a_goal_removes_its_reminders(sessions: sessionmaker[Session]) -> None:
    alice_id = provision_user(sessions, "alice")
    goal = PostgresRepository(sessions, alice_id).save_goal(make_goal())
    reminders = PostgresReminderRepository(sessions, alice_id)
    kept = reminders.save_reminder(make())
    reminders.save_reminder(make(goal_id=goal.id))
    with sessions.begin() as session:
        session.execute(text("DELETE FROM goals"))
    assert reminders.list_reminders() == [kept]


def test_other_users_cannot_see_change_or_take_a_reminder(sessions: sessionmaker[Session]) -> None:
    alice, bob = repo(sessions, "alice"), repo(sessions, "bob")
    saved = alice.save_reminder(make())
    assert bob.get_reminder(saved.id) is None
    assert bob.list_reminders() == []
    assert bob.list_due(NOW + timedelta(days=30)) == []
    with pytest.raises(NotFoundError):
        bob.delete_reminder(saved.id)
    with pytest.raises(ConflictError) as clash:
        bob.save_reminder(replace(saved, updated_at=None))
    assert "already exists" in str(clash.value)
    assert alice.get_reminder(saved.id) == saved


def test_list_due_is_ordered_limited_and_skips_disabled_and_future(
    sessions: sessionmaker[Session],
) -> None:
    reminders = repo(sessions)
    early = reminders.save_reminder(replace(make(), next_due_at=NOW + timedelta(hours=1)))
    late = reminders.save_reminder(replace(make(), next_due_at=NOW + timedelta(hours=2)))
    reminders.save_reminder(replace(make(), next_due_at=NOW + timedelta(days=9)))
    reminders.save_reminder(replace(make(), enabled=False, next_due_at=None))
    now = NOW + timedelta(hours=3)
    assert reminders.list_due(now) == [early, late]
    assert reminders.list_due(now, limit=1) == [early]
    assert reminders.list_due(NOW) == []
    assert len(reminders.list_reminders()) == 4


def test_list_due_validates_arguments(sessions: sessionmaker[Session]) -> None:
    reminders = repo(sessions)
    for bad in (0, 101):
        with pytest.raises(ValidationFailedError):
            reminders.list_due(NOW, limit=bad)
    with pytest.raises(ValidationFailedError):
        reminders.list_due(datetime(2026, 3, 1))


def test_claim_then_send_lets_only_one_dispatcher_win(sessions: sessionmaker[Session]) -> None:
    reminders = repo(sessions)
    due = reminders.save_reminder(replace(make(), next_due_at=NOW))
    first = reminders.save_reminder(mark_sent(due, NOW))
    with pytest.raises(ConflictError):
        reminders.save_reminder(mark_sent(due, NOW))
    assert first.last_sent_at == NOW
    assert first.next_due_at > NOW  # type: ignore[operator]
    assert reminders.list_due(NOW) == []


def test_bad_ids_are_validation_errors(sessions: sessionmaker[Session]) -> None:
    reminders = repo(sessions)
    with pytest.raises(ValidationFailedError):
        reminders.get_reminder("not-a-uuid")
    with pytest.raises(ValidationFailedError):
        reminders.delete_reminder("not-a-uuid")
    with pytest.raises(ValidationFailedError):
        reminders.save_reminder(replace(make(), id="not-a-uuid"))
    assert reminders.get_reminder(str(uuid.uuid4())) is None


def test_the_factory_builds_a_scoped_repository_and_rejects_bad_owners(
    sessions: sessionmaker[Session],
) -> None:
    build = reminder_factory(sessions)
    user_id = provision_user(sessions, "alice")
    saved = build(Owner(str(user_id))).save_reminder(make())
    assert build(Owner(str(user_id))).get_reminder(saved.id) == saved
    with pytest.raises(ValidationFailedError):
        build(Owner("not-a-uuid"))


def test_the_table_definition_matches_the_migrated_schema(sessions: sessionmaker[Session]) -> None:
    with sessions() as session:
        columns = session.execute(
            text(
                "SELECT column_name FROM information_schema.columns WHERE table_name = 'reminders'"
            )
        ).scalars()
        assert {c.name for c in REMINDERS.columns} == set(columns)


def test_the_due_index_serves_the_due_query(sessions: sessionmaker[Session]) -> None:
    with sessions.begin() as session:
        session.execute(text("SET LOCAL enable_seqscan = off"))
        plan = "\n".join(
            session.execute(
                text(
                    "EXPLAIN SELECT id FROM reminders WHERE enabled AND next_due_at <= now() "
                    "ORDER BY next_due_at LIMIT 10"
                )
            ).scalars()
        )
    assert "reminders_due_idx" in plan


def test_an_unrelated_integrity_error_is_not_reported_as_a_missing_goal(
    sessions: sessionmaker[Session], monkeypatch: pytest.MonkeyPatch
) -> None:
    reminders = repo(sessions)

    def boom(*_args: object) -> Reminder:
        raise IntegrityError("stmt", {}, Exception("some_other_constraint"))

    monkeypatch.setattr(reminders, "_save", boom)
    with pytest.raises(IntegrityError):
        reminders.save_reminder(make())
    with pytest.raises(IntegrityError):
        reminders.save_reminder(make(goal_id="g"))


def test_one_unreadable_cadence_does_not_hide_the_other_reminders(
    sessions: sessionmaker[Session], caplog: pytest.LogCaptureFixture
) -> None:
    reminders = repo(sessions)
    good = reminders.save_reminder(replace(make(), next_due_at=NOW))
    bad = reminders.save_reminder(replace(make(), next_due_at=NOW))
    with sessions.begin() as session:
        session.execute(
            text("UPDATE reminders SET cadence = '{\"v\": 2}' WHERE id = :id"), {"id": bad.id}
        )
    assert reminders.list_due(NOW) == [good]
    assert reminders.list_reminders() == [good]
    assert bad.id in caplog.text
    with pytest.raises(ValidationFailedError):
        reminders.get_reminder(bad.id)


def test_a_non_canonical_id_is_stored_and_returned_canonically(
    sessions: sessionmaker[Session],
) -> None:
    reminders = repo(sessions)
    plain = uuid.uuid4()
    saved = reminders.save_reminder(replace(make(), id=plain.hex))
    assert saved.id == str(plain)
    assert reminders.get_reminder(saved.id) == saved


def test_user_timezone_reads_only_the_callers_row_and_falls_back_to_utc(
    sessions: sessionmaker[Session],
) -> None:
    alice, bob = repo(sessions, "alice"), repo(sessions, "bob")
    assert alice.user_timezone() == "UTC"
    with sessions.begin() as session:
        session.execute(
            text("UPDATE users SET timezone = 'Asia/Kolkata' WHERE idp_subject = 'sub-alice'")
        )
    assert alice.user_timezone() == "Asia/Kolkata"
    assert bob.user_timezone() == "UTC"
    with sessions.begin() as session:
        session.execute(
            text("UPDATE users SET timezone = 'Mars/Base' WHERE idp_subject = 'sub-alice'")
        )
    assert alice.user_timezone() == "UTC"
    missing = PostgresReminderRepository(sessions, uuid.uuid4())
    assert missing.user_timezone() == "UTC"
