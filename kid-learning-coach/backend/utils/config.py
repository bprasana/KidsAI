"""Centralised settings loaded from environment variables."""

from __future__ import annotations

from functools import lru_cache
from pathlib import Path

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """All runtime configuration. See `.env.example` for documentation."""

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    env: str = Field(default="dev")
    log_level: str = Field(default="INFO")
    allowed_origins: str = Field(default="http://localhost:5173")

    database_url: str = Field(
        default="postgresql+asyncpg://klc:klc@localhost:5432/klc"
    )
    alembic_database_url: str = Field(
        default="postgresql://klc:klc@localhost:5432/klc"
    )

    jwt_secret: str = Field(default="dev-only-insecure-change-me")
    jwt_algorithm: str = Field(default="HS256")
    jwt_ttl_hours: int = Field(default=24)
    child_link_secret: str = Field(default="dev-only-insecure-change-me-too")

    server_kek_base64: str = Field(default="")

    gemini_api_key: str = Field(default="")
    gemini_model_flash: str = Field(default="gemini-2.5-flash")
    gemini_model_pro: str = Field(default="gemini-2.5-pro")

    smtp_host: str = Field(default="smtp.gmail.com")
    smtp_port: int = Field(default=587)
    smtp_username: str = Field(default="")
    smtp_password: str = Field(default="")
    smtp_from: str = Field(default="")

    data_dir: str = Field(default="./data")
    vault_dir: str = Field(default="./vault")
    audit_log_dir: str = Field(default="./logs/audit")

    default_session_minutes: int = Field(default=30)
    default_grant_days: int = Field(default=30)
    ephemeral_ttl_seconds_buffer: int = Field(default=60)

    run_live_gemini: int = Field(default=0)
    run_live_smtp: int = Field(default=0)

    admin_parent_ids: list[str] = Field(default_factory=list)
    """Comma-separated UUIDs allowed to call /api/admin/*. Empty in dev means
    'allow any authenticated parent' (with a warning log); any non-empty
    value enforces strict allow-listing in every environment."""

    @field_validator("admin_parent_ids", mode="before")
    @classmethod
    def _split_admin_parent_ids(cls, value: object) -> list[str]:
        """Accept ``str`` (comma-separated env value) or already-parsed list."""
        if value is None or value == "":
            return []
        if isinstance(value, str):
            return [v.strip() for v in value.split(",") if v.strip()]
        if isinstance(value, list):
            return [str(v).strip() for v in value if str(v).strip()]
        return []

    @property
    def cors_origins(self) -> list[str]:
        return [o.strip() for o in self.allowed_origins.split(",") if o.strip()]

    @property
    def data_path(self) -> Path:
        return Path(self.data_dir)

    @property
    def vault_path(self) -> Path:
        return Path(self.vault_dir)

    @property
    def is_test(self) -> bool:
        return self.env.lower() == "test"

    @property
    def is_prod(self) -> bool:
        return self.env.lower() == "prod"


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
