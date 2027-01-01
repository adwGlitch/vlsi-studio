# Changelog

All notable changes to **VLSI Studio** are documented in this file.
Format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and Semantic Versioning.

## [Unreleased — 0.1.0-m1 Release Candidate] — 2027-01-01

### Status

**All 10 Codex PR #1 findings resolved and verified with 8/8 GitHub Actions workflows passing on `5ba4a20b7245bf2bb94af5013a0e932869992f49`.** PR #1 remains open and unmerged; release tag `v0.1.0-m1` is **NOT yet created**.

### Fixed (M1 Final Hotfix — `f9710e7` → `5ba4a20`)

- **Off-loop non-blocking S3/local uploads (`apps/api/app/services/storage.py`, `routes/files.py`, `services/job_service.py`, `routes/workers.py`):**
  - Added `_storage_init_lock`, hard-capped `ThreadPoolExecutor(max_workers=10, thread_name_prefix="vlsi-storage")` with `contextvars.copy_context()` propagation, explicit `max_pool_connections=20`, `run_storage_call`, `delete_object_offloop` (`anyio.CancelScope(shield=True)` + `asyncio.shield(asyncio.wrap_future(...))`), and `threading.Lock`-coordinated `put_bytes_offloop` preventing DELETE-before-PUT races and double-deletes even under raw `asyncio.Task.cancel()`.
  - Updated `upload_revision_file` and `worker_upload_artifact` to offload cold-start `get_storage()`, `put_bytes`, and cleanup deletes, clear `chunks` immediately after `b"".join(chunks)`, and guard DB critical sections with `committed` / `except BaseException:` shielded cleanup. Moved `worker_upload_artifact` S3 PUT outside `EdaJob FOR UPDATE` via optional keyword-only `artifact_id` & `stored` parameters on `store_job_artifact`.
  - Added `tests/integration/test_nonblocking_storage_uploads.py` (20 deterministic tests covering S3/local off-loop execution, HTTP/WS responsiveness during blocked S3 PUT, parallel `Barrier(3)` threads, upload/seal & duplicate-path & job-cancel races, DB commit failure cleanup, pre-cancel, raw `Task.cancel()` hard-cap enforcement, mid-PUT deferred delete, cancelled `CancelScope` shielding, queued delete shielding, and pre-PUT authz/validation).

### Fixed (Final M1 Fix — `df9532d` → `5477e49`)

- **Serialized concurrent revision-number allocation (`apps/api/app/routes/revisions.py`):** Non-locking `Project` + RBAC pre-check before `db.rollback()`, then `Project FOR UPDATE` (`populate_existing=True`) before RBAC re-check, `parent_revision_id` validation, `MAX(revision_number)+1`, optional `auto_seal`, `audit_log`, and `commit()`; strict fail-closed `uq_revision_project_number` `23505` retry (max 3) → `409 REVISION_NUMBER_CONFLICT`. Added `test_revision_allocation_concurrency.py` (22 tests: 14 SQLite/unit + 8 live PG 16).

### Fixed (Round 3 Hardening — `f370678` → `df9532d`)

- Explicit `CLOUD`-pinned job dispatch via shared `is_cloud_dispatch_target()`, worker lease renewal on `worker_heartbeat`/`worker_post_event`, bounded stranded-`QUEUED` re-enqueue in `recover_stale_task`, `test_job_dispatch_routing.py` (21), PG 16 `CLOUD` vs `SELF_HOSTED` `SKIP LOCKED` race, and live Infrastructure CI `CLOUD`/`SELF_HOSTED`/beat-restart checks.

### Added & Fixed (Round 2 Hardening — `3fdd62f` → `e1a36c2`)

- Durable project storage cleanup (`project.storage_cleanup_pending` + replay), least-privilege `celery-beat` auto-recovery service, `/health/recovery`, tenant-scoped `POST /api/v1/workers/recover`, `authEpoch` isolation, and `/auth/refresh` `Max-Age=0` cookies + atomic conditional replay revocation.

### Earlier M1 Foundation (`517a2c6` → `3fdd62f`)

- Monorepo foundation, FastAPI control plane, PostgreSQL 16 schema + `trg_design_revisions_immutable`, Argon2id + HTTP-only cookies + CSRF + RBAC, parent→child upload/seal lock ordering, `_atomic_claim_job` + ABA fencing, SQL-side `SKIP LOCKED` queue filtering, `/auth/me` bootstrap refresh, hybrid workers, Next.js 15 IDE, `core/vlsi-ir` & `engines/common` boundaries, docs/ADRs, Chainguard MinIO, mandatory Redis `requirepass` + `NOAUTH`, `redis==6.4.0`/`kombu==5.7.0`, runtime image stripping, immutable `@sha256:` digests, Trivy `fs` + 5 images clean.
