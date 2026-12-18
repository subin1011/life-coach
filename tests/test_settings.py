import pytest

from lifecoach.settings import (
    Environment,
    EnvironmentNotEnabledError,
    Settings,
    get_settings,
)


def make(**kwargs: object) -> Settings:
    return Settings(_env_file=None, **kwargs)  # type: ignore[call-arg]


def test_defaults_to_local_and_builds_quoted_url() -> None:
    settings = make(db_user="u", db_password="p@ss", db_name="d")
    assert settings.env is Environment.LOCAL
    assert settings.sqlalchemy_url == "postgresql+psycopg://u:p%40ss@127.0.0.1:5432/d"


def test_url_without_password() -> None:
    assert (
        make(db_user="u").sqlalchemy_url == "postgresql+psycopg://u@127.0.0.1:5432/lifecoach_local"
    )


def test_database_url_wins() -> None:
    assert (
        make(database_url="postgresql+psycopg://x/y").sqlalchemy_url == "postgresql+psycopg://x/y"
    )


def test_local_is_enabled() -> None:
    make().ensure_enabled()


@pytest.mark.parametrize("env", ["staging", "production"])
def test_unprovisioned_environments_fail_fast(env: str) -> None:
    with pytest.raises(EnvironmentNotEnabledError, match=env):
        make(env=env).ensure_enabled()


def test_get_settings_is_cached_and_reads_env(monkeypatch: pytest.MonkeyPatch) -> None:
    get_settings.cache_clear()
    monkeypatch.setenv("LIFECOACH_DB_NAME", "from_env")
    assert get_settings() is get_settings()
    assert get_settings().db_name == "from_env"
    get_settings.cache_clear()
    monkeypatch.setenv("LIFECOACH_ENV", "production")
    with pytest.raises(EnvironmentNotEnabledError):
        get_settings()
    get_settings.cache_clear()


def test_local_user_id_defaults_and_is_validated() -> None:
    from lifecoach.errors import ValidationFailedError  # noqa: PLC0415

    assert make().local_user_id == "local"
    with pytest.raises(ValidationFailedError):
        make(local_user_id="../x")
