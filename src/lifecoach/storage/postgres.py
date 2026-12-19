"""PostgreSQL repository: the cloud store behind the :class:`Repository` port.

Every method runs in one transaction that first drops to the non-owner ``lifecoach_app`` role and
sets ``app.user_id`` transaction-locally, so Row Level Security (migration 0002) scopes every
statement to the caller even if the connection was opened as the table owner. Queries are built
with SQLAlchemy Core constructs and bound parameters only, never string assembly.

Milestones are not stored: they are a pure function of the goal (see
``lifecoach.frameworks.breakdown``), so persisting them would add a second source of truth.
"""

from __future__ import annotations

from collections.abc import Callable, Iterator
from contextlib import contextmanager
from dataclasses import replace
from datetime import datetime
from typing import Any
from uuid import UUID

from sqlalchemy import (
    BigInteger,
    Column,
    Date,
    DateTime,
    Double,
    Identity,
    Integer,
    MetaData,
    Row,
    Table,
    Text,
    Uuid,
    delete,
    func,
    insert,
    select,
    update,
)
from sqlalchemy.dialects.postgresql import JSONB
from sqlalchemy.dialects.postgresql import insert as pg_insert
from sqlalchemy.orm import Session, sessionmaker

from lifecoach.audit import AuditEvent
from lifecoach.errors import ConflictError, NotFoundError, ValidationFailedError
from lifecoach.models import CheckIn, Goal, GoalSource, GoalState, GoalStatus
from lifecoach.storage.base import (
    Attempt,
    DataExport,
    DeletionReport,
    GoalPage,
    GoalQuery,
    IdempotentOperation,
    Repository,
    check_version,
    next_version,
    page_of,
    utc_now,
)
from lifecoach.storage.registry import RepositoryFactory, StoreOwner

APP_ROLE = "lifecoach_app"

_metadata = MetaData()

# Mirrors db/schema.sql; tests/test_postgres_storage.py fails when the column names drift apart.
GOALS = Table(
    "goals",
    _metadata,
    Column("id", Text, primary_key=True),
    Column("user_id", Uuid, nullable=False),
    Column("domain_key", Text, nullable=False),
    Column("title", Text, nullable=False),
    Column("unit", Text, nullable=False),
    Column("start_value", Double, nullable=False),
    Column("target_value", Double, nullable=False),
    Column("start_date", Date, nullable=False),
    Column("deadline", Date, nullable=False),
    Column("why", Text, nullable=False),
    Column("status", Text, nullable=False),
    Column("source", Text, nullable=False),
    Column("state", Text, nullable=False),
    Column("schema_version", Integer, nullable=False),
    Column("origin_id", Text),
    Column("updated_at", DateTime(timezone=True), nullable=False),
)

CHECK_INS = Table(
    "check_ins",
    _metadata,
    Column("id", BigInteger, primary_key=True),
    Column("user_id", Uuid, nullable=False),
    Column("goal_id", Text, nullable=False),
    Column("on_date", Date, nullable=False),
    Column("value", Double, nullable=False),
    Column("note", Text, nullable=False),
    Column("idempotency_key", Text),
)

