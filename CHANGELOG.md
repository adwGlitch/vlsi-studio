# Changelog

All notable changes to **VLSI Studio** are documented in this file.
Format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and Semantic Versioning.

## [Unreleased — 0.1.0-m1 Release Candidate] — 2026-12-31

### Status

**`RELEASE READY — AWAITING HUMAN MERGE APPROVAL` on verified code commit `cbab4953134b2dd12ff9ceaf3686ae269ece9b9e`** — all 4 Codex PR #1 findings resolved, independent review defects addressed, and **8/8 GitHub Actions workflows** (`push` + `pull_request`) passed. PR #1 remains open and unmerged; release tag `v0.1.0-m1` is **NOT yet created**.

### Fixed (PR #1 Codex Hardening — `b72bd02` → `cbab495`)

- **P1 — Upload/seal serialization (`apps/api/app/routes/{files,revisions,projects}.py`, `services/storage.py`):** Enforced parent→child lock ordering (`projects` `FOR SHARE` → `design_revisions` `FOR UPDATE` with `populate_existing=True` in upload/seal; `projects` `FOR UPDATE` in `delete_project`), released read snapshots before async/storage I/O, added rollback-safe orphan blob deletion and S3 delete warning logs, and scoped `409 DUPLICATE_FILE_PATH` strictly to `uq_source_file_rev_path`.
- **P2 — Single-owner job execution (`apps/api/app/services/job_service.py`, `routes/jobs.py`):** Added `_atomic_claim_job` conditional `UPDATE` (`status='QUEUED' AND worker_id IS NULL` + `target_worker_type` + `SELF_HOSTED` org check), ABA-safe fencing tokens (`retry_count`, `claimed_at`) verified under `_lock_job`, and row locking in `cancel_job` and `recover_stale_jobs_and_workers`.
- **P2 — SQL-side worker candidate filtering (`apps/api/app/services/job_service.py`):** Pushed `worker_id IS NULL`, `_target_worker_type_clause`, and `SELF_HOSTED` org scope into SQL `WHERE` before `LIMIT` (selecting scalar `EdaJob.id` only), ordered by `queued_at ASC, id ASC`, and used `LIMIT 1` with `FOR UPDATE OF eda_jobs SKIP LOCKED` on PostgreSQL.
- **P2 — Bootstrap session refresh (`packages/api-client/src/index.ts`, `apps/api/app/routes/auth.py`):** Canonicalized paths against `//auth/*` and `/./auth/*`, enabled refresh for `/auth/me` while excluding login/register/refresh/logout, wrapped `tryRefresh()` in `Promise.resolve().then(...)` against synchronous throws, and row-locked `AuthSession` `FOR UPDATE` during `/auth/refresh`.
- **Regression tests & CI:** Added `tests/integration/test_revision_upload_seal_race.py` (8 + 3 PG 16), `tests/integration/test_job_ownership.py` (9 + 1 PG 16), `tests/integration/test_worker_queue_filtering.py` (7 + 1 PG 16), and `apps/web/src/test/api-client.test.ts` (9 Vitest tests); enabled live PostgreSQL 16 `pytest -m postgres -v` in `.github/workflows/backend.yml` using authoritative `pg_locks` + `pg_blocking_pids` assertions.

### Added (M1 Baseline)

- Monorepo foundation (pnpm workspace, `pyproject.toml`, Apache-2.0 `LICENSE`, `.dockerignore`, `.gitattributes`, Docker Compose 7-service stack, 4 GitHub Actions workflows).
- FastAPI control plane (`apps/api`), 13 required tables + `auth_sessions`, Alembic `0001_m1_initial_schema.py` with PostgreSQL `trg_design_revisions_immutable`, Argon2id + HTTP-only cookie JWT + rotating refresh tokens, CSRF enforcement, 4-role RBAC, immutable sealed revisions, S3/MinIO (`chainguard/minio`) + local dev storage, `init_s3_bucket.py`, validated job state machine, authenticated WebSockets, audit logs, `/health`, `/health/ready`, `/metrics`, and OpenAPI 3.1 schema.
- Hybrid execution plane (`workers/*`), Next.js 15 dark engineering IDE (`apps/web`), `core/vlsi-ir` and `engines/common` boundaries (zero vendored upstream EDA trees), ADRs 001–005, `THIRD_PARTY_NOTICES.md`, and release/test/security reports.

### Security (M1 Baseline)

- Remediated npm advisories (`next` `15.5.31`, `eslint` `9.39.5`, `vitest` `5.1.2`, `zod` `4.6.7`, `node:22-alpine`), aligned `redis-py==6.4.0` + `packaging==26.3` with `kombu==5.7.0`, enabled mandatory Redis `--requirepass` + `NOAUTH` test, pinned verified `@sha256:` digests and `trivy-action` SHA, stripped unused runtime `npm`/`pip`/`setuptools`/`wheel`/`ensurepip` from images, and passed `pnpm audit`, `pip-audit --strict`, Trivy `fs`, and all 5 Trivy image scans with zero `.trivyignore` suppression.
