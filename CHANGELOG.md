# Changelog

All notable changes to **VLSI Studio** are documented in this file.
Format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and Semantic Versioning.

## [0.1.0-m1] — 2027-01-01

### Status

**Released (`v0.1.0-m1`).** PR #1 was squash-merged into `main` at `49a430c353e31d836c17402f99234600ef684117` and annotated tag `v0.1.0-m1` (`6a01633e769f02d2bb8881ff1f34e96a3b7ff96f`) was published, backed by 8/8 GitHub Actions workflows passing on `ea1b282a53464a188d411818adc32c449f00dc40` and `cfca78a4eb734e1d50998f64fe15aec84edcd201`.

### Fixed & Hardened (M1 Complete Review Closure — `85d24c8` → `ea1b282`)

- **Exact staged-file manifest coverage (`workers/reference-worker/reference_worker/task.py`, `workers/common/vlsi_worker_common/security.py`, `apps/api/app/services/job_service.py`):**
  - Enforced authoritative `E == A` normalized path-set equality (`missing_files`, `extra_files`), rejected duplicate normalized paths, validated 64-hex `sha256_hash` and integer `file_count`, handled empty sealed manifests explicitly, hardened `safe_join_within` and `os.walk(..., followlinks=False)` against symlink escapes, redacted host paths/URL credentials from errors/logs, and aligned `execute_reference_job_inline` staging/transition error recovery. Added 20 reference-worker tests.
- **Worker fencing, deadlock prevention & recovery resilience (`apps/api/app/routes/workers.py`, `services/celery_app.py`, `services/job_service.py`, `workers/self-hosted-agent/`):**
  - Enforced server-derived HMAC `X-Job-Fencing-Token` across all 4 worker job endpoints (`files`, `events`, `status`, `artifacts`) plus `TERMINAL_JOB_STATUSES` checks, `content_type[:128]` clamping, `OFFLINE`/`DRAINING` claim guard, and agent background lease-renewal heartbeat (skipping blank container log lines).
  - Enforced consistent `Worker -> EdaJob ORDER BY id ASC` lock ordering in `worker_heartbeat` and `recover_stale_jobs_and_workers` to prevent multi-job PostgreSQL `40P01` deadlocks; fixed Redis client leak on skipped recovery ticks; decoupled `RECOVERY_LOCK_KEY` and `STORAGE_CLEANUP_LOCK_KEY`; bounded keyset-paginated stranded `QUEUED` scan (`STRANDED_JOB_MAX_INSPECT=250`) with short failure cooldown (`15s`); switched beat heartbeat update to atomic `_RECORD_HEARTBEAT_LUA`.
- **RBAC TOCTOU, post-commit race, WS isolation, production guards, and API client (`files.py`, `revisions.py`, `projects.py`, `ws.py`, `event_bus.py`, `config.py`, `main.py`, `dependencies.py`, `packages/api-client/src/index.ts`):**
  - Added under-lock RBAC and project-ownership rechecks in `upload_revision_file` and `seal_revision`, non-locking RBAC precheck in `delete_project`, and removed post-commit `db.refresh` races in `upload_revision_file` and `create_project`.
  - Isolated `PRIVATE` project WebSocket events onto `vlsi:project:{project_id}`; tightened `validate_production_safety()` and production OpenAPI gating; removed `X-Worker-Token` CSRF/CORS exposure; added savepoint recovery & `409` unique-constraint handling across routes; unified `fetchFileContent`/`fetchArtifactContent` single-flight refresh (`16/16` API client Vitest tests) and added `tests/integration/test_m1_closure_regressions.py`.

### Fixed (M1 Final Hotfix — `f9710e7` → `5ba4a20`)

- **Off-loop non-blocking S3/local uploads (`apps/api/app/services/storage.py`, `routes/files.py`, `services/job_service.py`, `routes/workers.py`):** Capped `ThreadPoolExecutor(max_workers=10)`, `max_pool_connections=20`, lock-coordinated `put_bytes_offloop`, `asyncio.shield` + `CancelScope(shield=True)` `delete_object_offloop`, and `test_nonblocking_storage_uploads.py` (20 tests).

### Fixed (Final M1 Fix — `df9532d` → `5477e49`)

- **Serialized concurrent revision-number allocation (`apps/api/app/routes/revisions.py`):** Non-locking precheck + `Project FOR UPDATE` serialization + fail-closed `409 REVISION_NUMBER_CONFLICT` (`test_revision_allocation_concurrency.py`: 22 tests).

### Fixed (Round 3 Hardening — `f370678` → `df9532d`)

- Explicit `CLOUD`-pinned job dispatch via shared `is_cloud_dispatch_target()`, lease renewal on heartbeat/events, and bounded stranded-`QUEUED` recovery (`test_job_dispatch_routing.py`: 21 tests).

### Added & Fixed (Round 2 Hardening — `3fdd62f` → `e1a36c2`)

- Durable project storage cleanup (`project.storage_cleanup_pending` + replay), least-privilege `celery-beat` auto-recovery service, `/health/recovery`, tenant-scoped `POST /api/v1/workers/recover`, `authEpoch` isolation, and `/auth/refresh` `Max-Age=0` cookies + atomic conditional replay revocation.

### Earlier M1 Foundation (`517a2c6` → `3fdd62f`)

- Monorepo foundation, FastAPI control plane, PostgreSQL 16 schema + `trg_design_revisions_immutable`, Argon2id + HTTP-only cookies + CSRF + RBAC, parent→child upload/seal lock ordering, `_atomic_claim_job` + ABA fencing, SQL-side `SKIP LOCKED` queue filtering, `/auth/me` bootstrap refresh, hybrid workers, Next.js 15 IDE, `core/vlsi-ir` & `engines/common` boundaries, docs/ADRs, Chainguard MinIO, mandatory Redis `requirepass` + `NOAUTH`, `redis==6.4.0`/`kombu==5.7.0`, runtime image stripping, immutable `@sha256:` digests, Trivy `fs` + 5 images clean.
