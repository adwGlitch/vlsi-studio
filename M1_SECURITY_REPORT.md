# VLSI Studio — M1 Security Report (Non-blocking S3 Hotfix Closure)

**Target Release:** `v0.1.0-m1` (Release Candidate)  
**Verified Code Commit:** `5ba4a20b7245bf2bb94af5013a0e932869992f49`  
**Assessment Date:** 2027-01-01

## 1. Automated Scans & Supply Chain

- **`pnpm audit --audit-level=high`:** **0 vulnerabilities** (local & `Security CI` `53101702806` / `53101706265`).
- **`pip-audit --strict` (`apps/api/requirements.lock`, `workers/self-hosted-agent/requirements.lock`):** **0 vulnerabilities**.
- **Trivy `fs` (`vuln,secret,misconfig`, `CRITICAL,HIGH`, `exit-code: "1"`):** **PASS**.
- **Trivy `image` (`CRITICAL,HIGH`, `ignore-unfixed: true`, enforced across all 5 images):** `api`, `worker`, `reference-task`, `self-hosted-agent`, `web` — **ALL 5 PASS**, **zero `.trivyignore` files**, `trivy-action` SHA-pinned (`ed142fd0673e97e23eac54620cfb913e5ce36c25`), unused runtime `npm`/`pip`/`setuptools`/`wheel`/`ensurepip` stripped, all base images pinned to 64-hex `@sha256:` digests.

## 2. Independent Audit History & Resolutions

- **Round 2 (Agent 5, `REQUEST CHANGES` → fixed in `24362f6` / `e1a36c2`):** Resolved 3 HIGH (`Max-Age=0` cookies on `/auth/refresh`, 2-tx `recover_stale_task` split, durable storage cleanup replay hardening), 5/6 MEDIUM + worker status allowlist (HTTP ABA token deferred), and L1/L2/L6/L7/L8/L10 LOWs.
- **Round 3 (Agent 4, `PASS` on `df9532d`):** Verified `is_cloud_dispatch_target()` parity, lease renewal, stranded-`QUEUED` recovery, artifact fencing, and multi-tenant auth.
- **Final M1 Fix (Agent 3 & Agent 5, both `PASS` on `5477e49`):** Non-locking `Project` + RBAC pre-check before `db.rollback()`, `Project FOR UPDATE` serialization, and strict fail-closed `uq_revision_project_number` `23505` retry/409.
- **M1 Final Hotfix — Non-blocking S3 Uploads (`5ba4a20`):**
  - Security Agent: **`PASS` with safeguards** (server-generated keys, immutable `bytes` SHA-256, upload bounds, error redaction, zero `Session`/ORM in worker threads, `_storage_init_lock`).
  - Concurrency Agent: Caught raw `asyncio.Task.cancel()` bypassing AnyIO `CancelScope(shield=True)` during `to_thread.run_sync`; designed `threading.Lock`-coordinated `put_bytes_offloop` and moved `worker_upload_artifact` S3 I/O outside `EdaJob FOR UPDATE`.
  - Independent Reviewer: Initial `REQUEST CHANGES` caught **`M1`** (`CapacityLimiter` token released prematurely under raw `Task.cancel()`) and **`M2`** (false-green `CancelScope` test + missing race tests), plus `L1`–`L3`. Fixed via hard-capped `ThreadPoolExecutor(max_workers=10)`, `asyncio.shield(asyncio.wrap_future(...))`, `max_pool_connections=20`, removing dead `if result is False:` check, adding `chunks.clear()`, and expanding tests to 20/20. Re-audit verdict: **`PASS`**.

## 3. Verified Security & Isolation Controls

- Server-generated UUID storage keys (`orgs/{org_id}/projects/{project_id}/...`), path traversal rejection, bounded `max_upload_bytes` streaming, and `AppError(503)` redaction (`type(exc).__name__` only) preserved off-loop.
- Bounded `ThreadPoolExecutor(max_workers=10)` isolates slow/retrying S3 uploads from Starlette's 40-thread default pool serving sync DB/auth/health routes, even under raw `asyncio.Task.cancel()`.
- Tenant-scoped `POST /api/v1/workers/recover`, `SELF_HOSTED` job isolation against `cloud-worker`, durable `DELETE /api/v1/projects/{id}` cleanup (live MinIO `head_object` `404`), mandatory Redis `requirepass` + `NOAUTH`, hardened Docker `reference-worker` `HostConfig` isolation, and PG 16 `trg_design_revisions_immutable`.

## 4. Remaining Deferred Risks (M2 / Pre-Production)

- `ReadTimeoutError` after server-side S3 PUT commit leaves `state["put_ok"] = False` with no speculative delete; best-effort upload/artifact cleanup failures are logged without durable replay outside `project.delete`.
- Pre-rollback RBAC TOCTOU in `seal_revision` and `upload_revision_file`; HTTP-level ABA fencing token on `workers.py`; `Artifact.content_type` 128-char truncation; `worker_upload_artifact` 0-byte allowance; `b"".join(chunks)` transient 2× peak; `cloud-worker` lease-renewal thread for real EDA jobs >120s; `audit_logs` immutability trigger & nested secret redaction; `require_csrf_header` accepting non-empty `X-Worker-Token`; `validate_production_safety()` extensions, `/metrics` auth & prod OpenAPI gating; `/auth/*` rate limiting; `requirements-dev.lock` audit & moving `pip_audit`/`pip_api` out of runtime lock; pinning remaining `@v4` actions & `corepack@latest`; `fetchFileContent`/`fetchArtifactContent` auto-refresh; post-commit WS outbox.
