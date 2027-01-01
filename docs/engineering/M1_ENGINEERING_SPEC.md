# M1 Engineering Specification — Foundation & Infrastructure

**Release Target:** `v0.1.0-m1`  
**Milestone Scope:** M1-B1 through M1-B12 (strictly foundation, no mocked EDA engines).

## Scope Boundaries

### Delivered in M1

- Monorepo workspace (pnpm + Python pyproject) with shared TypeScript types, API client, and dark IDE UI primitives.
- FastAPI control plane (`/api/v1`) with PostgreSQL/SQLAlchemy 2.0/Alembic schema (13 required tables + `auth_sessions`).
- Argon2id + HTTP-only cookie sessions with rotating refresh tokens, CSRF checks, and 4-role RBAC.
- Immutable sealed design revisions (`OPEN` -> `SEALED`) with canonical SHA-256 manifests.
- S3/MinIO storage abstraction (plus explicit local dev fallback) with server-generated keys, streaming size limits, SHA-256 verification, parent→child upload/seal/delete lock ordering (`projects` `FOR SHARE`/`FOR UPDATE` → `design_revisions` `FOR UPDATE`), and durable post-commit project deletion cleanup backed by append-only `audit_logs` (`project.storage_cleanup_pending` / `completed` / `failed`) with bounded exponential-backoff replay and key-prefix enforcement.
- Celery/Redis job orchestration with validated lifecycle state machine, single-owner `_atomic_claim_job` + ABA fencing, SQL-side worker eligibility filtering (`SKIP LOCKED`), idempotency, retries (`claimed_at`/`started_at` reset), timeouts, tenant-scoped `POST /workers/recover`, and dedicated `celery-beat` automatic stale-job recovery with Redis Lua lock and `GET /api/v1/health/recovery`.
- Deterministic `REFERENCE` (`manifest_digest`) task executor and hardened Docker image definition.
- Independent outbound-polling self-hosted worker agent (`workers/self-hosted-agent`).
- Real-time authenticated WebSocket streams.
- Next.js dark engineering IDE featuring functional Dashboard, Projects workbench (revisions, file explorer, read-only Monaco viewer, job monitor, artifact preview), Settings, and 9 honestly labeled planned module views.
- CI workflows (Frontend, Backend incl. live PG 16 concurrency, Infrastructure incl. live MinIO delete & `celery-beat` auto-recovery, Security incl. Trivy `fs` + 5 images) and architectural documentation.

### Storage Cleanup Semantics & Recovery Limitations

- `DELETE /api/v1/projects/{id}` commits DB cascade deletion and `project.storage_cleanup_pending` atomically **before** deleting any S3/local objects so rollbacks never leave live DB records pointing to missing blobs.
- Post-commit partial storage failures record `project.storage_cleanup_failed` and are retried by `replay_pending_storage_cleanups` (`max_attempts=10`, exponential backoff `30s..3600s`, least-attempted ordering so failing cleanups cannot starve newer ones, malformed `failed_keys` ignored, monotonic intersection, prefix check `orgs/{org_id}/projects/{project_id}/`). Cleanups exceeding 10 failures remain logged in `audit_logs` for operator inspection.
- No production, hardware, or fabrication readiness is claimed in M1.

### Intentionally Deferred to M2+

- Live HDL compilation, linting, simulation (Icarus Verilog, Verilator), waveform viewer.
- Logic synthesis and mapping (Yosys), formal verification (SymbiYosys).
- Physical design (OpenROAD, OpenLane 2 / LibreLane), DRC/LVS & GDSII/OASIS viewers (KLayout, Magic).
- VLSI-IR optimization passes, STA/power analytics, and Silicon AI.
