# VLSI Studio — M1 Security Report (Round 2 Hardening)

**Target Release:** `v0.1.0-m1` (Release Candidate)  
**Verified Code Commit:** `e1a36c2b41c163154735776f0a21c786839ef014`  
**Assessment Date:** 2026-12-31

## 1. Automated Scans & Supply Chain

- **`pnpm audit --audit-level=high`:** **0 vulnerabilities** (local & `Security CI` `52933281775` / `52933288880`).
- **`pip-audit --strict` (`apps/api/requirements.lock`, `workers/self-hosted-agent/requirements.lock`):** **0 vulnerabilities**.
- **Trivy `fs` (`vuln,secret,misconfig`, `CRITICAL,HIGH`, `exit-code: "1"`):** **PASS**.
- **Trivy `image` (`CRITICAL,HIGH`, `ignore-unfixed: true`, enforced via `sys.exit(1)` across all 5 images):** `api`, `worker`, `reference-task`, `self-hosted-agent`, `web` — **ALL 5 PASS**, **zero `.trivyignore` files**, `trivy-action` SHA-pinned (`ed142fd0673e97e23eac54620cfb913e5ce36c25`), unused runtime `npm`/`pip`/`setuptools`/`wheel`/`ensurepip` stripped, all base images pinned to 64-hex `@sha256:` digests.

## 2. Independent Round 2 Audit (Agent 5) — Findings & Resolutions

Agent 5 (`REQUEST CHANGES`) identified 0 CRITICAL, **3 HIGH**, **6 MEDIUM**, and LOW defense-in-depth notes. Status after `24362f6` / `e1a36c2`:

| ID                 | Severity | Issue                                                                                                                                  | Resolution                                                                                                                                                                                                                                              | Status                                            |
| ------------------ | -------- | -------------------------------------------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ------------------------------------------------- |
| H1                 | HIGH     | `clear_auth_cookies` silently dropped on `AppError` in `/auth/refresh`                                                                 | Returned `JSONResponse` directly with `Max-Age=0` `Set-Cookie` headers + regression test                                                                                                                                                                | **FIXED**                                         |
| H2                 | HIGH     | `recover_stale_task` held PG `FOR UPDATE` locks across S3 cleanup I/O                                                                  | Split into Transaction 1 (commit job/worker recovery + re-enqueue) and Transaction 2 (storage cleanup under its own Redis lock) + lock-owner heartbeat check + bounded S3 timeouts/retries (`connect=2s, read=5s, max_attempts=2`)                      | **FIXED**                                         |
| H3                 | HIGH     | `replay_pending_storage_cleanups` starvation, malformed `failed_keys`, full-table scan                                                 | SQL exclusion of completed cleanups, `resource_id`-scoped failed query, ignore malformed/empty `failed_keys`, monotonic intersection, `max_attempts=10`, exponential backoff, least-attempted ordering                                                  | **FIXED**                                         |
| M1                 | MEDIUM   | `POST /workers/recover` stranded requeued `CLOUD`/unpinned jobs                                                                        | Post-commit `enqueue_reference_job` for unpinned/`CLOUD` requeued jobs                                                                                                                                                                                  | **FIXED**                                         |
| M2                 | MEDIUM   | `worker_update_job_status` allowed arbitrary target statuses                                                                           | Allowlist `{RUNNING, SUCCESS, FAILED}` (`403 FORBIDDEN_WORKER_STATUS` otherwise) _(HTTP ABA claim token deferred)_                                                                                                                                      | **PARTIAL (allowlist fixed; ABA token deferred)** |
| M3                 | MEDIUM   | Requeue left stale `started_at`                                                                                                        | Reset `claimed_at = None` and `started_at = None` on `QUEUED` transition                                                                                                                                                                                | **FIXED**                                         |
| M4                 | MEDIUM   | Artifact blob leak on `flush()` / `commit()` error                                                                                     | `delete_object_checked` cleanup on `flush()` in `store_job_artifact` and on `commit()` in `execute_reference_job_inline` and `worker_upload_artifact`                                                                                                   | **FIXED**                                         |
| M5                 | MEDIUM   | `/auth/refresh` non-atomic SQLite consume & no replay revocation                                                                       | Conditional `UPDATE ... WHERE revoked_at IS NULL` + descendant chain revocation + `auth.refresh_replay_detected` audit event                                                                                                                            | **FIXED**                                         |
| L1/L2/L6/L7/L8/L10 | LOW      | Multi-org audit visibility, delete key prefix, `"NotFound"`, heartbeat TTL, `celery-beat` least privilege, control-char filename strip | Per-org `worker.recover` logs; `orgs/{org_id}/projects/{project_id}/` prefix check; `"NotFound"` + `_resolve_key` catch; 24h heartbeat TTL; removed DB/S3 creds from `celery-beat` + `socket_timeout=2`; stripped control chars in `store_job_artifact` | **FIXED**                                         |

## 3. Security & Isolation Controls Verified

- Tenant-scoped `POST /api/v1/workers/recover` (cannot touch other orgs or global workers; `?organization_id=` verified; `403` on viewer/engineer/unauthorized org).
- `DELETE /api/v1/projects/{id}` commits DB cascade + durable `project.storage_cleanup_pending` before deleting S3/local blobs; live MinIO `head_object` `404` verified in CI.
- Mandatory Redis `requirepass` + empty-password guard + runtime `NOAUTH` test.
- Hardened Docker `reference-worker` runtime `HostConfig` isolation (`uid=10001`, `network=none`, `read-only`, `cap-drop=ALL`, `no-new-privileges`, `pids=64`, `256m`, `0.5 cpu`).
- PostgreSQL 16 `trg_design_revisions_immutable` rejects `UPDATE`/`DELETE` on `SEALED`.

## 4. Remaining Deferred Risks (M2 / Pre-Production)

- HTTP-level ABA fencing token on `apps/api/app/routes/workers.py` (for `W1 → retry → W1`); `worker_upload_artifact` holding `FOR UPDATE` across `put_bytes`; RBAC TOCTOU after `db.rollback()` inside upload/seal; upload orphan cleanup failure logged (not queued for replay); `require_csrf_header` bypassing CSRF check on non-empty `X-Worker-Token`; `audit_logs` immutability trigger & nested secret redaction; `validate_production_safety()` extensions; `/metrics` auth & prod OpenAPI gating; `/auth/*` rate limiting; `requirements-dev.lock` audit & removing `pip_audit`/`pip_api` from runtime lock; pinning remaining `@v4` action tags & `corepack@latest`; `fetchFileContent`/`fetchArtifactContent` auto-refresh; post-commit WS outbox.
