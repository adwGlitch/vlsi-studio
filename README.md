# VLSI Studio

> **Digital ASIC Electronic Design Automation (EDA) Platform — Milestone M1: Foundation & Infrastructure (`v0.1.0-m1`)**

VLSI Studio is a full-stack, hybrid cloud + self-hosted web-based Digital ASIC EDA platform engineered for reproducibility, security, modularity, and integration with proven open-source EDA toolchains.

> **Milestone M1 Status:** This release delivers the complete platform foundation — authentication, multi-tenant RBAC, immutable design revisions, S3/MinIO object storage, asynchronous job orchestration, deterministic reference workers, outbound self-hosted worker agent, real-time WebSocket streaming, dark engineering IDE UI, CI workflows, and architecture documentation. Actual HDL simulation, synthesis, formal verification, physical implementation, and GDSII layout engines are scheduled for M2–M6 and explicitly labeled as **Planned** inside the UI and engine adapters.

---

## Vision & Roadmap

| Milestone | Scope                                                                                                                                               | Status                        |
| --------- | --------------------------------------------------------------------------------------------------------------------------------------------------- | ----------------------------- |
| **M1**    | Foundation & infrastructure, auth/RBAC, immutable revisions, storage, job orchestration, reference worker, self-hosted agent, WebSockets, IDE shell | **In progress (`v0.1.0-m1`)** |
| **M2**    | RTL Design Studio (Monaco + Verilator lint), Icarus Verilog simulation, Yosys synthesis + JSON netlist, VLSI-IR import, waveform viewer             | Planned                       |
| **M3**    | Verification workbench (SymbiYosys formal checks), logic optimization passes                                                                        | Planned                       |
| **M4**    | Physical Design flow (OpenROAD, OpenLane 2 / LibreLane, SKY130 PDK) & Analysis Center                                                               | Planned                       |
| **M5**    | Layout Studio (KLayout, Magic VLSI, GDSII/OASIS WebGL inspection)                                                                                   | Planned                       |
| **M6**    | Silicon AI (artifact-grounded engineering assistance & optimization sweeps)                                                                         | Planned                       |

---

## Architecture

- **Frontend (`apps/web`, `packages/*`)**: Next.js 15 App Router, React 19, TypeScript, Tailwind CSS v4, Monaco Editor (read-only file inspector in M1), React Flow, Three.js, Zustand, Zod, Lucide icons.
- **Control Plane (`apps/api`)**: FastAPI, SQLAlchemy 2.0, Alembic, PostgreSQL 16 (13 required tables + `auth_sessions`), Pydantic v2, Celery 5, Redis 7, WebSockets, boto3 (MinIO/S3).
- **Execution Plane (`workers/*`)**:
  - `cloud-worker` — Celery task worker consuming Redis queues.
  - `reference-worker` — deterministic, harmless `manifest_digest` executor verifying sealed snapshots and emitting checksummed JSON reports (zero arbitrary shell commands).
  - `self-hosted-agent` — independent outbound-polling agent with zero inbound ports, `X-Worker-Token` auth, CPU/RAM/EDA capability probing, hardened Docker execution flags, and local-only private PDK boundaries.
- **Core & Engine Boundaries (`core/*`, `engines/*`)**: Typed `vlsi-ir` schema boundary and unified `EngineAdapter` catalog for Yosys, OpenROAD, OpenLane 2 / LibreLane, Icarus Verilog, Verilator, SymbiYosys, KLayout, and Magic VLSI.

See [SYSTEM_ARCHITECTURE.md](docs/architecture/SYSTEM_ARCHITECTURE.md) and [ADRs](docs/adr/).

---

## Repository Structure

```text
vlsi-studio/
├── apps/
│   ├── web/                  # Next.js 15 dark engineering IDE
│   └── api/                  # FastAPI control plane + Alembic migrations
├── packages/
│   ├── ui/                   # Shared dark-theme React primitives
│   ├── shared-types/         # Shared TS domain contracts + Zod schemas
│   └── api-client/           # Typed REST & WebSocket client
├── core/
│   ├── vlsi-ir/              # Foundational VLSI-IR schema boundary
│   ├── hdl-parser/           # Planned HDL metadata bridge
│   ├── logic-optimizer/      # Planned custom optimization boundary
│   └── analysis/             # Planned timing/power/area analytics boundary
├── engines/
│   ├── common/               # Unified EngineAdapter interface & catalog
│   ├── simulation/           # icarus, verilator (planned M2)
│   ├── synthesis/            # yosys (planned M2)
│   ├── verification/         # symbiyosys (planned M3)
│   ├── physical/             # openroad, openlane (planned M4)
│   └── layout/               # klayout, magic (planned M5)
├── workers/
│   ├── common/               # SHA-256, path confinement, log redaction
│   ├── cloud-worker/         # Celery worker entrypoint
│   ├── reference-worker/     # Deterministic manifest_digest task & Dockerfile
│   └── self-hosted-agent/    # Outbound-only institutional worker agent
├── infrastructure/           # Dockerfiles, Postgres/Redis/MinIO/Prometheus configs
├── docs/                     # Architecture, ADRs, API, DB, setup, EDA inventory
├── tests/                    # Integration, E2E (Playwright), security, perf
└── scripts/                  # Local dev runner & OpenAPI exporter
```

---

## Quick Start

### Docker Compose (Recommended Full Stack)

```bash
cp .env.example .env
docker compose up --build
```

- Web IDE: `http://localhost:3000`
- API OpenAPI Docs: `http://localhost:8000/api/v1/docs`
- MinIO Console: `http://localhost:9001`

### Local Standalone Mode (Without Docker)

See [DEVELOPMENT_SETUP.md](docs/engineering/DEVELOPMENT_SETUP.md) for running FastAPI (SQLite + local storage + memory bus) and Next.js directly on Windows/Linux/macOS.

---

## Licensing & Acknowledgements

VLSI Studio's first-party platform code is licensed under Apache-2.0. Upstream open-source EDA tools referenced by planned engine adapters retain their original licenses (ISC, BSD-3-Clause, Apache-2.0, LGPL-3.0 / Artistic-2.0, GPL-2.0+). See [THIRD_PARTY_NOTICES.md](THIRD_PARTY_NOTICES.md) and [OPEN_SOURCE_EDA_INVENTORY.md](docs/engineering/OPEN_SOURCE_EDA_INVENTORY.md).
