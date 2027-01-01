# VLSI Studio — M1 Security Report (Final M1 Fix Closure)

**Target Release:** `v0.1.0-m1` (Release Candidate)  
**Verified Code Commit:** `5477e49998d4aef45e1c34e148c750880cdaac60`  
**Assessment Date:** 2027-01-01

## 1. Automated Scans & Supply Chain

- **`pnpm audit --audit-level=high`:** **0 vulnerabilities** (local & `Security CI` `53095673496` / `53095677351`).
- **`pip-audit --strict` (`apps/api/requirements.lock`, `workers/self-hosted-agent/requirements.lock`):** **0 vulnerabilities**.
- **Trivy `fs` (`vuln,secret,misconfig`, `CRITICAL,HIGH`, `exit-code: "1"`):** **PASS**.
- **Trivy `image` (`CRITICAL,HIGH`, `ignore-unfixed: true`, enforced across all 5 images):** `api`, `worker`, `reference-task`, `self-hosted-agent`, `web` — **ALL 5 PASS**, **zero `.trivyignore` files**, `trivy-action` SHA-pinned (`ed142fd0673e97e23eac54620cfb913e5ce36c25`), unused runtime `npm`/`pip`/`setuptools`/`wheel`/`ensurepip` stripped, all base images pinned to 64-hex `@sha256:` digests.

## 2. Independent Audit History & Resolutions

- **Round 2 (Agent 5, `REQUEST CHANGES` → fixed in `24362f6` / `e1a36c2`):** Resolved 3 HIGH (`Max-Age=0` `JSONResponse` cookie clearing on `/auth/refresh`, 2-transaction `recover_stale_task` split off S3 I/O, durable storage cleanup replay starvation/malformed-key/prefix hardening), 5/6 MEDIUM fixed + M2 worker status allowlist fixed (HTTP-level ABA token deferred), and L1/L2/L6/L7/L8/L10 LOWs.
- **Round 3 (Agent 4, `PASS` on `df9532d`):** 0 `CRITICAL`, 0 `HIGH`, 0 blocking `MEDIUM`. Verified `is_cloud_dispatch_target()` parity with PostgreSQL/SQLite compiled SQL, lease renewal atomicity & `timeout_seconds` precedence, stranded-`QUEUED` Redis cooldown isolation, artifact fencing, upload/seal locking, and multi-tenant authorization.
- **Final M1 Fix (Agent 3 Security & Tenancy + Agent 5 Independent Reviewer, both `PASS` on `5477e49`):**
  - Added non-locking `Project` + `require_project_role(..., Role.ENGINEER)` pre-check before `db.rollback()` in `create_revision` (mitigating Agent 3's cross-tenant `FOR UPDATE` contention note) while keeping the under-lock `require_project_role` re-check for TOCTOU immunity.
  - Confirmed strict fail-closed `_is_revision_number_conflict` matching `pgcode == "23505"` + `constraint_name == "uq_revision_project_number"` (with `if pgcode is not None:` preventing non-`23505` PG fallthrough into SQLite substring matching).
  - Verified deadlock-free parent→child lock ordering across `create_revision`, `seal_revision`, `upload_revision_file`, `delete_project`, `create_job`, and `cancel_job`, including PostgreSQL implicit FK `FOR KEY SHARE` locks.
  - Verified cross-project and cross-org `parent_revision_id` returns uniform `400 INVALID_PARENT_REVISION` without taking cross-project locks.

## 3. Verified Security & Isolation Controls

- Tenant-scoped `POST /api/v1/workers/recover` (`?organization_id=` verified; `include_global_workers=False`; `403` on viewer/engineer/unauthorized org).
- `SELF_HOSTED` job isolation verified end-to-end against `cloud-worker` in live Infrastructure CI (both initial submit and post-recovery requeue).
- `DELETE /api/v1/projects/{id}` commits DB cascade + durable `project.storage_cleanup_pending` before deleting S3/local blobs; live MinIO `head_object` `404` verified in CI.
- Mandatory Redis `requirepass` + empty-password guard + runtime `NOAUTH` test.
- Hardened Docker `reference-worker` runtime `HostConfig` isolation (`uid=10001`, `network=none`, `read-only`, `cap-drop=ALL`, `no-new-privileges`, `pids=64`, `256m`, `0.5 cpu`).
- PostgreSQL 16 `trg_design_revisions_immutable` rejects `UPDATE`/`DELETE` on `SEALED`.

## 4. Remaining Deferred Risks (M2 / Pre-Production)

- Pre-rollback RBAC TOCTOU in `seal_revision` and `upload_revision_file`; HTTP-level ABA fencing token on `apps/api/app/routes/workers.py`; `worker_upload_artifact` holding `FOR UPDATE` across `put_bytes`; upload/artifact rollback compensating delete failure not queued for replay; `cloud-worker` lease-renewal thread for real EDA jobs >120s; stranded-`QUEUED` cooldown set before publish confirmation; `audit_logs` immutability trigger & nested secret redaction; `require_csrf_header` accepting non-empty `X-Worker-Token`; `validate_production_safety()` extensions; `/metrics` auth & prod OpenAPI gating; `/auth/*` rate limiting; `requirements-dev.lock` audit & moving `pip_audit`/`pip_api` out of runtime lock; pinning remaining `@v4` actions & `corepack@latest`; `fetchFileContent`/`fetchArtifactContent` auto-refresh; post-commit WS outbox.
