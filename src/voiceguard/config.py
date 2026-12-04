"""Application configuration management using Pydantic settings."""

from functools import lru_cache
from typing import Literal

from pydantic import Field
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    """Runtime settings loaded from environment variables or .env file."""

    model_config = SettingsConfigDict(
        env_prefix="VOICEGUARD_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
    )

    app_name: str = "VoiceGuard"
    app_version: str = "0.1.0"
    env: str = "development"
    log_level: str = "INFO"

    database_url: str = Field(
        default="postgresql+psycopg://voiceguard:voiceguard@localhost:5432/voiceguard"
    )
    db_pool_size: int = Field(default=20, ge=1, le=200)
    db_max_overflow: int = Field(default=20, ge=0, le=200)
    db_pool_timeout: int = Field(default=30, ge=1, le=300)
    db_echo: bool = False

    fail_closed: bool = True
    default_policy_name: str = "voiceguard-core"
    default_policy_version: str = "v1.0.0"
    max_event_retries: int = Field(default=3, ge=0, le=20)
    max_clock_skew_seconds: int = Field(default=300, ge=0, le=86400)
    gap_timeout_seconds: int = Field(default=30, ge=0, le=86400)

    audit_mode: Literal["sync", "async"] = "sync"
    worker_poll_interval_ms: int = Field(default=100, ge=10, le=60000)
    worker_lease_seconds: int = Field(default=30, ge=1, le=3600)
    worker_heartbeat_interval_seconds: int = Field(default=5, ge=1, le=300)
    worker_heartbeat_stale_seconds: int = Field(default=15, ge=1, le=3600)
    worker_stale_lease_sweep_seconds: int = Field(default=5, ge=1, le=3600)
    worker_shutdown_grace_seconds: int = Field(default=10, ge=1, le=300)
    worker_db_pool_size: int = Field(default=5, ge=1, le=100)


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    """Return cached settings instance."""
    return Settings()
