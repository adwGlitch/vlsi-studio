"""Typed Pydantic v2 request/response schemas for VLSI Studio API v1."""

from __future__ import annotations

import uuid
from datetime import datetime
from typing import Any, Generic, TypeVar

from pydantic import BaseModel, ConfigDict, EmailStr, Field, field_validator

from app.models import (
    AuditStatus,
    JobEventType,
    JobStatus,
    JobType,
    LogLevel,
    ProjectVisibility,
    RevisionStatus,
    Role,
    WorkerStatus,
    WorkerType,
)

T = TypeVar("T")


class PaginatedResponse(BaseModel, Generic[T]):
    items: list[T]
    total: int
    page: int
    page_size: int


# --- Auth ---
class RegisterRequest(BaseModel):
    email: EmailStr
    password: str = Field(min_length=10, max_length=128)
    full_name: str = Field(min_length=2, max_length=160)

    @field_validator("email")
    @classmethod
    def normalize_email(cls, v: EmailStr) -> str:
        return str(v).strip().lower()

    @field_validator("full_name")
    @classmethod
    def trim_name(cls, v: str) -> str:
        cleaned = v.strip()
        if len(cleaned) < 2:
            raise ValueError("Full name must be at least 2 characters")
        return cleaned


class LoginRequest(BaseModel):
    email: EmailStr
    password: str = Field(min_length=1, max_length=128)

    @field_validator("email")
    @classmethod
    def normalize_email(cls, v: EmailStr) -> str:
        return str(v).strip().lower()


class UserResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    email: str
    full_name: str
    is_active: bool
    is_verified: bool
    last_login_at: datetime | None
    created_at: datetime


# --- Organizations ---
class OrganizationCreateRequest(BaseModel):
    name: str = Field(min_length=2, max_length=160)
    slug: str | None = Field(default=None, min_length=2, max_length=120, pattern=r"^[a-z0-9-]+$")
    description: str | None = Field(default=None, max_length=2000)


class OrganizationResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    name: str
    slug: str
    description: str | None
    settings_json: dict[str, Any]
    my_role: Role | None = None
    created_at: datetime
    updated_at: datetime


class OrganizationMemberCreateRequest(BaseModel):
    email: EmailStr
    role: Role = Role.ENGINEER

    @field_validator("email")
    @classmethod
    def normalize_email(cls, v: EmailStr) -> str:
        return str(v).strip().lower()


class OrganizationMemberResponse(BaseModel):
    id: uuid.UUID
    organization_id: uuid.UUID
    user_id: uuid.UUID
    email: str
    full_name: str
    role: Role
    created_at: datetime


# --- PDKs ---
class PdkCreateRequest(BaseModel):
    organization_id: uuid.UUID | None = None
    name: str = Field(min_length=2, max_length=160)
    slug: str = Field(min_length=2, max_length=120, pattern=r"^[a-z0-9._-]+$")
    process_node_nm: int | None = Field(default=None, ge=1, le=10000)
    version: str = Field(min_length=1, max_length=64)
    source_repo: str | None = Field(default=None, max_length=512)
    license_spdx: str | None = Field(default=None, max_length=128)
    is_private: bool = False
    is_local_only: bool = False
    config_json: dict[str, Any] = Field(default_factory=dict)


class PdkResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    organization_id: uuid.UUID | None
    name: str
    slug: str
    process_node_nm: int | None
    version: str
    source_repo: str | None
    license_spdx: str | None
    is_private: bool
    is_local_only: bool
    config_json: dict[str, Any]
    created_at: datetime


# --- Projects ---
class ProjectCreateRequest(BaseModel):
    organization_id: uuid.UUID
    name: str = Field(min_length=2, max_length=160)
    description: str | None = Field(default=None, max_length=2000)
    top_module: str | None = Field(default=None, max_length=128)
    default_pdk_id: uuid.UUID | None = None
    visibility: ProjectVisibility = ProjectVisibility.ORGANIZATION


class ProjectUpdateRequest(BaseModel):
    name: str | None = Field(default=None, min_length=2, max_length=160)
    description: str | None = Field(default=None, max_length=2000)
    top_module: str | None = Field(default=None, max_length=128)
    default_pdk_id: uuid.UUID | None = None
    visibility: ProjectVisibility | None = None


class ProjectResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    organization_id: uuid.UUID
    name: str
    slug: str
    description: str | None
    top_module: str | None
    default_pdk_id: uuid.UUID | None
    visibility: ProjectVisibility
    settings_json: dict[str, Any]
    created_by: uuid.UUID
    my_role: Role | None = None
    revision_count: int | None = None
    job_count: int | None = None
    archived_at: datetime | None
    created_at: datetime
    updated_at: datetime


# --- Design Revisions & Source Files ---
class RevisionCreateRequest(BaseModel):
    label: str = Field(min_length=1, max_length=120)
    description: str | None = Field(default=None, max_length=2000)
    parent_revision_id: uuid.UUID | None = None
    auto_seal: bool = False


class RevisionResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    project_id: uuid.UUID
    revision_number: int
    label: str
    description: str | None
    status: RevisionStatus
    manifest_hash: str | None
    manifest_json: dict[str, Any]
    parent_revision_id: uuid.UUID | None
    created_by: uuid.UUID
    sealed_at: datetime | None
    created_at: datetime
    file_count: int | None = None


class SourceFileResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    revision_id: uuid.UUID
    project_id: uuid.UUID
    relative_path: str
    file_kind: str
    content_type: str
    size_bytes: int
    sha256_hash: str
    created_at: datetime


# --- Workers ---
class WorkerProvisionRequest(BaseModel):
    organization_id: uuid.UUID
    name: str = Field(min_length=2, max_length=160)
    hostname: str = Field(min_length=1, max_length=255)
    supported_pdks_json: list[str] = Field(default_factory=list)
    labels_json: dict[str, str] = Field(default_factory=dict)


class WorkerRegisterRequest(BaseModel):
    name: str = Field(min_length=2, max_length=160)
    hostname: str = Field(min_length=1, max_length=255)
    worker_type: WorkerType = WorkerType.SELF_HOSTED
    version: str = Field(default="0.1.0-m1", max_length=64)
    capabilities_json: dict[str, Any] = Field(default_factory=dict)
    resources_json: dict[str, Any] = Field(default_factory=dict)
    supported_pdks_json: list[str] = Field(default_factory=list)
    labels_json: dict[str, str] = Field(default_factory=dict)


class WorkerHeartbeatRequest(BaseModel):
    status: WorkerStatus = WorkerStatus.ONLINE
    resources_json: dict[str, Any] = Field(default_factory=dict)
    capabilities_json: dict[str, Any] | None = None


class WorkerResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    organization_id: uuid.UUID | None
    name: str
    hostname: str
    worker_type: WorkerType
    status: WorkerStatus
    version: str
    capabilities_json: dict[str, Any]
    resources_json: dict[str, Any]
    supported_pdks_json: list[str]
    labels_json: dict[str, str]
    last_heartbeat_at: datetime | None
    registered_at: datetime
    updated_at: datetime


class WorkerProvisionResponse(BaseModel):
    worker: WorkerResponse
    worker_token: str


# --- Jobs & Artifacts ---
class JobSubmitRequest(BaseModel):
    project_id: uuid.UUID
    revision_id: uuid.UUID
    job_type: JobType = JobType.REFERENCE
    idempotency_key: str | None = Field(default=None, min_length=1, max_length=128)
    timeout_seconds: int = Field(default=300, ge=5, le=86400)
    config_json: dict[str, Any] = Field(default_factory=dict)
    target_worker_type: WorkerType | None = None


class JobResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    organization_id: uuid.UUID
    project_id: uuid.UUID
    revision_id: uuid.UUID
    submitted_by: uuid.UUID
    worker_id: uuid.UUID | None
    job_type: JobType
    status: JobStatus
    idempotency_key: str | None
    payload_json: dict[str, Any]
    config_json: dict[str, Any]
    result_json: dict[str, Any] | None
    error_code: str | None
    error_message: str | None
    retry_count: int
    max_retries: int
    timeout_seconds: int
    lease_expires_at: datetime | None
    queued_at: datetime
    claimed_at: datetime | None
    started_at: datetime | None
    finished_at: datetime | None
    created_at: datetime
    updated_at: datetime


class JobEventResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    job_id: uuid.UUID
    sequence_number: int
    event_type: JobEventType
    level: LogLevel
    message: str
    payload_json: dict[str, Any]
    worker_id: uuid.UUID | None
    created_at: datetime


class WorkerJobEventCreateRequest(BaseModel):
    event_type: JobEventType = JobEventType.LOG
    level: LogLevel = LogLevel.INFO
    message: str = Field(min_length=1, max_length=4000)
    payload_json: dict[str, Any] = Field(default_factory=dict)


class WorkerJobStatusUpdateRequest(BaseModel):
    status: JobStatus
    result_json: dict[str, Any] | None = None
    error_code: str | None = Field(default=None, max_length=64)
    error_message: str | None = Field(default=None, max_length=4000)


class WorkerClaimedJobPayload(BaseModel):
    job: JobResponse
    manifest_hash: str | None
    manifest_json: dict[str, Any]
    files: list[dict[str, Any]]
    fencing_token: str | None = None


class ArtifactResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    job_id: uuid.UUID
    project_id: uuid.UUID
    organization_id: uuid.UUID
    name: str
    artifact_type: str
    content_type: str
    size_bytes: int
    sha256_hash: str
    metadata_json: dict[str, Any]
    created_at: datetime


# --- Audit Logs ---
class AuditLogResponse(BaseModel):
    model_config = ConfigDict(from_attributes=True)

    id: uuid.UUID
    organization_id: uuid.UUID | None
    actor_user_id: uuid.UUID | None
    actor_worker_id: uuid.UUID | None
    action: str
    resource_type: str
    resource_id: str | None
    status: AuditStatus
    request_id: str | None
    details_json: dict[str, Any]
    created_at: datetime


# --- Health & Dashboard ---
class HealthResponse(BaseModel):
    status: str
    service: str
    version: str
    environment: str
    timestamp: datetime


class ReadinessDependency(BaseModel):
    status: str
    backend: str | None = None
    detail: str | None = None


class ReadinessResponse(BaseModel):
    status: str
    dependencies: dict[str, ReadinessDependency]
    timestamp: datetime


class DashboardSummaryResponse(BaseModel):
    total_projects: int
    total_revisions: int
    total_jobs: int
    jobs_by_status: dict[str, int]
    workers_online: int
    workers_total: int
    recent_projects: list[ProjectResponse]
    recent_jobs: list[JobResponse]
    workers: list[WorkerResponse]
