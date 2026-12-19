"""PostgresDispatchRepository and the dispatcher role against a real throwaway PostgreSQL."""

from __future__ import annotations

import uuid
from collections.abc import Iterator
from concurrent.futures import ThreadPoolExecutor
from datetime import date, datetime, time, timedelta, timezone
from threading import Barrier

import pytest
from sqlalchemy import create_engine, text
from sqlalchemy.exc import DBAPIError
from sqlalchemy.orm import Session, sessionmaker

from lifecoach.errors import ValidationFailedError
from lifecoach.reminders import Cadence, Frequency, ReminderChannel, new_reminder
from lifecoach.storage import PostgresRepository, verify_rls_enforced
from lifecoach.storage.postgres_dispatch import DISPATCHER_ROLE, PostgresDispatchRepository
from lifecoach.storage.postgres_reminders import PostgresReminderRepository
from pg_support import alembic, database_url, throwaway_database
from storage_contract import make_goal
from test_postgres_storage import provision_user

pytestmark = pytest.mark.integration

START = datetime(2026, 3, 1, 8, 0, tzinfo=timezone.utc)  # a Sunday
LATER = START + timedelta(days=2, hours=3)
EMAIL, WEBHOOK = ReminderChannel.EMAIL, ReminderChannel.WEBHOOK


@pytest.fixture(scope="module")
def sessions() -> Iterator[sessionmaker[Session]]:
    with throwaway_database() as name:
        alembic(name, "upgrade", "head")
        engine = create_engine(database_url(name, "postgresql+psycopg"), pool_size=4)
        yield sessionmaker(bind=engine, expire_on_commit=False)
        engine.dispose()


@pytest.fixture(autouse=True)
def _empty_tables(sessions: sessionmaker[Session]) -> Iterator[None]:
    yield
    with sessions.begin() as session:
        session.execute(text("TRUNCATE users CASCADE"))


def daily() -> Cadence:
    return Cadence(Frequency.DAILY, time(9, 0), "UTC", date(2026, 1, 5))


def add(  # noqa: PLR0913, PLR0917
    sessions: sessionmaker[Session],
    key: str,
    channel: ReminderChannel = EMAIL,
    goal_id: str | None = None,
    email: str | None = "",
    webhook: str | None = "https://hooks.example.test/in",
) -> str:
    user = provision_user(sessions, key)
    email = f"{key}@example.test" if email == "" else email
    with sessions.begin() as session:
        session.execute(
            text("UPDATE users SET email = :e, webhook_url = :w WHERE id = :id"),
            {"e": email, "w": webhook, "id": user},
        )
    saved = PostgresReminderRepository(sessions, user).save_reminder(
        new_reminder(daily(), channel, START, goal_id=goal_id, message_template="Check in now.")
    )
    return saved.id


def dispatcher(
    sessions: sessionmaker[Session], now: datetime = LATER
) -> PostgresDispatchRepository:
    return PostgresDispatchRepository(sessions, clock=lambda: now)


def row(sessions: sessionmaker[Session], reminder_id: str) -> dict[str, object]:
    with sessions.begin() as session:
        found = (
            session.execute(text("SELECT * FROM reminders WHERE id = :id"), {"id": reminder_id})
            .mappings()
            .one()
        )
    return dict(found)


def test_claims_across_users_advance_the_schedule_and_carry_destinations(
    sessions: sessionmaker[Session],
) -> None:
    user = provision_user(sessions, "alice")
    goal = PostgresRepository(sessions, user).save_goal(make_goal())
    first = add(sessions, "alice", EMAIL, goal_id=goal.id)
    second = add(sessions, "bob", WEBHOOK)
    claims = dispatcher(sessions).claim_due([EMAIL, WEBHOOK], 10)
    assert {c.reminder_id for c in claims} == {first, second}
    by_id = {c.reminder_id: c for c in claims}
    assert by_id[first].goal_id == goal.id
    assert by_id[first].email == "alice@example.test"
    assert by_id[second].webhook_url == "https://hooks.example.test/in"
    assert by_id[first].message == "Check in now."
    assert by_id[first].due_at == datetime(2026, 3, 1, 9, 0, tzinfo=timezone.utc)
    assert "example.test" not in repr(by_id[first])
    stored = row(sessions, first)
    assert stored["last_sent_at"] == LATER
    assert stored["next_due_at"] == datetime(2026, 3, 4, 9, 0, tzinfo=timezone.utc)  # no replay
    assert dispatcher(sessions).claim_due([EMAIL, WEBHOOK], 10) == []  # claimed once only


