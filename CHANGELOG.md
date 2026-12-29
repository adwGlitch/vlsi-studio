# Changelog

All notable changes to **VLSI Studio** are documented in this file.
Format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and Semantic Versioning.

## [Unreleased — 0.1.0-m1 Release Candidate] — 2026-12-29

### Status

**Release tag `v0.1.0-m1` is NOT yet created.** Application, Playwright E2E, dependency audits, and static security gates passed locally, while live Docker Compose, PostgreSQL 16 trigger execution, Redis/Celery broker delivery, MinIO S3 verification, Docker container isolation, Trivy container scan, and GitHub Actions CI run remain pending on a Docker-enabled runner.

### Added

- **Monorepo foundation:** pnpm workspace (`apps/web`, `packages/{ui,shared-types,api-client}`), unified `pyproject.toml`, Docker Compose stack (`postgres`, `redis`, `minio`, `minio-init`, `api`, `cloud-worker`, `web`), 4 GitHub Actions workflows, and `.gitattributes` LF normalization.
- **Backend control plane (`apps/api`):** FastAPI `/api/v1` API, SQLAlchemy 2.0 + Alembic migration (`0001_m1_initial_schema.py` with 13 required tables + `auth_sessions`), Argon2id password hashing, HTTP-only cookie JWT + rotating revocable refresh tokens, CSRF header enforcement, 4-role RBAC (`OWNER`, `ADMIN`, `ENGINEER`, `VIEWER`), immutable sealed design revisions with canonical SHA-256 manifests, S3/MinIO + SHA-256-sharded local dev storage backend, state-machine-validated EDA jobs, idempotency keys, retries/timeouts/crash recovery, authenticated WebSockets, redacted structured logging, `audit_logs`, `/health`, `/health/ready`, `/metrics`, and exported OpenAPI 3.1 schema.
- **Hybrid execution plane (`workers/*`):** Shared security utilities (`workers/common`), Celery cloud worker (`workers/cloud-worker`), deterministic allowlisted `manifest_digest` reference task (`workers/reference-worker`), and outbound-only self-hosted agent (`workers/self-hosted-agent`) with `X-Worker-Token` auth, `psutil` resource telemetry, hardened Docker runtime flags, and explicit `restricted_local` dev fallback.
- **Web IDE (`apps/web`):** Next.js 15 dark engineering IDE with Login/Register, Dashboard, Projects listing & workbench (revisions, sealing, file upload, read-only Monaco SystemVerilog inspector, live WebSocket job monitor, artifact preview/download), Settings & Governance (profile, orgs/RBAC, worker provisioning, PDK registry, audit log, live health), and 9 honestly labeled planned M2–M6 workbench pages.
- **Core & open-source engine boundaries:** `core/vlsi-ir` schema contract, `engines/common` `EngineAdapter` interface & catalog covering Yosys, OpenROAD, OpenLane 2/LibreLane, Icarus Verilog, Verilator, SymbiYosys, KLayout, and Magic VLSI (zero vendored upstream source trees).
- **Documentation & ADRs:** System/worker architecture, DB schema, API spec, M1 engineering spec, dev setup, open-source EDA inventory, ADRs 001–005, and `THIRD_PARTY_NOTICES.md`.
- **Automated tests:** Pytest unit/API/worker/agent/integration/security/performance suite, Vitest unit tests, and Playwright E2E suite with 6 verified UI screenshots.

### Security

- Upgraded `next` & `eslint-config-next` (`15.2.4 → 15.5.31`), `eslint` (`9.22.0 → 9.39.5`), `vitest` (`3.0.9 → 5.1.2`), and `zod` (`3.24.2 → 4.6.7`), plus transitive overrides for `postcss`, `sharp`, `dompurify`, `parse5`, and `@eslint/plugin-kit`, clearing 7 critical / 21 high / 26 moderate / 3 low `pnpm audit` advisories to **0 known vulnerabilities**.
- Confirmed `pip-audit -r apps/api/requirements.lock --strict` reports **0 known vulnerabilities**.
- Hardened `.github/workflows/security.yml` to fail on high/critical findings (`pnpm audit`, `pip-audit`, Trivy `exit-code: "1"`).
- Fixed `redact_sensitive_text` regex order so `Authorization: Bearer <token>` redacts the token completely.

### Fixed

- Added Tailwind v4 `@source "../../../../packages/ui/src";` directive in `apps/web/src/app/globals.css` after Playwright visual inspection revealed monorepo UI package utility classes were not scanned.
- Sharded `LocalStorageBackend` paths by SHA-256 of the validated server key to avoid Windows `MAX_PATH` errors.
- Added fast-fail `retry=False` and memory-mode guard in `enqueue_reference_job` so API requests never hang when Redis is unreachable.