IDEMPOTENCY_KEYS = Table(
    "idempotency_keys",
    _metadata,
    Column("user_id", Uuid, primary_key=True),
    Column("tool", Text, primary_key=True),
    Column("key", Text, primary_key=True),
    Column("fingerprint", Text, nullable=False),
    Column("response", JSONB, nullable=False),
    Column("created_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
)


USERS = Table(
    "users",
    _metadata,
    Column("id", Uuid, primary_key=True, server_default=func.gen_random_uuid()),
    Column("idp_subject", Text, nullable=False, unique=True),
    Column("timezone", Text, nullable=False, server_default="UTC"),
)

AUDIT_LOG = Table(
    "audit_log",
    _metadata,
    Column("id", BigInteger, Identity(always=True), primary_key=True),
    Column("user_id", Uuid, nullable=False),
    Column("tool", Text, nullable=False),
    Column("outcome", Text, nullable=False),
    Column("request_id", Text, nullable=False),
    Column("occurred_at", DateTime(timezone=True), nullable=False, server_default=func.now()),
)


class PostgresAuditSink:
    """Appends metadata-only audit events as the non-owner role (RLS: own rows, insert only)."""

    def __init__(self, sessions: sessionmaker[Session], role: str = APP_ROLE) -> None:
        """Bind to ``sessions``; no connection is opened until the first event."""
        self._sessions = sessions
        self._role = role

    def record(self, event: AuditEvent) -> None:
        """Insert one ``audit_log`` row for ``event.user_id``."""
        with self._sessions.begin() as session:
            session.execute(select(func.set_config("role", self._role, True)))
            session.execute(select(func.set_config("app.user_id", event.user_id, True)))
            session.execute(
                insert(AUDIT_LOG).values(
                    user_id=UUID(event.user_id),
                    tool=event.tool,
                    outcome=event.outcome,
                    request_id=event.request_id,
                )
            )


class PostgresUserDirectory:
    """Finds or creates users by identity-provider subject (first login provisions the row).

    Runs as the non-owner role with ``app.idp_subject`` set transaction-locally, which is the only
    thing Row Level Security lets it see or insert (``users_by_subject_*`` policies), so a bug
    here cannot read or create any other user's row.
    """

    def __init__(self, sessions: sessionmaker[Session], role: str = APP_ROLE) -> None:
        """Bind to ``sessions``; no connection is opened until the first call."""
        self._sessions = sessions
        self._role = role

    def ensure_user(self, subject: str) -> str:
        """The user id (UUID string) of ``subject``, created on first sight; concurrency safe."""
        with self._sessions.begin() as session:
            session.execute(select(func.set_config("role", self._role, True)))
            session.execute(select(func.set_config("app.idp_subject", subject, True)))
            session.execute(
                pg_insert(USERS)
                .values(idp_subject=subject)
                .on_conflict_do_nothing(index_elements=[USERS.c.idp_subject])
            )
            user_id = session.execute(
                select(USERS.c.id).where(USERS.c.idp_subject == subject)
            ).scalar_one()
        return str(user_id)


@contextmanager
def user_transaction(
    sessions: sessionmaker[Session],
    user_id: UUID,
    role: str = APP_ROLE,
    snapshot: bool = False,
) -> Iterator[Session]:
    """One transaction as the non-owner ``role`` with ``app.user_id`` set (both local to it).

    ``snapshot`` runs it at REPEATABLE READ, so every read sees one snapshot.
    """
    with sessions.begin() as session:
        if snapshot:  # must precede the first query of the transaction
            session.connection(execution_options={"isolation_level": "REPEATABLE READ"})
        session.execute(select(func.set_config("role", role, True)))
        session.execute(select(func.set_config("app.user_id", str(user_id), True)))
        yield session


class PostgresRepository(Repository):
    """Goals and check-ins of one user in PostgreSQL, isolated by Row Level Security."""

    def __init__(
        self,
        sessions: sessionmaker[Session],
        user_id: UUID,
        clock: Callable[[], datetime] = utc_now,
        role: str = APP_ROLE,
    ) -> None:
        """Bind to ``sessions`` for ``user_id``.

        ``clock`` stamps version tokens; ``role`` is the non-owner role every transaction
        switches to. No connection is opened until the first call.
        """
        self._sessions = sessions
        self._user_id = user_id
        self._clock = clock
        self._role = role
        self._bound_session: Session | None = None

    def save_goal(self, goal: Goal) -> Goal:
        """Create or update a goal under a row lock; see :meth:`Repository.save_goal`."""
        with self._transaction() as session:
            stored = session.execute(
                select(GOALS.c.updated_at)
                .where(GOALS.c.id == goal.id, GOALS.c.user_id == self._user_id)
                .with_for_update()
            ).scalar_one_or_none()
            check_version(
                goal.id, exists=stored is not None, stored=stored, expected=goal.updated_at
            )
            version = next_version(stored, self._clock())
            values = _goal_values(goal, version)
            if stored is None:
                self._insert_goal(session, goal.id, values)
            else:
                session.execute(
                    update(GOALS)
                    .where(GOALS.c.id == goal.id, GOALS.c.user_id == self._user_id)
                    .values(**values)
                )
        return replace(goal, source=GoalSource.CLOUD, updated_at=version)

    def list_goals(self) -> list[Goal]:
        """All of the user's goals, oldest first (ULID order)."""
        with self._transaction() as session:
            rows = session.execute(
                select(GOALS).where(GOALS.c.user_id == self._user_id).order_by(GOALS.c.id)
            ).all()
        return [_goal_from_row(row) for row in rows]

    def get_goal(self, goal_id: str) -> Goal | None:
        """One goal by primary key (and owner), or ``None``."""
        with self._transaction() as session:
            row = session.execute(
                select(GOALS).where(GOALS.c.id == goal_id, GOALS.c.user_id == self._user_id)
            ).first()
        return None if row is None else _goal_from_row(row)

    def query_goals(self, query: GoalQuery) -> GoalPage:
        """Keyset page: ``WHERE ... AND id > :after ORDER BY id COLLATE "C" LIMIT :limit + 1``.

        ``"C"`` collation is code-point order, the same as the file store's Python sort, and is
        served by ``goals_user_id_c_idx``.
        """
        order = GOALS.c.id.collate("C")
        statement = select(GOALS).where(
            GOALS.c.user_id == self._user_id, GOALS.c.state != GoalState.DRAFT.value
        )
        if not query.include_archived:
            statement = statement.where(GOALS.c.state != GoalState.ARCHIVED.value)
        if query.status is not None:
            statement = statement.where(GOALS.c.status == query.status.value)
        if query.domain is not None:
            statement = statement.where(GOALS.c.domain_key == query.domain)
        if query.after is not None:
            statement = statement.where(order > query.after)
        with self._transaction() as session:
            rows = session.execute(statement.order_by(order).limit(query.limit + 1)).all()
        return page_of([_goal_from_row(row) for row in rows], query.limit)

    def export_data(self) -> DataExport:
        """Goals and check-ins read in one REPEATABLE READ transaction: a single snapshot."""
        with self._transaction(snapshot=True) as session:
            goals = session.execute(
                select(GOALS).where(GOALS.c.user_id == self._user_id).order_by(GOALS.c.id)
            ).all()
            check_ins = session.execute(
                select(CHECK_INS)
                .where(CHECK_INS.c.user_id == self._user_id)
                .order_by(CHECK_INS.c.on_date, CHECK_INS.c.id)
            ).all()
        return DataExport(
            goals=tuple(_goal_from_row(row) for row in goals),
            check_ins=tuple(_check_in_from_row(row) for row in check_ins),
        )

    def delete_all_data(self) -> DeletionReport:
        """Delete the user row; foreign keys cascade to every table that holds their data.

        Runs as ``lifecoach_app``: the ``users_self`` policy and the DELETE grant allow exactly
        this row, and the cascade (which bypasses Row Level Security by design) also clears
        ``audit_log`` and ``idempotency_keys``, which the app role cannot delete directly. The
        counts are read first, in the same transaction. The next sign-in provisions a new, empty
        user for the same identity-provider subject.
        """
        with self._transaction(snapshot=True) as session:
            goals = _count(session, GOALS, self._user_id)
            check_ins = _count(session, CHECK_INS, self._user_id)
            session.execute(delete(USERS).where(USERS.c.id == self._user_id))
        return DeletionReport(goals=goals, check_ins=check_ins)

    def run_idempotent(
        self,
        tool: str,
        key: str,
        fingerprint: str,
        operation: IdempotentOperation,
        ref: str | None = None,
    ) -> dict[str, Any]:
        """Claim the key and run ``operation`` in one transaction, then store the response.

        ``INSERT ... ON CONFLICT DO NOTHING`` on ``(user_id, tool, key)`` makes one of two
        concurrent callers wait for the other; the loser inserts nothing and returns the
        winner's response. A failing operation rolls the claim back with its writes.
        """
        scope = (
            IDEMPOTENCY_KEYS.c.user_id == self._user_id,
            IDEMPOTENCY_KEYS.c.tool == tool,
            IDEMPOTENCY_KEYS.c.key == key,
        )
        with self._transaction() as session:
            claimed = session.execute(
                pg_insert(IDEMPOTENCY_KEYS)
                .values(
                    user_id=self._user_id, tool=tool, key=key, fingerprint=fingerprint, response={}
                )
                .on_conflict_do_nothing(
                    index_elements=[
                        IDEMPOTENCY_KEYS.c.user_id,
                        IDEMPOTENCY_KEYS.c.tool,
                        IDEMPOTENCY_KEYS.c.key,
                    ]
                )
                .returning(IDEMPOTENCY_KEYS.c.key)
            ).first()
            if claimed is None:
                return self._winner_response(session, scope, fingerprint)
            response = operation(self._within(session), Attempt(ref=ref))
            session.execute(update(IDEMPOTENCY_KEYS).where(*scope).values(response=response))
        return response

    def _winner_response(
        self, session: Session, scope: tuple[Any, ...], fingerprint: str
    ) -> dict[str, Any]:
        """The stored response of the call that claimed the key first."""
        row = session.execute(
            select(IDEMPOTENCY_KEYS.c.fingerprint, IDEMPOTENCY_KEYS.c.response).where(*scope)
        ).one()
        if row.fingerprint != fingerprint:
            raise ConflictError("Idempotency key reused with different arguments.")
        stored: dict[str, Any] = row.response
        return stored

    def _within(self, session: Session) -> PostgresRepository:
        """A repository that joins ``session`` instead of opening its own transaction."""
        joined = PostgresRepository(self._sessions, self._user_id, self._clock, self._role)
        joined._bound_session = session  # noqa: SLF001
        return joined

    def add_check_in(self, check_in: CheckIn) -> None:
        """Append a check-in to one of the user's goals."""
        with self._transaction() as session:
            owned = session.execute(
                select(GOALS.c.id).where(
                    GOALS.c.id == check_in.goal_id, GOALS.c.user_id == self._user_id
                )
            ).first()
            if owned is None:
                raise NotFoundError(f"No goal with id '{check_in.goal_id}'")
            session.execute(
                insert(CHECK_INS).values(
                    user_id=self._user_id,
                    goal_id=check_in.goal_id,
                    on_date=check_in.on,
                    value=check_in.value,
                    note=check_in.note,
                    idempotency_key=check_in.idempotency_key,
                )
            )

    def list_check_ins(self, goal_id: str | None = None) -> list[CheckIn]:
        """The user's check-ins by date (then arrival), optionally for one goal."""
        query = select(CHECK_INS).where(CHECK_INS.c.user_id == self._user_id)
        if goal_id is not None:
            query = query.where(CHECK_INS.c.goal_id == goal_id)
        with self._transaction() as session:
            rows = session.execute(query.order_by(CHECK_INS.c.on_date, CHECK_INS.c.id)).all()
        return [_check_in_from_row(row) for row in rows]

    @contextmanager
    def _transaction(self, snapshot: bool = False) -> Iterator[Session]:
        """One transaction scoped to the user: non-owner role and ``app.user_id``, both local.

        A repository joined to a running transaction (see :meth:`run_idempotent`) reuses it.
        ``snapshot`` runs the transaction at REPEATABLE READ so all its reads see one snapshot.
        """
        if self._bound_session is not None:
            yield self._bound_session
            return
        with user_transaction(self._sessions, self._user_id, self._role, snapshot) as session:
            yield session

    def _insert_goal(self, session: Session, goal_id: str, values: dict[str, object]) -> None:
        """Insert, treating a primary-key clash (any user's id) as the same opaque conflict."""
        inserted = session.execute(
            pg_insert(GOALS)
            .values(id=goal_id, user_id=self._user_id, **values)
            .on_conflict_do_nothing(index_elements=[GOALS.c.id])
            .returning(GOALS.c.id)
        ).first()
        if inserted is None:
            raise ConflictError(
                f"Goal '{goal_id}' was changed or already exists; reload and retry."
            )


def _goal_values(goal: Goal, version: datetime) -> dict[str, object]:
    """Column values for a write; the store owns ``source`` and the version token."""
    return {
        "domain_key": goal.domain,
        "title": goal.title,
        "unit": goal.unit,
        "start_value": goal.start_value,
        "target_value": goal.target_value,
        "start_date": goal.start_date,
        "deadline": goal.deadline,
        "why": goal.why,
        "status": goal.status.value,
        "source": GoalSource.CLOUD.value,
        "state": goal.state.value,
        "schema_version": goal.schema_version,
        "origin_id": goal.origin_id,
        "updated_at": version,
    }


def _check_in_from_row(row: Row[tuple[object, ...]]) -> CheckIn:
    return CheckIn(
        goal_id=row.goal_id,
        on=row.on_date,
        value=row.value,
        note=row.note,
        idempotency_key=row.idempotency_key,
    )


def _count(session: Session, table: Table, user_id: UUID) -> int:
    return session.execute(
        select(func.count()).select_from(table).where(table.c.user_id == user_id)
    ).scalar_one()


def _goal_from_row(row: Row[tuple[object, ...]]) -> Goal:
    return Goal(
        id=row.id,
        domain=row.domain_key,
        title=row.title,
        unit=row.unit,
        start_value=row.start_value,
        target_value=row.target_value,
        start_date=row.start_date,
        deadline=row.deadline,
        why=row.why,
        status=GoalStatus(row.status),
        source=GoalSource(row.source),
        state=GoalState(row.state),
        schema_version=row.schema_version,
        origin_id=row.origin_id,
        updated_at=row.updated_at,
    )


def postgres_factory(sessions: sessionmaker[Session]) -> RepositoryFactory:
    """Factory for the cloud store: one :class:`PostgresRepository` per owner.

    Raises :class:`ValidationFailedError` from the factory when the owner id is not a UUID.
    """

    def build(owner: StoreOwner) -> Repository:
        try:
            user_id = UUID(owner.user_id)
        except ValueError:
            raise ValidationFailedError(["The cloud store needs a UUID user id."]) from None
        return PostgresRepository(sessions, user_id)

    return build
