"""Configuration for the standalone outbound-polling self-hosted worker agent."""

from __future__ import annotations

import socket
from typing import Literal

from pydantic_settings import BaseSettings, SettingsConfigDict


class AgentSettings(BaseSettings):
    model_config = SettingsConfigDict(
        env_prefix="VLSI_AGENT_",
        env_file=".env",
        extra="ignore",
        case_sensitive=False,
    )

    api_url: str = "http://localhost:8000"
    api_prefix: str = "/api/v1"
    worker_token: str = ""
    worker_name: str = "self-hosted-agent-01"
    hostname: str = socket.gethostname()
    version: str = "0.1.0-m1"
    execution_mode: Literal["docker", "restricted_local"] = "docker"
    reference_image: str = "vlsi-studio/reference-task:0.1.0-m1"
    poll_interval_seconds: float = 5.0
    heartbeat_interval_seconds: float = 15.0
    request_timeout_seconds: float = 15.0
    local_pdks: list[str] = []
    labels: dict[str, str] = {"deployment": "self-hosted"}
    verify_tls: bool = True

    @property
    def api_base(self) -> str:
        return f"{self.api_url.rstrip('/')}{self.api_prefix}"