def test_only_requested_channels_and_due_enabled_rows_are_claimed(
    sessions: sessionmaker[Session],
) -> None:
    email = add(sessions, "alice", EMAIL)
    webhook = add(sessions, "bob", WEBHOOK)
    pull = add(sessions, "carol", ReminderChannel.PULL)
    ics = add(sessions, "dave", ReminderChannel.ICS)
    assert [c.reminder_id for c in dispatcher(sessions).claim_due([EMAIL], 10)] == [email]
    assert dispatcher(sessions, START).claim_due([WEBHOOK], 10) == []  # not yet due
    assert dispatcher(sessions).claim_due([], 10) == []
    assert [c.reminder_id for c in dispatcher(sessions).claim_due([WEBHOOK], 10)] == [webhook]
    assert dispatcher(sessions).claim_due([ReminderChannel.PULL, ReminderChannel.ICS], 10) == []
    assert row(sessions, pull)["last_sent_at"] is None
    assert row(sessions, ics)["last_sent_at"] is None


def test_disabled_and_snoozed_rows_are_left_alone(sessions: sessionmaker[Session]) -> None:
    off = add(sessions, "alice")
    snoozed = add(sessions, "bob")
    with sessions.begin() as session:
        session.execute(
            text("UPDATE reminders SET enabled = false, next_due_at = NULL WHERE id = :id"),
            {"id": off},
        )
        session.execute(
            text("UPDATE reminders SET next_due_at = :t WHERE id = :id"),
            {"t": LATER + timedelta(hours=1), "id": snoozed},
        )
    assert dispatcher(sessions).claim_due([EMAIL], 10) == []


def test_limit_is_validated_and_respected(sessions: sessionmaker[Session]) -> None:
    for key in ("a", "b", "c"):
        add(sessions, key)
    for bad in (0, 101):
        with pytest.raises(ValidationFailedError):
            dispatcher(sessions).claim_due([EMAIL], bad)
    assert len(dispatcher(sessions).claim_due([EMAIL], 2)) == 2
    assert len(dispatcher(sessions).claim_due([EMAIL], 2)) == 1


def test_an_occurrence_without_a_destination_is_left_unclaimed_until_one_is_set(
    sessions: sessionmaker[Session],
) -> None:
    no_email = add(sessions, "alice", EMAIL, email=None)
    no_hook = add(sessions, "bob", WEBHOOK, webhook=None)
    good = add(sessions, "carol", EMAIL)
    assert [c.reminder_id for c in dispatcher(sessions).claim_due([EMAIL, WEBHOOK], 1)] == [good]
    assert row(sessions, no_email)["last_sent_at"] is None
    assert row(sessions, no_hook)["last_sent_at"] is None
    with sessions.begin() as session:
        session.execute(
            text("UPDATE users SET email = 'late@example.test' WHERE idp_subject = 'sub-alice'")
        )
    (claim,) = dispatcher(sessions).claim_due([EMAIL, WEBHOOK], 10)
    assert (claim.reminder_id, claim.email) == (no_email, "late@example.test")


def test_an_unreadable_cadence_is_disabled_not_claimed(
    sessions: sessionmaker[Session], caplog: pytest.LogCaptureFixture
) -> None:
    broken = add(sessions, "alice")
    good = add(sessions, "bob")
    with sessions.begin() as session:
        session.execute(
            text("UPDATE reminders SET cadence = '{\"v\": 99}' WHERE id = :id"), {"id": broken}
        )
    claims = dispatcher(sessions).claim_due([EMAIL], 10)
    assert [c.reminder_id for c in claims] == [good]
    stored = row(sessions, broken)
    assert stored["enabled"] is False
    assert stored["next_due_at"] is None
    assert broken in caplog.text


