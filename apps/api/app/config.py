"""Application configuration loaded from environment variables."""

from __future__ import annotations

from functools import lru_cache
from typing import Literal
from urllib.parse import urlparse

from pydantic import Field, field_validator
from pydantic_settings import BaseSettings, SettingsConfigDict


class Settings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="VLSI_",
        env_file=".env",
        env_file_encoding="utf-8",
        extra="ignore",
        case_sensitive=False,
    )

    # Application
    env: Literal["development", "test", "staging", "production"] = "development"
    app_name: str = "VLSI Studio API"
    app_version: str = "0.1.0-m1"
    debug: bool = False
    log_level: str = "INFO"
    api_prefix: str = "/api/v1"
    cors_origins: list[str] = ["http://localhost:3000", "http://127.0.0.1:3000"]
    trusted_hosts: list[str] = ["localhost", "127.0.0.1", "api", "testserver"]

    # Security & Auth
    jwt_secret_key: str = "dev-only-insecure-secret-change-me-at-least-32-bytes"  # noqa: S105
    jwt_algorithm: str = "HS256"
    access_token_expire_minutes: int = 15
    refresh_token_expire_days: int = 7
    cookie_secure: bool = False
    cookie_samesite: Literal["lax", "strict", "none"] = "lax"
    cookie_domain: str | None = None
    access_cookie_name: str = "vlsi_access_token"
    refresh_cookie_name: str = "vlsi_refresh_token"
    enforce_csrf_header: bool = True

    # Database
    database_url: str = "postgresql+psycopg://vlsi:vlsi_dev_password@localhost:5432/vlsi_studio"
    database_echo: bool = False

    # Redis & Celery
    redis_url: str = "redis://localhost:6379/0"
    celery_broker_url: str = "redis://localhost:6379/0"
    celery_result_backend: str = "redis://localhost:6379/1"
    celery_task_always_eager: bool = False
    event_bus_backend: Literal["redis", "memory"] = "redis"

    # Storage (S3/MinIO or local dev fallback)
    storage_backend: Literal["s3", "local"] = "s3"
    s3_endpoint_url: str | None = "http://localhost:9000"
    s3_public_endpoint_url: str | None = "http://localhost:9000"
    s3_access_key: str = "minioadmin"
    s3_secret_key: str = "minioadmin_dev_password"  # noqa: S105
    s3_region: str = "us-east-1"
    s3_bucket: str = "vlsi-studio"
    s3_use_ssl: bool = False
    local_storage_path: str = ".local-storage"
    max_upload_bytes: int = 10 * 1024 * 1024  # 10 MiB

    # Workers & Job Orchestration
    worker_bootstrap_token: str = "dev-only-bootstrap-token-replace-in-prod"  # noqa: S105
    job_default_timeout_seconds: int = 300
    job_max_retries: int = 2
    job_lease_seconds: int = 120
    worker_heartbeat_timeout_seconds: int = 90
    recovery_interval_seconds: int = Field(default=30, ge=5)
    recovery_lock_ttl_seconds: int = Field(default=25, ge=5)
    reference_execution_mode: Literal["docker", "restricted_local"] = "docker"
    reference_image: str = "vlsi-studio/reference-task:0.1.0-m1"

    @field_validator("cookie_domain", mode="before")
    @classmethod
    def _empty_domain_to_none(cls, value: object) -> object:
        if value == "":
            return None
        return value

    def validate_production_safety(self) -> None:
        if self.env == "production":
            jwt_lower = self.jwt_secret_key.lower()
            if (
                len(self.jwt_secret_key) < 32
                or len(set(self.jwt_secret_key)) < 12
                or any(
                    marker in jwt_lower
                    for marker in ("insecure", "replace-with", "change-me", "dev-only")
                )
            ):
                raise RuntimeError(
                    "VLSI_JWT_SECRET_KEY must be a >=32-char high-entropy secret in production"
                )
            if self.jwt_algorithm not in ("HS256", "HS384", "HS512"):
                raise RuntimeError("VLSI_JWT_ALGORITHM must be a strong HMAC algorithm")
            if not self.cookie_secure:
                raise RuntimeError("VLSI_COOKIE_SECURE must be true in production")
            if self.debug:
                raise RuntimeError("VLSI_DEBUG must be false in production")
            if not self.enforce_csrf_header:
                raise RuntimeError("VLSI_ENFORCE_CSRF_HEADER must be true in production")
            if self.celery_task_always_eager:
                raise RuntimeError("VLSI_CELERY_TASK_ALWAYS_EAGER must be false in production")
            if self.event_bus_backend != "redis":
                raise RuntimeError("VLSI_EVENT_BUS_BACKEND must be 'redis' in production")
            if self.reference_execution_mode != "docker":
                raise RuntimeError("VLSI_REFERENCE_EXECUTION_MODE must be 'docker' in production")
            if self.storage_backend != "s3":
                raise RuntimeError("VLSI_STORAGE_BACKEND must be 's3' in production")
            if self.s3_access_key == "minioadmin":
                raise RuntimeError("VLSI_S3_ACCESS_KEY must be replaced in production")
            if (
                "minioadmin" in self.s3_secret_key.lower()
                or "dev_password" in self.s3_secret_key.lower()
            ):
                raise RuntimeError("VLSI_S3_SECRET_KEY must be replaced in production")
            if "vlsi_dev_password" in self.database_url:
                raise RuntimeError("VLSI_DATABASE_URL must not use default dev password")
            if "replace-in-prod" in self.worker_bootstrap_token:
                raise RuntimeError("VLSI_WORKER_BOOTSTRAP_TOKEN must be replaced in production")
            for env_name, raw_url in (
                ("VLSI_REDIS_URL", self.redis_url),
                ("VLSI_CELERY_BROKER_URL", self.celery_broker_url),
                ("VLSI_CELERY_RESULT_BACKEND", self.celery_result_backend),
            ):
                parsed = urlparse(raw_url)
                if parsed.scheme.lower() in ("redis", "rediss") and not parsed.password:
                    raise RuntimeError(f"{env_name} must include a password in production")
                if "vlsi_redis_dev_password" in raw_url:
                    raise RuntimeError(f"{env_name} must not use default dev password")
            if any(origin.strip() == "*" for origin in self.cors_origins):
                raise RuntimeError("VLSI_CORS_ORIGINS must not contain '*' in production")
            if any(host.strip() == "*" for host in self.trusted_hosts):
                raise RuntimeError("VLSI_TRUSTED_HOSTS must not contain '*' in production")


@lru_cache(maxsize=1)
def get_settings() -> Settings:
    settings = Settings()
    settings.validate_production_safety()
    return settings
