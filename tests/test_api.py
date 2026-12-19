from collections.abc import Iterator

import pytest
from fastapi.testclient import TestClient
from sqlalchemy import create_engine
from sqlalchemy.orm import Session
from sqlalchemy.pool import StaticPool

from lifecoach.api import create_app
from lifecoach.db import get_session, make_engine, make_session_factory
from lifecoach.settings import Settings, get_settings


def settings() -> Settings:
    return Settings(_env_file=None, debug=True, mcp_auth_disabled=True)  # type: ignore[call-arg]


def test_health_reports_environment() -> None:
    client = TestClient(create_app(settings()))
    assert client.get("/health").json() == {"status": "ok", "environment": "local"}


def test_health_db_uses_session_dependency() -> None:
    engine = create_engine("sqlite://", poolclass=StaticPool)
    factory = make_session_factory(engine)

    def override() -> Iterator[Session]:
        with factory() as session:
            yield session

    app = create_app(settings())
    app.dependency_overrides[get_session] = override
    assert TestClient(app).get("/health/db").json() == {"status": "ok"}


def test_default_settings_and_real_session_dependency(monkeypatch: pytest.MonkeyPatch) -> None:
    get_settings.cache_clear()
    monkeypatch.setenv("LIFECOACH_DATABASE_URL", "sqlite://")
    monkeypatch.setenv("LIFECOACH_MCP_AUTH_DISABLED", "true")
    assert make_engine(get_settings()).dialect.name == "sqlite"
    assert TestClient(create_app()).get("/health/db").json() == {"status": "ok"}
    get_settings.cache_clear()
