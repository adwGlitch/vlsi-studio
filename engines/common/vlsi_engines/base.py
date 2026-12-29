"""Base protocol and typed payloads for open-source EDA engine adapters."""

from __future__ import annotations

from abc import ABC, abstractmethod
from enum import StrEnum
from pathlib import Path
from typing import Any

from pydantic import BaseModel, Field


class EngineCategory(StrEnum):
    SIMULATION = "simulation"
    SYNTHESIS = "synthesis"
    VERIFICATION = "verification"
    PHYSICAL = "physical"
    LAYOUT = "layout"


class EngineStatus(StrEnum):
    PLANNED = "planned"
    AVAILABLE = "available"
    DEGRADED = "degraded"
    DISABLED = "disabled"


class EngineDescriptor(BaseModel):
    engine_id: str
    display_name: str
    category: EngineCategory
    upstream_repo: str
    license_spdx: str
    integration_mode: str
    recommended_container_image: str | None = None
    status: EngineStatus = EngineStatus.PLANNED
    target_milestone: str
    notes: str


class EngineExecutionRequest(BaseModel):
    job_id: str
    revision_manifest_hash: str
    workspace_dir: Path
    output_dir: Path
    top_module: str | None = None
    pdk_name: str | None = None
    parameters: dict[str, Any] = Field(default_factory=dict)
    timeout_seconds: int = Field(default=300, ge=1, le=86400)


class EngineExecutionResult(BaseModel):
    success: bool
    exit_code: int
    summary: dict[str, Any] = Field(default_factory=dict)
    artifact_paths: list[Path] = Field(default_factory=list)
    log_lines: list[str] = Field(default_factory=list)
    error_message: str | None = None


class EngineAdapter(ABC):
    """Contract implemented by every EDA engine integration adapter.

    All adapters execute pinned upstream tools inside isolated containers via
    argument arrays (never ``shell=True``) and return structured results.
    """

    descriptor: EngineDescriptor

    @abstractmethod
    def validate_request(self, request: EngineExecutionRequest) -> None:
        """Validate inputs before launching the engine container."""

    @abstractmethod
    def build_invocation(self, request: EngineExecutionRequest) -> list[str]:
        """Return the safe argv list used inside the engine container."""

    @abstractmethod
    def parse_outputs(self, request: EngineExecutionRequest) -> EngineExecutionResult:
        """Collect structured metrics and artifact references from output_dir."""
