"""Typed, environment-aware application settings (local / staging / production)."""

from __future__ import annotations

from enum import Enum
from functools import lru_cache
from typing import Literal
from urllib.parse import urlparse

from pydantic import Field, field_validator, model_validator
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

ASYMMETRIC_JWT_ALGORITHMS = frozenset(
    {"RS256", "RS384", "RS512", "PS256", "PS384", "PS512", "ES256", "ES384", "ES512", "EdDSA"}
)
LOOPBACK_HOSTS = frozenset({"localhost", "127.0.0.1", "::1"})

# Only local is wired up for now; staging/production are declared so config is ready for them.
ENABLED_ENVIRONMENTS = frozenset({Environment.LOCAL})


class EnvironmentNotEnabledError(RuntimeError):
    """Raised when an environment that is declared but not yet provisioned is selected."""


class Settings(BaseSettings):
    """Configuration read from process env vars, then ``.env``. Never commit real values."""

    model_config = SettingsConfigDict(env_file=".env", env_prefix="LIFECOACH_", extra="ignore")

    env: Environment = Environment.LOCAL
    debug: bool = False
    log_level: Literal["DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"] = "INFO"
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

    # OAuth 2.1 resource server for the remote /mcp endpoint (docs/adr: we never run the IdP).
    # Issuer, JWKS URL, audience and public URL are configured together or not at all.
    oauth_issuer: str | None = None
    oauth_jwks_url: str | None = None
    oauth_audience: str | None = None
    oauth_resource_url: str | None = None
    oauth_algorithms: list[str] = Field(default_factory=lambda: ["RS256", "ES256"])
    oauth_clock_skew_seconds: int = Field(default=60, ge=0, le=300)
    oauth_jwks_ttl_seconds: int = Field(default=300, ge=30, le=86400)
    oauth_jwks_refetch_cooldown_seconds: int = Field(default=30, ge=1, le=3600)
    # Explicit, local-only escape hatch: serve /mcp without authentication.
    mcp_auth_disabled: bool = False

    # Per-user tool-call budget for the remote endpoint (sliding window, in-process).
    rate_limit_calls: int = Field(default=60, ge=1, le=100000)
    rate_limit_window_seconds: int = Field(default=60, ge=1, le=86400)

    # Push delivery worker (T33). Email needs smtp_host and mail_from; webhooks need the signing
    # secret. A channel that is not configured is simply not delivered (and never claimed).
    smtp_host: str | None = None
    smtp_port: int = Field(default=587, ge=1, le=65535)
    smtp_username: str | None = None
    smtp_password: str | None = Field(default=None, repr=False)
    smtp_starttls: bool = True
    mail_from: str | None = None
    webhook_signing_secret: str | None = Field(default=None, repr=False, min_length=16)
    delivery_batch_size: int = Field(default=50, ge=1, le=100)
    delivery_interval_seconds: float = Field(default=30, ge=1, le=3600)
    delivery_timeout_seconds: float = Field(default=10, ge=1, le=60)

    # Combined local + cloud view (T28, D3). The local server reads the cloud with the user's own
    # token; both are set or neither is. The token comes from the environment only, never a file.
    cloud_url: str | None = None
    cloud_token: str | None = Field(default=None, repr=False)

    @field_validator("log_level", mode="before")
    @classmethod
    def _log_level_any_case(cls, value: object) -> object:
        return value.strip().upper() if isinstance(value, str) else value

    @field_validator("local_user_id")
    @classmethod
    def _safe_local_user_id(cls, value: str) -> str:
        return validate_user_id(value)

    @field_validator("oauth_algorithms")
    @classmethod
    def _asymmetric_algorithms_only(cls, value: list[str]) -> list[str]:
        unsafe = sorted(set(value) - ASYMMETRIC_JWT_ALGORITHMS)
        if unsafe or not value:
            allowed = sorted(ASYMMETRIC_JWT_ALGORITHMS)
            raise ValueError(
                f"oauth_algorithms must be a non-empty subset of {allowed} "
                f"(rejected: {unsafe or 'empty list'})."
            )
        return value

    @model_validator(mode="after")
    def _oauth_is_complete_and_secure(self) -> Settings:
        fields = {
            "oauth_issuer": self.oauth_issuer,
            "oauth_jwks_url": self.oauth_jwks_url,
            "oauth_audience": self.oauth_audience,
            "oauth_resource_url": self.oauth_resource_url,
        }
        given = {name for name, value in fields.items() if value}
        if given and given != set(fields):
            missing = ", ".join(sorted(set(fields) - given))
            raise ValueError(f"OAuth is partly configured; also set: {missing}.")
        for name in ("oauth_issuer", "oauth_jwks_url", "oauth_resource_url"):
            _require_https(name, fields[name])
        if given and self.mcp_auth_disabled:
            raise ValueError("mcp_auth_disabled cannot be combined with OAuth settings.")
        if self.mcp_auth_disabled and self.env is not Environment.LOCAL:
            raise ValueError("mcp_auth_disabled is only allowed in the local environment.")
        if bool(self.smtp_host) != bool(self.mail_from):
            raise ValueError("smtp_host and mail_from must be set together.")
        if bool(self.smtp_username) != bool(self.smtp_password):
            raise ValueError("smtp_username and smtp_password must be set together.")
        if self.smtp_username and not self.smtp_starttls:
            raise ValueError("SMTP credentials are only sent over STARTTLS.")
        return self

    @model_validator(mode="after")
    def _cloud_is_complete_and_secure(self) -> Settings:
        if bool(self.cloud_url) != bool(self.cloud_token):
            raise ValueError("cloud_url and cloud_token must be set together.")
        _require_https("cloud_url", self.cloud_url)
        return self

    @property
    def oauth_configured(self) -> bool:
        """Whether the OAuth resource-server settings are present (validated as a set)."""
        return bool(self.oauth_issuer)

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


def _require_https(name: str, value: str | None) -> None:
    """Reject non-https URLs, except plain http to a loopback host (local development)."""
    if not value:
        return
    parsed = urlparse(value)
    loopback_http = parsed.scheme == "http" and parsed.hostname in LOOPBACK_HOSTS
    if (parsed.scheme != "https" and not loopback_http) or not parsed.hostname:
        raise ValueError(f"{name} must be an https URL (http only for localhost).")


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Process-wide settings (cached); validates the environment is enabled."""
    settings = Settings()
    settings.ensure_enabled()
    return settings
