# Changelog

All notable changes to **VLSI Studio** are documented in this file.
Format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and Semantic Versioning.

## [Unreleased — 0.1.0-m1 Release Candidate] — 2026-12-31

### Status

**All 7 Codex PR #1 findings resolved and verified with 8/8 GitHub Actions workflows passing on `e1a36c2b41c163154735776f0a21c786839ef014`.** PR #1 remains open and unmerged; release tag `v0.1.0-m1` is **NOT yet created**.

### Added (Round 2 Hardening — `3fdd62f` → `e1a36c2`)

- **Durable project storage cleanup (`apps/api/app/services/storage_cleanup.py`, `storage.py`, `routes/projects.py`):** Added `delete_object_checked` (handling `NoSuchKey`/`NotFound`/`404` and logging failures), atomic `project.storage_cleanup_pending` audit row committed with `db.delete(project)`, post-commit blob deletion with `orgs/{org_id}/projects/{project_id}/` prefix check, and `replay_pending_storage_cleanups` with SQL completed exclusion, malformed-key immunity, monotonic failure intersection, `max_attempts=10`, and exponential backoff.
- **Automatic scheduled stale-job recovery (`apps/api/app/services/celery_app.py`, `config.py`, `routes/health.py`, `docker-compose.yml`):** Added dedicated least-privilege `celery-beat` Compose service (`VLSI_RECOVERY_INTERVAL_SECONDS=30`, no DB/S3 creds), owner-checked Redis Lua lock (`vlsi:recovery:lock`), 2-transaction split isolating job recovery + post-commit re-enqueue from storage cleanup replay (`vlsi:storage_cleanup:lock`), 24h heartbeat `GET /api/v1/health/recovery`, and Prometheus gauge `vlsi_recovery_last_run_timestamp_seconds`.
- **Live Infrastructure CI verification:** Added real MinIO project-deletion `head_object` `404` assertion and real `celery-beat` + `cloud-worker` automatic stale-job recovery E2E test (`retry_count=1`, `SUCCESS`, artifact SHA-256).
- **Regression suites:** Added `test_project_deletion_storage.py` (11), `test_tenant_recovery_isolation.py` (8), `test_auto_recovery.py` (12), `test_round2_audit_regressions.py` (5), 2 new PG 16 `upload` vs `delete_project` tests, empty-queue filtering test, and 5 `authEpoch` Vitest tests.

### Security & Fixed (Round 2 Hardening)

- Scoped `POST /api/v1/workers/recover` (optional `?organization_id=`) strictly to caller's `OWNER`/`ADMIN` orgs with `include_global_workers=False`, fail-closed empty list handling, per-org `worker.recover` audit logs, post-commit re-enqueue of unpinned/`CLOUD` jobs, and post-read ownership recheck + status allowlist `{RUNNING, SUCCESS, FAILED}` on worker endpoints.
- Reset `claimed_at`/`started_at` on `QUEUED` requeue; cleaned up artifact blobs on `flush()`/`commit()` failures; stripped control characters from artifact filenames.
- Added `authEpoch` generation tracking & guarded `.finally()` in `VlsiApiClient` preventing `logout()`-during-refresh resurrection.
- Fixed `/auth/refresh` to return `JSONResponse` directly with `Max-Age=0` `Set-Cookie` deletion headers on invalid/expired/revoked/inactive `401`s, added atomic conditional `UPDATE ... WHERE revoked_at IS NULL`, and revoked descendant chain + audited `auth.refresh_replay_detected` on replay.
- Fixed `infrastructure.yml` MinIO `head_object` `python -c` newline before `try:` (AST-verified all embedded Python blocks).

### Earlier M1 Foundation (`517a2c6` → `3fdd62f`)

- Monorepo foundation, FastAPI control plane, PostgreSQL 16 schema + `trg_design_revisions_immutable`, Argon2id + HTTP-only cookies + CSRF + RBAC, parent→child upload/seal lock ordering, `_atomic_claim_job` + ABA fencing, SQL-side `SKIP LOCKED` queue filtering, `/auth/me` bootstrap refresh, hybrid workers, Next.js 15 IDE, `core/vlsi-ir` & `engines/common` boundaries, docs/ADRs, Chainguard MinIO, mandatory Redis `requirepass` + `NOAUTH`, `redis==6.4.0`/`kombu==5.7.0`, runtime image stripping, immutable `@sha256:` digests, Trivy `fs` + 5 images clean.
