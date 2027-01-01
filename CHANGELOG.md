# Changelog

All notable changes to **VLSI Studio** are documented in this file.
Format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and Semantic Versioning.

## [Unreleased — 0.1.0-m1 Release Candidate] — 2027-01-01

### Status

**All 9 Codex PR #1 findings resolved and verified with 8/8 GitHub Actions workflows passing on `5477e49998d4aef45e1c34e148c750880cdaac60`.** PR #1 remains open and unmerged; release tag `v0.1.0-m1` is **NOT yet created**.

### Fixed (Final M1 Fix — `df9532d` → `5477e49`)

- **Serialized concurrent revision-number allocation (`apps/api/app/routes/revisions.py`):** Added non-locking `Project` + `require_project_role(..., Role.ENGINEER)` pre-check before `db.rollback()` (blocking unauthorized cross-tenant `FOR UPDATE` contention), then acquired `Project FOR UPDATE` (`populate_existing=True`) before RBAC re-check, `parent_revision_id` validation, `MAX(revision_number)+1` allocation, optional `auto_seal`, `audit_log`, and `commit()`. Added strict fail-closed `_is_revision_number_conflict` matching `pgcode == "23505"` + `constraint_name == "uq_revision_project_number"` (or exact SQLite unique message) with bounded retry (max 3) returning `409 REVISION_NUMBER_CONFLICT` on exhaustion.
- **Added `tests/integration/test_revision_allocation_concurrency.py` (22 tests):** 14 SQLite/unit + 8 live PostgreSQL 16 tests covering barrier concurrency, `pg_locks` serialization, `auto_seal=True`, non-blocking separate projects, rollback sequence safety, real psycopg3 `23505` classification, conflict retry/exhaustion, RBAC/cross-project parent rejection, and `create_revision` vs `delete_project` lock races.

### Fixed (Round 3 Hardening — `f370678` → `df9532d`)

- **Explicit `CLOUD`-pinned job dispatch (`apps/api/app/routes/jobs.py`, `job_service.py`, `celery_app.py`, `workers.py`):** Added canonical `is_cloud_dispatch_target()` matching `_target_worker_type_clause(WorkerType.CLOUD)` so explicit `CLOUD`-pinned jobs dispatch to Celery/eager execution while `SELF_HOSTED` stays isolated from Celery.
- **Worker lease renewal & stranded-`QUEUED` recovery (`apps/api/app/routes/workers.py`, `celery_app.py`):** Extended `lease_expires_at` on `worker_heartbeat` and `worker_post_event` for active owned `CLAIMED`/`RUNNING` jobs (without bypassing `timeout_seconds`), and added SQL-filtered bounded re-enqueue (max 50, Redis NX cooldown) for aged stranded `QUEUED` `CLOUD`/unpinned jobs in `recover_stale_task`.
- **Regression & live CI coverage:** Added `test_job_dispatch_routing.py` (21), PG 16 `CLOUD` vs `SELF_HOSTED` `SKIP LOCKED` race, PG 16 duplicate-upload & psycopg3 `23505` tests, `seal_revision` vs `delete_project` PG 16 races, lease-renewal & lock-loss tests, and live Infrastructure CI checks for `CLOUD` execution, `SELF_HOSTED` non-consumption, stale `CLOUD` auto-recovery, and `celery-beat` restart ticking.

### Added & Fixed (Round 2 Hardening — `3fdd62f` → `e1a36c2`)

- **Durable project storage cleanup (`storage_cleanup.py`, `storage.py`, `routes/projects.py`):** Atomic `project.storage_cleanup_pending` outbox committed with `db.delete(project)`, post-commit `delete_object_checked` with prefix guard, and starvation-safe replay with `max_attempts=10` and backoff.
- **Automatic stale-job recovery (`celery_app.py`, `config.py`, `routes/health.py`, `docker-compose.yml`):** Least-privilege `celery-beat` service (`30s` default interval), owner-checked Redis Lua lock, 2-tx split isolating storage cleanup (`vlsi:storage_cleanup:lock`), 24h heartbeat `GET /api/v1/health/recovery`, and Prometheus gauge `vlsi_recovery_last_run_timestamp_seconds`.
- **Tenant-scoped recovery & auth hardening:** Scoped `POST /api/v1/workers/recover` to caller's `OWNER`/`ADMIN` orgs (`include_global_workers=False`), added worker status allowlist, `authEpoch` isolation in `VlsiApiClient`, `JSONResponse` `Max-Age=0` cookies on `/auth/refresh` `401`s, and atomic conditional refresh consumption with descendant replay revocation.

### Earlier M1 Foundation (`517a2c6` → `3fdd62f`)

- Monorepo foundation, FastAPI control plane, PostgreSQL 16 schema + `trg_design_revisions_immutable`, Argon2id + HTTP-only cookies + CSRF + RBAC, parent→child upload/seal lock ordering, `_atomic_claim_job` + ABA fencing, SQL-side `SKIP LOCKED` queue filtering, `/auth/me` bootstrap refresh, hybrid workers, Next.js 15 IDE, `core/vlsi-ir` & `engines/common` boundaries, docs/ADRs, Chainguard MinIO, mandatory Redis `requirepass` + `NOAUTH`, `redis==6.4.0`/`kombu==5.7.0`, runtime image stripping, immutable `@sha256:` digests, Trivy `fs` + 5 images clean.
