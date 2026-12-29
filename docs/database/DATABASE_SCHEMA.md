# Database Schema (PostgreSQL 16 + SQLAlchemy 2.0 + Alembic)

Initial migration: `apps/api/alembic/versions/0001_m1_initial_schema.py`

All primary keys are UUIDs (`PG_UUID` on PostgreSQL, `CHAR(36)` fallback in SQLite tests). All timestamps are timezone-aware UTC. Configuration payloads use PostgreSQL `JSONB`.

## Tables (13 Required + `auth_sessions`)

| Table                  | Purpose                                                         | Key Constraints / Indexes                                                                                                |
| ---------------------- | --------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------ |
| `users`                | Registered user accounts with Argon2id password hashes          | unique index `email`                                                                                                     |
| `auth_sessions`        | Revocable rotating refresh-token sessions                       | unique `refresh_token_hash`, FK `user_id`, self-FK `replaced_by_session_id`                                              |
| `organizations`        | Multi-tenant workspaces                                         | unique index `slug`, FK `created_by`                                                                                     |
| `organization_members` | Org membership & RBAC (`OWNER/ADMIN/ENGINEER/VIEWER`)           | unique `(organization_id, user_id)`                                                                                      |
| `pdk_configurations`   | Open baseline (`sky130_fd_sc_hd`) & private local-only PDKs     | unique `(organization_id, slug)`                                                                                         |
| `projects`             | Digital ASIC projects (`PRIVATE` or `ORGANIZATION`)             | unique `(organization_id, slug)`, idx `(organization_id, created_at)`                                                    |
| `project_members`      | Project-level RBAC overrides                                    | unique `(project_id, user_id)`                                                                                           |
| `design_revisions`     | Snapshot revisions (`OPEN` -> immutable `SEALED`)               | unique `(project_id, revision_number)`, idx `manifest_hash`, PostgreSQL immutability trigger                             |
| `source_files`         | File metadata & SHA-256 pointing to S3/MinIO keys (no DB blobs) | unique `(revision_id, relative_path)`, unique `storage_key`, check `size_bytes >= 0`                                     |
| `workers`              | Cloud & self-hosted execution nodes                             | unique `api_key_hash`, idx `(worker_type, status)`                                                                       |
| `eda_jobs`             | Asynchronous job records & lifecycle timestamps                 | unique `(project_id, idempotency_key)`, check `retry_count >= 0`, check `timeout_seconds > 0`, idx `(status, queued_at)` |
| `job_events`           | Ordered event & structured log stream per job                   | unique `(job_id, sequence_number)`, idx `(job_id, created_at)`                                                           |
| `artifacts`            | Job output artifact metadata & SHA-256 pointing to S3/MinIO     | unique `storage_key`, check `size_bytes >= 0`                                                                            |
| `audit_logs`           | Security & lifecycle audit trail (secrets redacted)             | idx `(organization_id, created_at)`, idx `(action, created_at)`                                                          |

## Immutability Enforcement

Design revisions are guarded at **three layers**:

1. **API / Service layer**: Uploading files to `SEALED` revisions returns `409 REVISION_IMMUTABLE`. Jobs require `SEALED` revisions (`409 REVISION_NOT_SEALED`).
2. **SQLAlchemy ORM events**: `before_update` and `before_delete` raise `ValueError` on any `SEALED` `DesignRevision`.
3. **PostgreSQL trigger** (`0001_m1_initial_schema.py`): `trg_design_revisions_immutable` blocks SQL-level `UPDATE`/`DELETE` once `OLD.status = 'SEALED'`.
