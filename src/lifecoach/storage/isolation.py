"""Proof that PostgreSQL isolates users, checked before the cloud store serves anyone.

Row Level Security only protects if the database is configured for it: the app role must not
bypass or own tables, every user-scoped table must have forced RLS and a policy. A migration that
was not run, a superuser login pointed at the wrong role, or a new table added without policies
would otherwise silently leave users able to read each other's rows. :func:`cloud_factory` refuses
to build any repository until :func:`verify_rls_enforced` passes.

The catalog queries are fixed strings with bound parameters; they read no user data.
"""

from __future__ import annotations

from collections.abc import Callable

from sqlalchemy import Row, func, select, text
from sqlalchemy.orm import Session, sessionmaker

from lifecoach.storage.postgres import APP_ROLE, postgres_factory
from lifecoach.storage.postgres_reminders import reminder_factory
from lifecoach.storage.registry import RepositoryFactory, StoreOwner, verified_once
from lifecoach.storage.reminders import ReminderRepository


class RlsNotEnforcedError(RuntimeError):
    """The database would not isolate users; the cloud store must not serve any request.

    A deployment fault, not a client error: it is not a ``CoachError`` so it is never turned into
    a structured tool result, and the message names tables and roles, never user data.
    """


# Catalog reads for verify_rls_enforced; fixed strings with bound parameters only. Every table in
# ``public`` that carries a ``user_id`` column, plus ``users`` itself, must have RLS enabled and
# forced and at least one policy, so a table added later without protection fails the check.
# This is a structural check: it does not judge what a policy allows (a ``USING (true)`` policy
# passes), and tenant tables must follow the ``public.<table>.user_id`` convention to be seen.
# Membership uses 'MEMBER' (direct or indirect, whether or not privileges are inherited), because
# a member can ``SET ROLE`` to the other role.
_ROLE_QUERY = text(
    """
    SELECT r.oid AS role_oid,
           r.rolsuper OR r.rolbypassrls AS privileged,
           EXISTS (SELECT 1 FROM pg_roles o
                   WHERE (o.rolsuper OR o.rolbypassrls) AND o.oid <> r.oid
                     AND pg_has_role(r.oid, o.oid, 'MEMBER')) AS inherits_privileged
    FROM pg_roles r WHERE r.rolname = :role
    """
)
_TABLES_QUERY = text(
    """
    SELECT c.relname, c.relrowsecurity, c.relforcerowsecurity,
           COALESCE(pg_has_role(CAST(:role_oid AS oid), c.relowner, 'MEMBER'), false) AS controls,
           EXISTS (SELECT 1 FROM pg_policy p WHERE p.polrelid = c.oid) AS has_policy
    FROM pg_class c
    WHERE c.relnamespace = 'public'::regnamespace AND c.relkind IN ('r', 'p')
      AND (c.relname = 'users' OR EXISTS (
            SELECT 1 FROM pg_attribute a
            WHERE a.attrelid = c.oid AND a.attname = 'user_id' AND NOT a.attisdropped))
    ORDER BY c.relname
    """
)


def verify_rls_enforced(sessions: sessionmaker[Session], role: str = APP_ROLE) -> None:
    """Raise :class:`RlsNotEnforcedError` unless Row Level Security really isolates users.

    Checks that ``role`` exists, cannot bypass RLS (itself or through a role it belongs to), owns
    no table and is not a member of a table owner, that the connection may switch to it, and that
    every user-scoped table has RLS enabled, forced and a policy.
    Reports every problem at once.
    """
    with sessions.begin() as session:
        flags = session.execute(_ROLE_QUERY, {"role": role}).first()
        role_oid = flags.role_oid if flags is not None else None
        tables = session.execute(_TABLES_QUERY, {"role_oid": role_oid}).all()
    problems = _role_problems(flags, role)
    problems += [problem for table in tables for problem in _table_problems(table, role)]
    if not tables:
        problems.append("no user-scoped tables found (run the migrations)")
    if flags is not None:
        problems += _switch_problems(sessions, role)
    if problems:
        raise RlsNotEnforcedError("; ".join(problems))


def _role_problems(flags: Row[tuple[object, ...]] | None, role: str) -> list[str]:
    if flags is None:
        return [f"role {role} does not exist (run the migrations)"]
    if flags.privileged:
        return [f"role {role} is SUPERUSER or BYPASSRLS"]
    if flags.inherits_privileged:
        return [f"role {role} is a member of a SUPERUSER or BYPASSRLS role"]
    return []


def _table_problems(table: Row[tuple[object, ...]], role: str) -> list[str]:
    problems = []
    if not (table.relrowsecurity and table.relforcerowsecurity):
        problems.append(f"table {table.relname} does not have RLS enabled and forced")
    if not table.has_policy:
        problems.append(f"table {table.relname} has no RLS policy")
    if table.controls:
        problems.append(f"role {role} owns table {table.relname} or is a member of its owner")
    return problems


def _switch_problems(sessions: sessionmaker[Session], role: str) -> list[str]:
    """Whether this connection can drop to ``role`` (what every repository call does)."""
    try:
        with sessions.begin() as session:
            session.execute(select(func.set_config("role", role, True)))
            active = session.execute(text("SELECT current_user")).scalar_one()
    except Exception as error:  # noqa: BLE001 - any failure to switch means no isolation
        return [f"cannot switch to role {role}: {type(error).__name__}"]
    return [] if active == role else [f"switching to role {role} had no effect"]


def cloud_factory(sessions: sessionmaker[Session]) -> RepositoryFactory:
    """The cloud store factory to register in production.

    Like :func:`postgres_factory`, but it first proves (once per process, on first use) that the
    database isolates users, and refuses to serve anyone until it does.
    """
    return verified_once(postgres_factory(sessions), lambda: verify_rls_enforced(sessions))


def cloud_reminder_factory(
    sessions: sessionmaker[Session],
) -> Callable[[StoreOwner], ReminderRepository]:
    """The cloud reminder store, behind the same once-per-process isolation proof as goals."""
    return verified_once(reminder_factory(sessions), lambda: verify_rls_enforced(sessions))
