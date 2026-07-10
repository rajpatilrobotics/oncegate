"""Environment-backed application settings."""

from functools import lru_cache

from pydantic import field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Runtime settings for the OnceGate API.

    The application intentionally knows only about the pooled runtime URL. The
    direct migration URL is read exclusively by Alembic.
    """

    database_url: str = "postgresql+psycopg://localhost/oncegate_dev"
    public_base_url: str = "http://127.0.0.1:8000"
    log_level: str = "INFO"

    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        frozen=True,
    )

    @field_validator("database_url", "public_base_url", "log_level")
    @classmethod
    def reject_blank_values(cls, value: str) -> str:
        """Reject settings that would otherwise fail later and less clearly."""

        normalized = value.strip()
        if not normalized:
            raise ValueError("must not be blank")
        return normalized


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return the immutable process settings."""

    return Settings()
