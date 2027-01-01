"""Initial M1 database schema (13 core tables + auth_sessions + immutability trigger).

Revision ID: 0001_m1_initial_schema
Revises: None
Create Date: 2026-12-29
"""

from __future__ import annotations

from collections.abc import Sequence

import sqlalchemy as sa

from alembic import op
from app.database import GUID, JSONType

revision: str = "0001_m1_initial_schema"
down_revision: str | None = None
branch_labels: str | Sequence[str] | None = None
depends_on: str | Sequence[str] | None = None


def upgrade() -> None:
    bind = op.get_bind()
    is_pg = bind.dialect.name == "postgresql"

    op.create_table(
        "users",
        sa.Column("id", GUID(), primary_key=True, nullable=False),
        sa.Column("email", sa.String(320), nullable=False),
        sa.Column("full_name", sa.String(160), nullable=False),
        sa.Column("password_hash", sa.String(512), nullable=False),
        sa.Column("is_active", sa.Boolean(), nullable=False, server_default=sa.true()),
        sa.Column("is_verified", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("last_login_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_users_email", "users", ["email"], unique=True)

    op.create_table(
        "auth_sessions",
        sa.Column("id", GUID(), primary_key=True, nullable=False),
        sa.Column("user_id", GUID(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("refresh_token_hash", sa.String(64), nullable=False, unique=True),
        sa.Column("user_agent", sa.String(512), nullable=True),
        sa.Column("ip_address", sa.String(64), nullable=True),
        sa.Column("expires_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("revoked_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column(
            "replaced_by_session_id",
            GUID(),
            sa.ForeignKey("auth_sessions.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_auth_sessions_user_id", "auth_sessions", ["user_id"])
    op.create_index("ix_auth_sessions_expires_at", "auth_sessions", ["expires_at"])

    op.create_table(
        "organizations",
        sa.Column("id", GUID(), primary_key=True, nullable=False),
        sa.Column("name", sa.String(160), nullable=False),
        sa.Column("slug", sa.String(120), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("settings_json", JSONType, nullable=False),
        sa.Column(
            "created_by", GUID(), sa.ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
        ),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_organizations_slug", "organizations", ["slug"], unique=True)

    op.create_table(
        "organization_members",
        sa.Column("id", GUID(), primary_key=True, nullable=False),
        sa.Column(
            "organization_id",
            GUID(),
            sa.ForeignKey("organizations.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("user_id", GUID(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("role", sa.String(32), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("organization_id", "user_id", name="uq_org_member_org_user"),
    )
    op.create_index(
        "ix_organization_members_organization_id", "organization_members", ["organization_id"]
    )
    op.create_index("ix_organization_members_user_id", "organization_members", ["user_id"])

    op.create_table(
        "pdk_configurations",
        sa.Column("id", GUID(), primary_key=True, nullable=False),
        sa.Column(
            "organization_id",
            GUID(),
            sa.ForeignKey("organizations.id", ondelete="CASCADE"),
            nullable=True,
        ),
        sa.Column("name", sa.String(160), nullable=False),
        sa.Column("slug", sa.String(120), nullable=False),
        sa.Column("process_node_nm", sa.Integer(), nullable=True),
        sa.Column("version", sa.String(64), nullable=False),
        sa.Column("source_repo", sa.String(512), nullable=True),
        sa.Column("license_spdx", sa.String(128), nullable=True),
        sa.Column("is_private", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("is_local_only", sa.Boolean(), nullable=False, server_default=sa.false()),
        sa.Column("config_json", JSONType, nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("organization_id", "slug", name="uq_pdk_org_slug"),
    )
    op.create_index(
        "ix_pdk_configurations_organization_id", "pdk_configurations", ["organization_id"]
    )
    op.create_index("ix_pdk_configurations_slug", "pdk_configurations", ["slug"])

    op.create_table(
        "projects",
        sa.Column("id", GUID(), primary_key=True, nullable=False),
        sa.Column(
            "organization_id",
            GUID(),
            sa.ForeignKey("organizations.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("name", sa.String(160), nullable=False),
        sa.Column("slug", sa.String(120), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("top_module", sa.String(128), nullable=True),
        sa.Column(
            "default_pdk_id",
            GUID(),
            sa.ForeignKey("pdk_configurations.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("visibility", sa.String(32), nullable=False),
        sa.Column("settings_json", JSONType, nullable=False),
        sa.Column(
            "created_by", GUID(), sa.ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
        ),
        sa.Column("archived_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("organization_id", "slug", name="uq_project_org_slug"),
    )
    op.create_index("ix_projects_organization_id", "projects", ["organization_id"])
    op.create_index("ix_projects_org_created", "projects", ["organization_id", "created_at"])

    op.create_table(
        "project_members",
        sa.Column("id", GUID(), primary_key=True, nullable=False),
        sa.Column(
            "project_id", GUID(), sa.ForeignKey("projects.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column("user_id", GUID(), sa.ForeignKey("users.id", ondelete="CASCADE"), nullable=False),
        sa.Column("role", sa.String(32), nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("project_id", "user_id", name="uq_project_member_proj_user"),
    )
    op.create_index("ix_project_members_project_id", "project_members", ["project_id"])
    op.create_index("ix_project_members_user_id", "project_members", ["user_id"])

    op.create_table(
        "design_revisions",
        sa.Column("id", GUID(), primary_key=True, nullable=False),
        sa.Column(
            "project_id", GUID(), sa.ForeignKey("projects.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column("revision_number", sa.Integer(), nullable=False),
        sa.Column("label", sa.String(120), nullable=False),
        sa.Column("description", sa.Text(), nullable=True),
        sa.Column("status", sa.String(32), nullable=False),
        sa.Column("manifest_hash", sa.String(64), nullable=True),
        sa.Column("manifest_json", JSONType, nullable=False),
        sa.Column(
            "parent_revision_id",
            GUID(),
            sa.ForeignKey("design_revisions.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column(
            "created_by", GUID(), sa.ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
        ),
        sa.Column("sealed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("project_id", "revision_number", name="uq_revision_project_number"),
    )
    op.create_index("ix_design_revisions_project_id", "design_revisions", ["project_id"])
    op.create_index("ix_design_revisions_manifest_hash", "design_revisions", ["manifest_hash"])
    op.create_index(
        "ix_revisions_project_created", "design_revisions", ["project_id", "created_at"]
    )

    op.create_table(
        "source_files",
        sa.Column("id", GUID(), primary_key=True, nullable=False),
        sa.Column(
            "revision_id",
            GUID(),
            sa.ForeignKey("design_revisions.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "project_id", GUID(), sa.ForeignKey("projects.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column("relative_path", sa.String(512), nullable=False),
        sa.Column("file_kind", sa.String(32), nullable=False),
        sa.Column("content_type", sa.String(128), nullable=False),
        sa.Column("size_bytes", sa.BigInteger(), nullable=False),
        sa.Column("sha256_hash", sa.String(64), nullable=False),
        sa.Column("storage_bucket", sa.String(128), nullable=False),
        sa.Column("storage_key", sa.String(512), nullable=False, unique=True),
        sa.Column(
            "uploaded_by", GUID(), sa.ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
        ),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("revision_id", "relative_path", name="uq_source_file_rev_path"),
        sa.CheckConstraint("size_bytes >= 0", name="ck_source_file_size_nonneg"),
    )
    op.create_index("ix_source_files_revision_id", "source_files", ["revision_id"])
    op.create_index("ix_source_files_project_id", "source_files", ["project_id"])
    op.create_index("ix_source_files_sha256_hash", "source_files", ["sha256_hash"])

    op.create_table(
        "workers",
        sa.Column("id", GUID(), primary_key=True, nullable=False),
        sa.Column(
            "organization_id",
            GUID(),
            sa.ForeignKey("organizations.id", ondelete="CASCADE"),
            nullable=True,
        ),
        sa.Column("name", sa.String(160), nullable=False),
        sa.Column("hostname", sa.String(255), nullable=False),
        sa.Column("worker_type", sa.String(32), nullable=False),
        sa.Column("status", sa.String(32), nullable=False),
        sa.Column("version", sa.String(64), nullable=False),
        sa.Column("api_key_hash", sa.String(64), nullable=False, unique=True),
        sa.Column("capabilities_json", JSONType, nullable=False),
        sa.Column("resources_json", JSONType, nullable=False),
        sa.Column("supported_pdks_json", JSONType, nullable=False),
        sa.Column("labels_json", JSONType, nullable=False),
        sa.Column("last_heartbeat_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("registered_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_workers_organization_id", "workers", ["organization_id"])
    op.create_index("ix_workers_type_status", "workers", ["worker_type", "status"])

    op.create_table(
        "eda_jobs",
        sa.Column("id", GUID(), primary_key=True, nullable=False),
        sa.Column(
            "organization_id",
            GUID(),
            sa.ForeignKey("organizations.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column(
            "project_id", GUID(), sa.ForeignKey("projects.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column(
            "revision_id",
            GUID(),
            sa.ForeignKey("design_revisions.id", ondelete="RESTRICT"),
            nullable=False,
        ),
        sa.Column(
            "submitted_by", GUID(), sa.ForeignKey("users.id", ondelete="RESTRICT"), nullable=False
        ),
        sa.Column(
            "worker_id", GUID(), sa.ForeignKey("workers.id", ondelete="SET NULL"), nullable=True
        ),
        sa.Column("job_type", sa.String(32), nullable=False),
        sa.Column("status", sa.String(32), nullable=False),
        sa.Column("idempotency_key", sa.String(128), nullable=True),
        sa.Column("payload_json", JSONType, nullable=False),
        sa.Column("config_json", JSONType, nullable=False),
        sa.Column("result_json", JSONType, nullable=True),
        sa.Column("error_code", sa.String(64), nullable=True),
        sa.Column("error_message", sa.Text(), nullable=True),
        sa.Column("retry_count", sa.Integer(), nullable=False, server_default="0"),
        sa.Column("max_retries", sa.Integer(), nullable=False, server_default="2"),
        sa.Column("timeout_seconds", sa.Integer(), nullable=False, server_default="300"),
        sa.Column("lease_expires_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("queued_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("claimed_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("started_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("finished_at", sa.DateTime(timezone=True), nullable=True),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.Column("updated_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("project_id", "idempotency_key", name="uq_job_project_idempotency"),
        sa.CheckConstraint("retry_count >= 0", name="ck_job_retry_nonneg"),
        sa.CheckConstraint("timeout_seconds > 0", name="ck_job_timeout_pos"),
    )
    op.create_index("ix_eda_jobs_organization_id", "eda_jobs", ["organization_id"])
    op.create_index("ix_eda_jobs_project_id", "eda_jobs", ["project_id"])
    op.create_index("ix_eda_jobs_revision_id", "eda_jobs", ["revision_id"])
    op.create_index("ix_eda_jobs_worker_id", "eda_jobs", ["worker_id"])
    op.create_index("ix_jobs_status_queued", "eda_jobs", ["status", "queued_at"])
    op.create_index("ix_jobs_org_created", "eda_jobs", ["organization_id", "created_at"])
    op.create_index("ix_jobs_project_created", "eda_jobs", ["project_id", "created_at"])

    op.create_table(
        "job_events",
        sa.Column("id", GUID(), primary_key=True, nullable=False),
        sa.Column(
            "job_id", GUID(), sa.ForeignKey("eda_jobs.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column("sequence_number", sa.Integer(), nullable=False),
        sa.Column("event_type", sa.String(32), nullable=False),
        sa.Column("level", sa.String(16), nullable=False),
        sa.Column("message", sa.Text(), nullable=False),
        sa.Column("payload_json", JSONType, nullable=False),
        sa.Column(
            "worker_id", GUID(), sa.ForeignKey("workers.id", ondelete="SET NULL"), nullable=True
        ),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.UniqueConstraint("job_id", "sequence_number", name="uq_job_event_seq"),
    )
    op.create_index("ix_job_events_job_id", "job_events", ["job_id"])
    op.create_index("ix_job_events_job_created", "job_events", ["job_id", "created_at"])

    op.create_table(
        "artifacts",
        sa.Column("id", GUID(), primary_key=True, nullable=False),
        sa.Column(
            "job_id", GUID(), sa.ForeignKey("eda_jobs.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column(
            "project_id", GUID(), sa.ForeignKey("projects.id", ondelete="CASCADE"), nullable=False
        ),
        sa.Column(
            "organization_id",
            GUID(),
            sa.ForeignKey("organizations.id", ondelete="CASCADE"),
            nullable=False,
        ),
        sa.Column("name", sa.String(255), nullable=False),
        sa.Column("artifact_type", sa.String(64), nullable=False),
        sa.Column("content_type", sa.String(128), nullable=False),
        sa.Column("size_bytes", sa.BigInteger(), nullable=False),
        sa.Column("sha256_hash", sa.String(64), nullable=False),
        sa.Column("storage_bucket", sa.String(128), nullable=False),
        sa.Column("storage_key", sa.String(512), nullable=False, unique=True),
        sa.Column("metadata_json", JSONType, nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
        sa.CheckConstraint("size_bytes >= 0", name="ck_artifact_size_nonneg"),
    )
    op.create_index("ix_artifacts_job_id", "artifacts", ["job_id"])
    op.create_index("ix_artifacts_project_id", "artifacts", ["project_id"])
    op.create_index("ix_artifacts_organization_id", "artifacts", ["organization_id"])
    op.create_index("ix_artifacts_sha256_hash", "artifacts", ["sha256_hash"])

    op.create_table(
        "audit_logs",
        sa.Column("id", GUID(), primary_key=True, nullable=False),
        sa.Column(
            "organization_id",
            GUID(),
            sa.ForeignKey("organizations.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column(
            "actor_user_id", GUID(), sa.ForeignKey("users.id", ondelete="SET NULL"), nullable=True
        ),
        sa.Column(
            "actor_worker_id",
            GUID(),
            sa.ForeignKey("workers.id", ondelete="SET NULL"),
            nullable=True,
        ),
        sa.Column("action", sa.String(128), nullable=False),
        sa.Column("resource_type", sa.String(64), nullable=False),
        sa.Column("resource_id", sa.String(128), nullable=True),
        sa.Column("status", sa.String(32), nullable=False),
        sa.Column("ip_address", sa.String(64), nullable=True),
        sa.Column("user_agent", sa.String(512), nullable=True),
        sa.Column("request_id", sa.String(64), nullable=True),
        sa.Column("details_json", JSONType, nullable=False),
        sa.Column("created_at", sa.DateTime(timezone=True), nullable=False),
    )
    op.create_index("ix_audit_logs_organization_id", "audit_logs", ["organization_id"])
    op.create_index("ix_audit_logs_actor_user_id", "audit_logs", ["actor_user_id"])
    op.create_index("ix_audit_logs_org_created", "audit_logs", ["organization_id", "created_at"])
    op.create_index("ix_audit_logs_action_created", "audit_logs", ["action", "created_at"])

    # Database-level immutability guard for sealed design revisions on PostgreSQL
    if is_pg:
        op.execute(
            """
            CREATE OR REPLACE FUNCTION enforce_sealed_revision_immutable()
            RETURNS trigger AS $$
            BEGIN
                IF OLD.status = 'SEALED' THEN
                    RAISE EXCEPTION
                        'Sealed design revisions are immutable and cannot be modified or deleted';
                END IF;
                IF TG_OP = 'DELETE' THEN
                    RETURN OLD;
                END IF;
                RETURN NEW;
            END;
            $$ LANGUAGE plpgsql;
            """
        )
        op.execute(
            """
            CREATE TRIGGER trg_design_revisions_immutable
            BEFORE UPDATE OR DELETE ON design_revisions
            FOR EACH ROW
            EXECUTE FUNCTION enforce_sealed_revision_immutable();
            """
        )


def downgrade() -> None:
    bind = op.get_bind()
    if bind.dialect.name == "postgresql":
        op.execute("DROP TRIGGER IF EXISTS trg_design_revisions_immutable ON design_revisions;")
        op.execute("DROP FUNCTION IF EXISTS enforce_sealed_revision_immutable();")

    for table in (
        "audit_logs",
        "artifacts",
        "job_events",
        "eda_jobs",
        "workers",
        "source_files",
        "design_revisions",
        "project_members",
        "projects",
        "pdk_configurations",
        "organization_members",
        "organizations",
        "auth_sessions",
        "users",
    ):
        op.drop_table(table)
