# core/config.py
from __future__ import annotations

from functools import lru_cache
from typing import Literal

from pydantic import Field, RedisDsn, PostgresDsn, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_file=".env",
        env_file_encoding="utf-8",
        case_sensitive=False,
        extra="ignore",
    )

    # Application
    app_env: Literal["development", "staging", "production"] = "development"
    app_host: str = "0.0.0.0"
    app_port: int = 8000
    secret_key: str = Field(min_length=32)

    # PostgreSQL
    postgres_host: str = "postgres"
    postgres_port: int = 5432
    postgres_db: str = "betting_odds"
    postgres_user: str = "odds_user"
    postgres_password: str
    database_url: str  # asyncpg DSN

    # Redis
    redis_host: str = "redis"
    redis_port: int = 6379
    redis_password: str
    redis_url: str

    # Celery
    celery_broker_url: str
    celery_result_backend: str

    # Proxy
    http_proxy: str | None = None
    https_proxy: str | None = None
    proxy_rotation_enabled: bool = False

    # 2Captcha
    twocaptcha_api_key: str | None = None

    # Scraper
    scraper_timeout_seconds: int = 30
    scraper_retry_max: int = 5
    playwright_headless: bool = True
    cookie_cache_ttl_seconds: int = 600

    # Rate limiting
    rate_limit_per_minute: int = 60

    # Observability
    log_level: str = "INFO"
    prometheus_enabled: bool = True

    @field_validator("log_level")
    @classmethod
    def validate_log_level(cls, v: str) -> str:
        valid = {"DEBUG", "INFO", "WARNING", "ERROR", "CRITICAL"}
        if v.upper() not in valid:
            raise ValueError(f"log_level must be one of {valid}")
        return v.upper()

    @property
    def is_production(self) -> bool:
        return self.app_env == "production"

    @property
    def redis_pubsub_channel(self) -> str:
        return "odds:live:updates"


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    return Settings()
