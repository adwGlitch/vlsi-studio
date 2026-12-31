# Changelog

All notable changes to **VLSI Studio** are documented in this file.
Format follows [Keep a Changelog](https://keepachangelog.com/en/1.1.0/) and Semantic Versioning.

## [Unreleased — 0.1.0-m1 Release Candidate] — 2026-12-31

### Status

**All 18 mandatory M1 release gates passed on commit `3e191718c5863e3e7274035bab53637388bb17a8`** across `Frontend CI`, `Backend CI`, `Infrastructure CI`, and `Security CI`. Release tag `v0.1.0-m1` is **NOT yet created** and awaits explicit human approval to merge `develop → main`.

### Added

- **Monorepo foundation:** pnpm workspace (`apps/web`, `packages/{ui,shared-types,api-client}`), unified `pyproject.toml`, root Apache-2.0 `LICENSE`, `.dockerignore`, `.gitattributes`, Docker Compose 7-service stack, and 4 GitHub Actions workflows.
- **Backend control plane (`apps/api`):** FastAPI `/api/v1` API, SQLAlchemy 2.0 + Alembic (`0001_m1_initial_schema.py` with 13 required tables + `auth_sessions` and PostgreSQL `trg_design_revisions_immutable` trigger), Argon2id password hashing, HTTP-only cookie JWT + rotating revocable refresh tokens, CSRF enforcement, 4-role RBAC, immutable sealed design revisions with SHA-256 manifests, S3/MinIO + SHA-256-sharded local dev storage, `init_s3_bucket.py`, validated EDA job state machine, idempotency keys, retries/timeouts/crash recovery, authenticated WebSockets with `Origin` check, redacted structured logging, `audit_logs`, `/health`, `/health/ready`, `/metrics`, and OpenAPI 3.1 schema.
- **Hybrid execution plane (`workers/*`):** Shared security utilities (`workers/common`), Celery cloud worker (`workers/cloud-worker`), deterministic allowlisted `manifest_digest` reference task (`workers/reference-worker`), and outbound-only self-hosted agent (`workers/self-hosted-agent`) with `X-Worker-Token` auth, `psutil` telemetry, hardened Docker runtime flags, and explicit `restricted_local` dev fallback.
- **Web IDE (`apps/web`):** Next.js 15 dark engineering IDE with Login/Register, Dashboard, Projects listing & workbench (revisions, sealing, file upload, read-only Monaco SystemVerilog inspector, live WebSocket job monitor, artifact preview/download), Settings & Governance (profile, orgs/RBAC, worker provisioning, PDK registry, audit log, live health), and 9 honestly labeled planned M2–M6 workbench pages.
- **Core & open-source engine boundaries:** `core/vlsi-ir` schema contract, `engines/common` `EngineAdapter` catalog covering Yosys, OpenROAD, OpenLane 2/LibreLane, Icarus Verilog, Verilator, SymbiYosys, KLayout, and Magic VLSI (zero vendored upstream source trees).
- **Documentation & ADRs:** Architecture, DB schema, API spec, M1 engineering spec, dev setup, open-source EDA inventory, ADRs 001–005, `THIRD_PARTY_NOTICES.md`, and release/test/security reports.
- **Automated tests & CI verification:** Pytest suite, Vitest unit tests, Playwright E2E suite (passing locally and live against Docker Compose in CI run `52914751092`), live PostgreSQL 16 trigger test, live Redis 7 `NOAUTH` + MinIO S3 verification, hardened Docker `HostConfig` verification, and Trivy `fs` + 5-image scans.

### Security

- Upgraded `next`/`eslint-config-next` (`15.2.4 → 15.5.31`), `eslint` (`9.22.0 → 9.39.5`), `vitest` (`3.0.9 → 5.1.2`), `zod` (`3.24.2 → 4.6.7`), `node:22-alpine`, plus transitive `pnpm.overrides`, clearing 7 critical / 21 high / 26 moderate / 3 low `pnpm audit` advisories.
- Pinned all 5 Dockerfiles, `docker-compose.yml`, and `backend.yml` to immutable `@sha256:` image digests, replaced removed Docker Hub `minio/minio` & `minio/mc` with signed distroless `chainguard/minio` + Python `boto3` init script, and pinned `trivy-action` to commit SHA `ed142fd0673e97e23eac54620cfb913e5ce36c25` (`v0.36.0`).
- Enabled mandatory Redis `--requirepass "$REDIS_PASSWORD"` with in-container empty-password guard and runtime `NOAUTH` verification in CI.
- Hardened runtime images by stripping unused `npm`/`npx`/`corepack`/`yarn` from `web` runner stage and uninstalling `setuptools`/`wheel`/`pip`/`ensurepip` from all 4 Python runtime images (zero `.trivyignore` suppression).
- Hardened `redact_sensitive_text` for `Authorization: Bearer` headers and JSON-quoted secret keys.
- Passed `pnpm audit`, `pip-audit --strict` (API & agent), Trivy `fs` (`vuln,secret,misconfig`), and Trivy `image` scans across all 5 images (`Security CI` run `52914751026`).

### Fixed

- Aligned `apps/api/pyproject.toml` (`celery[redis]>=5.4,<6`, `redis>=6.4.0,<9`) and `apps/api/requirements.lock` (`redis==6.4.0`, `packaging==26.3`) after live Compose CI caught `kombu==5.7.0` raising `VersionMismatch` against `redis==5.3.1`.
- Regenerated UTF-8 LF Python lockfiles without `pywin32` and added `workers/self-hosted-agent/requirements.lock`.
- Returned HTTP `409` on `DELETE /projects/{id}` when sealed revisions or job history exist instead of PostgreSQL trigger `500`.
- Fixed case-insensitive `x-content-sha256` header check in `Infrastructure CI` Step 6.
- Added Tailwind v4 `@source "../../../../packages/ui/src";`, sticky sidebar, responsive mobile drawer, `Select` width, `Inspect` error handling, and `scripts/run_local_api.py` docstring wrap (`ruff check .` exit 0).
- Sharded `LocalStorageBackend` paths by SHA-256 and added Redis fast-fail guard in `enqueue_reference_job`.
