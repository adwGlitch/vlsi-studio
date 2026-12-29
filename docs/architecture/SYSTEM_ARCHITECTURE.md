# VLSI Studio — System Architecture (M1 Foundation)

## Overview

VLSI Studio is a web-based Digital ASIC Electronic Design Automation (EDA) platform designed around a strict control-plane / execution-plane separation and hybrid deployment (cloud workers + self-hosted institutional worker agents).

```mermaid
flowchart LR
  Browser["Next.js Web IDE\n(apps/web)"] -- "REST + HTTP-only Cookies\nWebSockets (/api/v1/ws/*)" --> API["FastAPI Control Plane\n(apps/api)"]
  API --> PG[("PostgreSQL 16\nMetadata + Revisions + Audit")]
  API --> Redis[("Redis 7\nCelery Broker + Event Bus")]
  API --> S3[("MinIO / S3\nSource Files + Artifacts")]
  Redis --> CW["Cloud Worker\n(Celery + Reference Task)"]
  CW --> S3
  CW --> PG
  SHA["Self-Hosted Worker Agent\n(Outbound HTTPS/HTTP Polling)"] -- "X-Worker-Token\nZero Inbound Ports" --> API
  SHA --> Docker["Hardened Container Runtime\n(--network none, --read-only)"]
```

## Architectural Boundaries

1. **Presentation Layer (`apps/web`, `packages/ui`, `packages/api-client`, `packages/shared-types`)**
   - Strictly separated from backend logic and database concerns.
   - Communicates exclusively with `/api/v1` using typed Zod-validated contracts and HTTP-only cookie sessions.
   - Contains zero authentication tokens in `localStorage` or `sessionStorage`.
2. **Control Plane (`apps/api`)**
   - FastAPI modular application enforcing authentication, RBAC (`OWNER`, `ADMIN`, `ENGINEER`, `VIEWER`), CSRF headers, request correlation IDs, audit logging, and strict error envelopes.
   - Owns PostgreSQL metadata, immutable design revision sealing, server-generated S3/MinIO object keys, job state machine validation, and authenticated WebSocket event fan-out.
3. **Execution Plane (`workers/*`)**
   - Cloud workers consume queued reference jobs via Celery + Redis.
   - Self-hosted worker agents run inside customer/institutional firewalls using outbound polling authenticated via SHA-256-hashed `X-Worker-Token` credentials.
   - In M1, only the deterministic `REFERENCE` (`manifest_digest`) task executes. Arbitrary user-supplied shell commands are strictly rejected.
4. **Domain Core & Open-Source Engine Adapters (`core/*`, `engines/*`)**
   - `core/vlsi-ir` establishes the versioned intermediate representation schema boundary for M2+.
   - `engines/*` defines unified `EngineAdapter` contracts wrapping proven open-source EDA tools (Yosys, OpenROAD, OpenLane 2/LibreLane, Icarus Verilog, Verilator, SymbiYosys, KLayout, Magic VLSI) without vendoring upstream repositories.

## Security Model

- Argon2id password hashing; short-lived JWT access tokens + rotating revocable server-side refresh sessions.
- Defense-in-depth CSRF protection (`SameSite=Lax` + `X-Requested-With: VLSI-Studio`).
- Strict tenant isolation: every project, revision, file, job, artifact, and WebSocket connection verifies effective project/org RBAC.
- Server-generated object keys eliminate arbitrary storage path attacks.
- Automatic secret redaction in structured JSON logs, audit log details, and job event streams.
