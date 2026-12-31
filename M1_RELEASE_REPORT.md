# VLSI Studio — M1 Release Report (`v0.1.0-m1` Release Candidate)

**Repository:** https://github.com/adwGlitch/vlsi-studio.git  
**Date:** 2026-12-31  
**Verified Code Commit (`develop`):** `3e191718c5863e3e7274035bab53637388bb17a8`  
**Current `main` / `origin/main`:** `517a2c612c117057c73cbdc6cbd992a43822d61b`  
**Release Tag (`v0.1.0-m1`):** **NOT CREATED** (awaiting explicit human approval to merge `develop → main` and tag)  
**Release Decision:** **READY FOR HUMAN APPROVAL — ALL 18 MANDATORY M1 GATES VERIFIED GREEN ON `3e19171`**

> [!NOTE]
> The release-documentation commit updating this report, [M1_TEST_REPORT.md](M1_TEST_REPORT.md), [M1_SECURITY_REPORT.md](M1_SECURITY_REPORT.md), and [CHANGELOG.md](CHANGELOG.md) follows `3e191718c5863e3e7274035bab53637388bb17a8` (Markdown-only changes). Final CI status on the resulting `develop` HEAD must remain green prior to merging into `main`.

## 1. Mandatory Release Gate Evaluation (`3e19171`)

