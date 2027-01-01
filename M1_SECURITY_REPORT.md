# VLSI Studio — M1 Security Report (Complete M1 Review Closure)

**Release:** `v0.1.0-m1` (`main` merge commit `49a430c353e31d836c17402f99234600ef684117`; annotated tag `v0.1.0-m1` published)  
**Verified Code & Test Commit:** `ea1b282a53464a188d411818adc32c449f00dc40`  
**Assessment Date:** 2027-01-01

## 1. Automated Scans & Supply Chain

- **`pnpm audit --audit-level=high`:** **0 vulnerabilities** (local & `Security CI` `53119673757` / `53119679168`).
- **`pip-audit --strict` (`apps/api/requirements.lock`, `workers/self-hosted-agent/requirements.lock`):** **0 vulnerabilities**.
- **Trivy `fs` (`vuln,secret,misconfig`, `CRITICAL,HIGH`, `exit-code: "1"`):** **PASS**.
- **Trivy `image` (`CRITICAL,HIGH`, `ignore-unfixed: true`, enforced across all 5 images):** `api`, `worker`, `reference-task`, `self-hosted-agent`, `web` — **ALL 5 PASS**, **zero `.trivyignore` files**, `trivy-action` SHA-pinned (`ed142fd0673e97e23eac54620cfb913e5ce36c25`), unused runtime `npm`/`pip`/`setuptools`/`wheel`/`ensurepip` stripped, all base images pinned to 64-hex `@sha256:` digests.

## 2. Independent Closure Audit & Security Hardening (`85d24c8` → `ea1b282`)

An independent adversarial review audited the complete closure diff:

- **Initial Independent Review (`REQUEST CHANGES`):** Identified 2 Medium findings (`[M1]` post-commit `db.refresh(sf)` `InvalidRequestError` race in `files.py:275`; `[M2]` unordered bulk `UPDATE eda_jobs` in `worker_heartbeat` risking PostgreSQL `40P01` deadlock with `recover_stale_jobs_and_workers` across multiple active jobs) plus 4 Low nits.
- **Remediation & Re-Review (`PASS`):** Removed post-commit `db.refresh(sf)` / `db.refresh(project)`, replaced `worker_heartbeat` bulk job update with deterministic `SELECT ... ORDER BY eda_jobs.id ASC FOR UPDATE`, fixed all 4 Low items (`job_executor.py` empty/whitespace log skip + `build_auth_headers`, `event_bus.py` unused arg removal, `projects.py`), added regression tests for every fix, re-ran full local suites (`175` pytest + `18` Vitest + static/audit/build checks), and verified independent reviewer verdict **`PASS`**.

## 3. Security Controls Implemented & Verified

- **Manifest & Container Execution Integrity (`workers/reference-worker`, `workers/common`):** Authoritative `E == A` normalized path-set equality, duplicate path collision rejection, strict 64-hex SHA-256 regex checks, explicit empty-manifest verification, symlink & traversal escape prevention in both `safe_join_within` and `os.walk(..., followlinks=False)`, redacted exception/URL logging, and zero artifact emission on failure.
- **Worker Ownership & HTTP ABA Fencing (`apps/api`, `workers/self-hosted-agent`):** Server-derived HMAC `X-Job-Fencing-Token` enforced across file download, event append, status update, and artifact upload (`409 STALE_JOB_LEASE` + `409 JOB_TERMINAL` guards), `OFFLINE`/`DRAINING` claim block, and background lease-renewal heartbeat.
- **Tenant & Authorization Isolation:** Under-lock RBAC & project-ownership re-checks in `upload_revision_file` and `seal_revision`, non-locking RBAC precheck in `delete_project`, strict `PRIVATE` project WebSocket isolation via `vlsi:project:{project_id}`, and tenant-scoped `/workers/recover`.
- **Production Configuration & CSRF Hardening (`config.py`, `main.py`, `dependencies.py`):** Removed `X-Worker-Token` CSRF header bypass & CORS allowance; disabled OpenAPI/Swagger/ReDoc in `env="production"`; enforced JWT entropy & placeholder rejection, non-eager Celery, Redis bus, `docker` execution mode, non-dev Redis/S3 credentials, and no wildcard `"*"` hosts/CORS in `validate_production_safety()`.
- **Database Concurrency & Race Handling:** Deterministic `Worker -> EdaJob ORDER BY id ASC` lock ordering across recovery and heartbeats, savepoint conflict recovery for concurrent `uq_job_project_idempotency` inserts, clean `409` handling on unique-constraint races, and `Artifact.content_type` length clamping (`[:128]`).

## 4. Residual Non-Blocking Risks (M2 / Pre-Production)

- **M1 Scope Boundary:** Real EDA engines (`core/`, `engines/`) remain unimplemented M2–M6 boundaries; no tapeout, fabrication, or full production-readiness claims apply.
- `ReadTimeoutError` after server-side S3 PUT commit leaves `state["put_ok"] = False` without speculative delete; non-`delete_project` upload/artifact cleanup failures log warnings without durable outbox replay.
- `worker_upload_artifact` permits 0-byte uploads and `b"".join(chunks)` has transient 2× memory peak; short M1 `cloud-worker` tasks lack an in-process lease-renewal thread (needed for long M2+ EDA jobs > 120s).
- `audit_logs` has no PostgreSQL append-only trigger; `/auth/*` rate limiting, `/metrics` auth, `EventBus` post-commit outbox, `requirements-dev.lock` CI audit + relocating `pip_audit` to dev lock, and SHA-pinning remaining `actions/*@v4` tags in `frontend-ci.yml` / `corepack@latest` in `Dockerfile.web` remain pre-production hardening items.
