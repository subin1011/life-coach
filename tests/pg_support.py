"""Shared helpers for tests that need a throwaway PostgreSQL (``LIFECOACH_TEST_DATABASE_URL``)."""

from __future__ import annotations

import os
import subprocess
import sys
import uuid
from collections.abc import Iterator
from contextlib import contextmanager
from pathlib import Path

import psycopg
import pytest
from sqlalchemy.engine import make_url

ROOT = Path(__file__).resolve().parents[1]
ADMIN_URL = os.environ.get("LIFECOACH_TEST_DATABASE_URL")


def database_url(name: str, driver: str) -> str:
    assert ADMIN_URL
    return make_url(ADMIN_URL).set(drivername=driver, database=name).render_as_string(False)


@contextmanager
def throwaway_database() -> Iterator[str]:
    """Create an empty database, yield its name, and drop it afterwards."""
    if ADMIN_URL is None:
        pytest.skip("LIFECOACH_TEST_DATABASE_URL is not set; no throwaway PostgreSQL available")
    name = f"lc_test_{uuid.uuid4().hex[:12]}"
    with psycopg.connect(ADMIN_URL, autocommit=True) as admin:
        admin.execute(f'CREATE DATABASE "{name}"')
        try:
            yield name
        finally:
            admin.execute(f'DROP DATABASE "{name}" WITH (FORCE)')


def alembic(name: str, *args: str) -> None:
    """Run alembic against database ``name`` in a subprocess (env.py reads the URL from env)."""
    env = {**os.environ, "LIFECOACH_DATABASE_URL": database_url(name, "postgresql+psycopg")}
    subprocess.run(
        [sys.executable, "-m", "alembic", *args],
        cwd=ROOT,
        env=env,
        check=True,
        capture_output=True,
        text=True,
    )