| #   | Gate Requirement                                              | Status   | Evidence                                                                                                                                                                               |
| --- | ------------------------------------------------------------- | -------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| 1   | GitHub `Frontend CI` passes on `develop`                      | **PASS** | Run [52914751017](https://github.com/adwGlitch/vlsi-studio/actions/runs/52914751017) (`completed/success`, `3e19171`)                                                                  |
| 2   | GitHub `Backend CI` passes on `develop`                       | **PASS** | Run [52914751002](https://github.com/adwGlitch/vlsi-studio/actions/runs/52914751002) (`completed/success`, `3e19171`)                                                                  |
| 3   | GitHub `Infrastructure CI` passes on `develop`                | **PASS** | Run [52914751092](https://github.com/adwGlitch/vlsi-studio/actions/runs/52914751092) (`completed/success`, `3e19171`)                                                                  |
| 4   | GitHub `Security CI` passes on `develop`                      | **PASS** | Run [52914751026](https://github.com/adwGlitch/vlsi-studio/actions/runs/52914751026) (`completed/success`, `3e19171`)                                                                  |
| 5   | Docker Compose builds and starts all 7 services               | **PASS** | `Infrastructure CI` Step 5 (`postgres`, `redis`, `minio`, `minio-init`, `api`, `cloud-worker`, `web` healthy; `/api/v1/health/ready` returned `ready` for database, storage, redis)    |
| 6   | PostgreSQL 16 Alembic migrations pass from zero               | **PASS** | `Backend CI` Step 7 (`upgrade head → downgrade base → upgrade head` on `postgres:16-alpine`)                                                                                           |
| 7   | Revision immutability trigger enforced on PostgreSQL 16       | **PASS** | `Backend CI` Step 7 verified `trg_design_revisions_immutable` rejects both `UPDATE` and `DELETE` on `SEALED` rows; `Infrastructure CI` Step 6 verified `DELETE /projects/{id}` → `409` |
| 8   | Redis 7 mandatory auth + Celery dispatch & execution work     | **PASS** | `Infrastructure CI` Step 5 verified unauthenticated `redis-cli ping` returns `NOAUTH`; Step 6 executed live Celery `REFERENCE` job (`redis==6.4.0` + `kombu==5.7.0`) to `SUCCESS`      |
| 9   | MinIO S3 storage upload/download & SHA-256 integrity          | **PASS** | Distroless `chainguard/minio` bucket init (`init_s3_bucket.py`), `Backend CI` Step 8 round-trip, `Infrastructure CI` Step 6 artifact download + lowercase `x-content-sha256` match     |
| 10  | Docker-isolated `reference-worker` job passes                 | **PASS** | `Infrastructure CI` Step 7 executed `vlsi-studio/reference-task:ci` with `isolation_mode="docker"`, `integrity_verified=true`, exact SHA-256 match, exit `0`                           |
| 11  | Container runtime restrictions verified via `docker inspect`  | **PASS** | Verified `User=10001:10001`, `NetworkMode=none`, `ReadonlyRootfs=true`, `CapDrop=["ALL"]`, `no-new-privileges`, `PidsLimit=64`, `Memory=MemorySwap=256 MiB`, `NanoCpus=500000000`      |
| 12  | Trivy scans (`fs` + all 5 images) have zero blocking findings | **PASS** | `Security CI` Steps 8–15 (`fs`: `vuln,secret,misconfig`; images: `api`, `worker`, `reference-task`, `self-hosted-agent`, `web`; zero `.trivyignore` suppression)                       |
| 13  | Base images use verified immutable `@sha256:` digests         | **PASS** | All 5 Dockerfiles, `docker-compose.yml`, and `backend.yml` pin full 64-hex digests (see [M1_SECURITY_REPORT.md](M1_SECURITY_REPORT.md))                                                |
| 14  | Playwright E2E passes against integrated Docker Compose stack | **PASS** | `Infrastructure CI` Step 10 (`completed/success` against live Compose API & Next.js web)                                                                                               |
| 15  | Real browser screenshots captured and stored                  | **PASS** | CI artifact `playwright-e2e-artifacts` (id `18309186457`, `1,038,452` bytes) + 11 local screenshots in `docs/engineering/screenshots/`                                                 |
| 16  | Full regression suite passes                                  | **PASS** | Local `pytest` 15/15, `ruff check .` 0, `pyright` 0, `pnpm typecheck` 0, `eslint` 0, `vitest` 2/2, `prettier --check` 0, `pip-audit --strict` 0; all mirrored green in CI              |
| 17  | Release documentation reflects verified state                 | **PASS** | Updated `M1_RELEASE_REPORT.md`, `M1_TEST_REPORT.md`, `M1_SECURITY_REPORT.md`, `CHANGELOG.md` with exact SHAs, run URLs, and honest gaps                                                |
| 18  | `develop` ready for human-reviewed PR into `main`             | **PASS** | `origin/develop` verified at `3e19171` (pre-docs commit); `origin/main` untouched at `517a2c6`; no tags created                                                                        |

## 2. Critical Bugs Caught & Fixed During M1 Swarm Validation

1. **Docker Hub MinIO removal:** `minio/minio` and `minio/mc` returned 404/401 anonymously. Replaced with signed distroless `chainguard/minio` digest + Python `boto3` `infrastructure/storage/init_s3_bucket.py` + `minio-volume-init` ownership step.
2. **Trivy Action supply-chain tag issue:** `aquasecurity/trivy-action@0.29.0` returned 404; pinned to commit SHA `ed142fd0673e97e23eac54620cfb913e5ce36c25` (`v0.36.0`).
3. **Node 20 vs Vitest 5:** Upgraded `web.Dockerfile` and CI to `node:22-alpine` (`engines.node >=22.0.0`).
4. **Redis auth refusal (`ConnectionError`):** `infrastructure/redis/redis.conf` combined `bind 0.0.0.0` + `protected-mode yes` without `requirepass`. Enabled mandatory `--requirepass "$REDIS_PASSWORD"` with in-container empty-password startup guard, `REDISCLI_AUTH` healthcheck, authenticated URLs, and runtime `NOAUTH` verification.
5. **Celery/Kombu vs `redis-py` incompatibility (caught by live Compose CI!):** `celery==5.7.0` / `kombu==5.7.0` crashed on startup against `redis==5.3.1` with `VersionMismatch: Redis transport requires redis-py versions 6.1.0 or later`. Fixed by aligning `apps/api/pyproject.toml` (`celery[redis]>=5.4,<6`, `redis>=6.4.0,<9`) and `apps/api/requirements.lock` (`redis==6.4.0`, `packaging==26.3`).
6. **Lowercase HTTP header check:** Uvicorn emits lowercase `x-content-sha256`; fixed `Infrastructure CI` Step 6 to normalize header keys case-insensitively.
7. **Unused runtime package managers flagged by Trivy:** Stripped `npm`, `npx`, `corepack`, and `yarn` from the `web` runner stage and stripped `setuptools`, `wheel`, `pip`, and `ensurepip` from all 4 Python runtime images after confirming `setuptools` upgraded to `84.2.1` (past `CVE-2025-47273` fix `78.1.1`) and zero runtime imports exist. Zero `.trivyignore` suppression added.

## 3. Known Limitations & Explicitly Deferred (Not Implemented in M1)

- **No EDA execution engines implemented yet:** Yosys, OpenROAD, OpenLane 2, Icarus Verilog, Verilator, SymbiYosys, KLayout, Magic, and SKY130 PDK flows are registered as metadata boundaries and planned M2–M6 modules only.
- **Compose `cloud-worker` mode:** Runs `VLSI_REFERENCE_EXECUTION_MODE=restricted_local` in-process (no Docker socket mounted into `cloud-worker`); Docker-isolated execution is verified via the standalone `vlsi-studio/reference-task` container in CI Step 7.
- **`ContainerManager` end-to-end CI test:** `workers/self-hosted-agent/agent/container_manager.py` is unit-tested and reviewed; CI Step 7 tests equivalent `docker create` flags directly rather than running the full `self-hosted-agent` daemon against the API.
- **Hardening backlog (tracked for M2 / pre-production):** `/auth/refresh` row-level locking & replay-chain revocation; extending `validate_production_safety()` to `staging`, `s3_use_ssl=False`, `s3_access_key="minioadmin"`, `localhost` CORS/hosts, Redis dev password, and `restricted_local`; authenticating `/api/v1/metrics` and restricting OpenAPI docs in prod; removing `pip_audit`/`pip_api` from `apps/api/requirements.lock` (move to dev lock); adding `cloud-worker` healthcheck; pinning remaining `@v4` action tags in `frontend.yml` and `infrastructure.yml` `upload-artifact`; updating actions to Node 24 when upstream releases land; and waiting for async member/audit/project fetches before capturing `05-settings.png` and `09-mobile-project.png` locally.

## 4. Commit History Summary (`main..3e19171`)

- `517a2c6` (`main`, `origin/main`): repository baseline
- `7c443fd` → `3740bc2`: repository foundation
- `5229ae5` → `e3eb897`: job orchestration & reference worker
- `ce61e5d` → `950df63`: self-hosted worker agent
- `f22c5f3` → `05e5f14`: FastAPI control plane, DB schema, auth, RBAC, storage
- `9ecacbb` → `3b518a3`: shared TS packages & Next.js 15 dark IDE
- `8417dc1` → `8d765c4`: architecture docs, ADRs, OpenAPI spec, test suites
- `8a752a2` → `59d4e27`: npm advisory remediation, Tailwind v4 `@source`, initial Playwright screenshots
- `e6c85b3` → `dd4f8f8`: CI lockfile regeneration, Chainguard MinIO, Trivy SHA pin, Compose & UI fixes
- `db88f0f` → `714a997`: patched base digests & Prettier fix
- `764fc34` → `5bfa0d2`: Node 22 upgrade, `wheel`/`jaraco.context` patch, Compose diagnostics
- `26c23e4` → `3974ba2`: `ensurepip/_bundled` removal & consolidated Trivy/health diagnostics
- `ac48542` → `812a151`: Redis password auth, `web` runtime `npm` removal, `setuptools` inspection
- `76a81c4` → `604b393`: runtime `pip`/`setuptools`/`wheel`/`ensurepip` removal & header fix
- `9cca94c` → `3e19171`: `redis-py==6.4.0` + `packaging==26.3`, Redis empty-password guard & `NOAUTH` check, `ruff` fix

## 5. Companion Reports & Evidence

- [CHANGELOG.md](CHANGELOG.md)
- [M1_TEST_REPORT.md](M1_TEST_REPORT.md)
- [M1_SECURITY_REPORT.md](M1_SECURITY_REPORT.md)
- [docs/engineering/OPEN_SOURCE_EDA_INVENTORY.md](docs/engineering/OPEN_SOURCE_EDA_INVENTORY.md)
- Live CI Playwright screenshots artifact: `playwright-e2e-artifacts` (id `18309186457` on run [52914751092](https://github.com/adwGlitch/vlsi-studio/actions/runs/52914751092))
- Local screenshots: `docs/engineering/screenshots/` (11 PNG files)

## 6. Next Action (Requires Explicit Human Approval)

1. Confirm all 4 CI workflows remain green on the final `develop` HEAD (after this docs commit).
2. Open and review the PR `develop → main`.
3. Only after explicit human approval: merge PR into `main`, create annotated tag `v0.1.0-m1`, push the tag, and verify remote state.
4. Only after `v0.1.0-m1` is tagged: begin **M2**.
