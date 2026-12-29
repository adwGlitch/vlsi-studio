# M1 Engineering Specification — Foundation & Infrastructure

**Release Target:** `v0.1.0-m1`  
**Milestone Scope:** M1-B1 through M1-B12 (strictly foundation, no mocked EDA engines).

## Scope Boundaries

### Delivered in M1

- Monorepo workspace (pnpm + Python pyproject) with shared TypeScript types, API client, and dark IDE UI primitives.
- FastAPI control plane (`/api/v1`) with PostgreSQL/SQLAlchemy 2.0/Alembic schema (13 required tables + `auth_sessions`).
- Argon2id + HTTP-only cookie sessions with rotating refresh tokens, CSRF checks, and 4-role RBAC.
- Immutable sealed design revisions (`OPEN` -> `SEALED`) with canonical SHA-256 manifests.
- S3/MinIO storage abstraction (plus explicit local dev fallback) with server-generated keys, streaming size limits, and SHA-256 verification.
- Celery/Redis job orchestration with validated lifecycle state machine, idempotency, retries, timeouts, and stale worker recovery.
- Deterministic `REFERENCE` (`manifest_digest`) task executor and hardened Docker image definition.
- Independent outbound-polling self-hosted worker agent (`workers/self-hosted-agent`).
- Real-time authenticated WebSocket streams.
- Next.js dark engineering IDE featuring functional Dashboard, Projects workbench (revisions, file explorer, read-only Monaco viewer, job monitor, artifact preview), Settings, and 9 honestly labeled planned module views.
- CI workflows (Frontend, Backend, Infrastructure, Security) and architectural documentation.

### Intentionally Deferred to M2+

- Live HDL compilation, linting, simulation (Icarus Verilog, Verilator), waveform viewer.
- Logic synthesis and mapping (Yosys), formal verification (SymbiYosys).
- Physical design (OpenROAD, OpenLane 2 / LibreLane), DRC/LVS & GDSII/OASIS viewers (KLayout, Magic).
- VLSI-IR optimization passes, STA/power analytics, and Silicon AI.
