"""Typed, environment-aware application settings (local / staging / production)."""

from __future__ import annotations

from enum import Enum
from functools import lru_cache

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict
from sqlalchemy.engine import URL

from lifecoach.storage.base import validate_user_id
from lifecoach.storage.json_files import LOCAL_USER_ID


class Environment(str, Enum):
    """Deployment environments."""

    LOCAL = "local"
    STAGING = "staging"
    PRODUCTION = "production"


DEFAULT_MCP_ALLOWED_HOSTS = ("127.0.0.1:*", "localhost:*", "[::1]:*")
DEFAULT_MCP_ALLOWED_ORIGINS = ("http://127.0.0.1:*", "http://localhost:*", "http://[::1]:*")

# Only local is wired up for now; staging/production are declared so config is ready for them.
ENABLED_ENVIRONMENTS = frozenset({Environment.LOCAL})


class EnvironmentNotEnabledError(RuntimeError):
    """Raised when an environment that is declared but not yet provisioned is selected."""


class Settings(BaseSettings):
    """Configuration read from process env vars, then ``.env``. Never commit real values."""

    model_config = SettingsConfigDict(env_file=".env", env_prefix="LIFECOACH_", extra="ignore")

    env: Environment = Environment.LOCAL
    debug: bool = False
    db_host: str = "127.0.0.1"
    db_port: int = 5432
    db_name: str = "lifecoach_local"
    db_user: str = "lifecoach"
    db_password: str = Field(default="", repr=False)
    database_url: str | None = Field(default=None, repr=False)

    local_user_id: str = LOCAL_USER_ID

    mcp_allowed_hosts: list[str] = Field(default_factory=lambda: list(DEFAULT_MCP_ALLOWED_HOSTS))
    mcp_allowed_origins: list[str] = Field(
        default_factory=lambda: list(DEFAULT_MCP_ALLOWED_ORIGINS)
    )

    @field_validator("local_user_id")
    @classmethod
    def _safe_local_user_id(cls, value: str) -> str:
        return validate_user_id(value)

    @property
    def sqlalchemy_url(self) -> str:
        """SQLAlchemy URL (psycopg 3 driver); ``LIFECOACH_DATABASE_URL`` wins when set."""
        if self.database_url:
            return self.database_url
        url = URL.create(
            "postgresql+psycopg",
            username=self.db_user,
            password=self.db_password or None,
            host=self.db_host,
            port=self.db_port,
            database=self.db_name,
        )
        return url.render_as_string(hide_password=False)

    def ensure_enabled(self) -> None:
        """Fail fast if the selected environment is not provisioned yet."""
        if self.env not in ENABLED_ENVIRONMENTS:
            raise EnvironmentNotEnabledError(
                f"Environment '{self.env.value}' is not enabled yet; only 'local' is available."
            )


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Process-wide settings (cached); validates the environment is enabled."""
    settings = Settings()
    settings.ensure_enabled()
    return settings
