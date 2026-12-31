# VLSI Studio — M1 Security Report

**Target Release:** `v0.1.0-m1` (Release Candidate)  
**Verified Code Commit:** `cbab4953134b2dd12ff9ceaf3686ae269ece9b9e`  
**Assessment Date:** 2026-12-31

## 1. Dependency & Container Vulnerability Audits

- **Node.js (`pnpm audit --audit-level=high`):** **PASS (exit 0)** locally and in `Security CI` (`push` [52924978709](https://github.com/adwGlitch/vlsi-studio/actions/runs/52924978709) & `pull_request` [52924982808](https://github.com/adwGlitch/vlsi-studio/actions/runs/52924982808)).
- **Python (`pip-audit --strict`):** **PASS (exit 0)** locally and in `Security CI` on both [apps/api/requirements.lock](apps/api/requirements.lock) (`redis==6.4.0`, `packaging==26.3`) and [workers/self-hosted-agent/requirements.lock](workers/self-hosted-agent/requirements.lock).
- **Trivy `fs` (`vuln,secret,misconfig`, `CRITICAL,HIGH`, `exit-code: "1"`):** **PASS** on both `push` & `pull_request`.
- **Trivy `image` (`CRITICAL,HIGH`, `ignore-unfixed: true`, enforced across all 5 images with `sys.exit(1)`):**
  - `vlsi-studio/api:sec`, `vlsi-studio/worker:sec`, `vlsi-studio/reference-task:sec`, `vlsi-studio/self-hosted-agent:sec`, `vlsi-studio/web:sec` — **ALL 5 PASS**.
  - **Zero `.trivyignore` files** exist anywhere in the repo; `trivy-action` pinned to commit SHA `ed142fd0673e97e23eac54620cfb913e5ce36c25` (`v0.36.0`).
- **Runtime image hardening:** Stripped unused `npm`/`npx`/`corepack`/`yarn` from `web` runner stage and uninstalled `setuptools`/`wheel`/`pip`/`ensurepip` from all 4 Python runtime images after confirming active `setuptools` was `84.2.1` (past `CVE-2025-47273` fix `78.1.1`) and zero runtime imports exist.

## 2. Verified Immutable Base Image Digests

| Image                | Digest                                                                    | Used In                                                                         |
| -------------------- | ------------------------------------------------------------------------- | ------------------------------------------------------------------------------- |
| `python:3.11-slim`   | `sha256:460ebf263e489b10d56154d7e3f4380623a3dbbb28c1c71d49a0a9766864801d` | 4 Python Dockerfiles, `docker-compose.yml` (`minio-volume-init`), `backend.yml` |
| `node:22-alpine`     | `sha256:83d923b3c7447fd998cbada9d918d67f64efc7375a104f4ce681f0e8cd496400` | `infrastructure/docker/web.Dockerfile` (all 3 stages)                           |
| `postgres:16-alpine` | `sha256:e7642ac3e515e24afb33f63eb6a21f3326e4c0ae6110129f5ef206ee48502c93` | `docker-compose.yml`, `backend.yml`                                             |
| `redis:7.4-alpine`   | `sha256:7f7d30b7fdd09467bac58198a1f166dd69789d348d4fe859cccb20e0cf287fbe` | `docker-compose.yml`, `backend.yml`                                             |
| `chainguard/minio`   | `sha256:e8f093ed06f689c29bc6eb714971b0ccbf9134b564a8dea129df3d7acfad55ab` | `docker-compose.yml` (`minio`), `backend.yml` (`minio-ci`)                      |

## 3. Security & Concurrency Hardening Added in PR #1 (`b72bd02` → `cbab495`)

| Control                                                    | Verification                                                                                                                                | Status   |
| ---------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------- | -------- |
| Upload/seal/delete parent→child lock ordering (no AB-BA)   | `projects` `FOR SHARE` → `design_revisions` `FOR UPDATE` in `files.py`/`revisions.py`; `projects` `FOR UPDATE` in `delete_project` + PG 16  | **PASS** |
| Orphan blob cleanup & `IntegrityError` constraint scoping  | `409 DUPLICATE_FILE_PATH` strictly for `uq_source_file_rev_path`; rollback-safe cleanup; warning logged in `S3StorageBackend.delete_object` | **PASS** |
| Single-owner atomic job claim & ABA fencing                | `_atomic_claim_job` conditional `UPDATE` + `SELF_HOSTED` org check + `(status, worker_id, retry_count, claimed_at)` fencing + PG 16         | **PASS** |
| Row-locked `cancel_job` & `recover_stale_jobs_and_workers` | `_lock_job` (`FOR UPDATE` on PG) prevents overwriting terminal `SUCCESS` jobs                                                               | **PASS** |
| SQL-side queue filtering & `SKIP LOCKED` (`LIMIT 1` on PG) | Invalid/non-string `target_worker_type` and cross-org rows excluded in SQL + PG 16                                                          | **PASS** |
| Canonicalized `/auth/me` bootstrap refresh guard           | Collapses `//auth/*` and `/./auth/*`; excludes login/register/refresh/logout; single-flight `refreshPromise`; sync-throw safe               | **PASS** |
| Row-locked `AuthSession` in `POST /auth/refresh`           | `.with_for_update().execution_options(populate_existing=True)` prevents dual-minting from one token                                         | **PASS** |
| Mandatory Redis authentication (`requirepass`)             | Empty-password guard + `Infrastructure CI` runtime `NOAUTH` assertion                                                                       | **PASS** |
| Hardened Docker `reference-worker` runtime isolation       | `Infrastructure CI` `docker inspect` (`uid=10001`, `none`, `ro`, `ALL`, `no-new-privileges`, `pids=64`, `256m`, `0.5 cpu`)                  | **PASS** |
| Immutable sealed revisions (PostgreSQL trigger)            | `Backend CI` (`UPDATE`/`DELETE` rejected on `SEALED`) + `Infrastructure CI` `409`                                                           | **PASS** |

## 4. Remaining Deferred Security Backlog (M2 / Pre-Production)

- **HIGH (pre-production):** Add claim fencing tokens to self-hosted worker HTTP routes (`apps/api/app/routes/workers.py`) to close `W1 → retry → W1` HTTP-level ABA and recheck ownership after `await file.read` in `worker_upload_artifact`; add replay-family revocation on `/auth/refresh` reuse and avoid wiping a concurrent winner's rotated cookies.
- **MEDIUM:** Extend `validate_production_safety()` (`apps/api/app/config.py`) to `staging`, `s3_use_ssl=False`, `s3_access_key="minioadmin"`, `localhost` CORS/hosts, default/empty Redis password, and `restricted_local`.
- **MEDIUM:** Authenticate `/api/v1/metrics`, gate OpenAPI/Swagger docs in production, add rate limiting on `/auth/*`, offload sync storage/lock waits from `async def upload_revision_file` to threadpool, and buffer WebSocket events until post-commit.
- **MEDIUM:** Audit `apps/api/requirements-dev.lock` in `Security CI`, move `pip_api`/`pip_audit`/`tomli`/`tomli_w` out of runtime `apps/api/requirements.lock`, pin remaining `@v4` action tags in `frontend.yml` and `infrastructure.yml` (`upload-artifact@v4`), and exact-pin `pip-audit`.
- **LOW:** Pin `corepack@<version>` in `web.Dockerfile` build stages; add refresh generation counter against `logout()` racing in-flight refresh; route `fetchFileContent`/`fetchArtifactContent` through `request()`; note `ignore-unfixed: true` excludes upstream-unfixed container CVEs by design.