def test_concurrent_dispatchers_never_claim_the_same_reminder(
    sessions: sessionmaker[Session],
) -> None:
    ids = {add(sessions, f"user-{n}") for n in range(12)}
    gate = Barrier(4)

    def claim(_: int) -> list[str]:
        gate.wait()
        return [c.reminder_id for c in dispatcher(sessions).claim_due([EMAIL], 5)]

    with ThreadPoolExecutor(4) as pool:
        batches = list(pool.map(claim, range(4)))
    flat = [reminder for batch in batches for reminder in batch]
    assert len(flat) == len(set(flat))
    assert set(flat) == ids


def run_as_dispatcher(sessions: sessionmaker[Session], statement: str) -> None:
    with sessions.begin() as session:
        session.execute(text(f"SET LOCAL ROLE {DISPATCHER_ROLE}"))
        session.execute(text(statement))


def test_the_role_is_confined(sessions: sessionmaker[Session]) -> None:
    user = provision_user(sessions, "alice")
    PostgresRepository(sessions, user).save_goal(make_goal())
    add(sessions, "alice", EMAIL)
    add(sessions, "bob", ReminderChannel.PULL)
    with sessions.begin() as session:
        session.execute(text(f"SET LOCAL ROLE {DISPATCHER_ROLE}"))
        assert session.execute(text("SELECT count(*) FROM reminders")).scalar_one() == 1
        assert session.execute(text("SELECT count(*) FROM users")).scalar_one() == 1
        assert session.execute(text("SELECT id, email, webhook_url FROM users")).all()
    for statement in (
        "SELECT * FROM goals",
        "SELECT * FROM check_ins",
        "SELECT * FROM audit_log",
        "SELECT idp_subject FROM users",
        "SELECT timezone FROM users",
        "UPDATE reminders SET message_template = 'changed'",
        "UPDATE reminders SET channel = 'pull'",
        "DELETE FROM reminders",
        "UPDATE users SET email = 'x@example.test'",
        f"INSERT INTO reminders (user_id, channel, cadence) VALUES ('{user}', 'email', '{{}}')",
    ):
        with pytest.raises(DBAPIError):
            run_as_dispatcher(sessions, statement)


def test_the_dispatcher_cannot_move_a_reminder_to_a_pull_channel(
    sessions: sessionmaker[Session],
) -> None:
    add(sessions, "alice", EMAIL)
    with sessions.begin() as session:
        session.execute(text(f"SET LOCAL ROLE {DISPATCHER_ROLE}"))
        # channel is not an updatable column, so the scheduling-only grant holds
        with pytest.raises(DBAPIError):
            session.execute(text("UPDATE reminders SET channel = 'ics'"))


def test_the_app_role_still_sees_only_its_own_reminders(sessions: sessionmaker[Session]) -> None:
    mine = add(sessions, "alice")
    add(sessions, "bob")
    user = provision_user(sessions, "alice")
    assert [r.id for r in PostgresReminderRepository(sessions, user).list_reminders()] == [mine]


def test_the_database_passes_the_isolation_check_for_the_dispatcher(
    sessions: sessionmaker[Session],
) -> None:
    verify_rls_enforced(sessions, DISPATCHER_ROLE)


def test_webhook_urls_must_be_https(sessions: sessionmaker[Session]) -> None:
    user = provision_user(sessions, "alice")
    for bad in ("http://hooks.example.test/x", "https://a b", "ftp://x", "https://" + "a" * 2050):
        with pytest.raises(DBAPIError), sessions.begin() as session:
            session.execute(
                text("UPDATE users SET webhook_url = :u WHERE id = :id"), {"u": bad, "id": user}
            )
    assert uuid.UUID(str(user))
