# VLSI Studio — M1 Release Report (`v0.1.0-m1` Candidate)

**Repository:** https://github.com/adwGlitch/vlsi-studio.git  
**Date:** 2026-12-29  
**Release Decision:** **HOLD — Release Candidate Published; `v0.1.0-m1` Tag Deferred Pending Live Docker/PG/Redis/MinIO & CI Verification**

## 1. Release Gate Evaluation

| Gate Requirement                                                               | Status              | Evidence                                                                                            |
| ------------------------------------------------------------------------------ | ------------------- | --------------------------------------------------------------------------------------------------- |
| Required application tests pass (Pytest, Vitest, Ruff, Pyright, ESLint, TSC)   | **PASS**            | See [M1_TEST_REPORT.md](M1_TEST_REPORT.md)                                                          |
| Production builds pass (`next build` 15.5.31)                                  | **PASS**            | Compiled in 5.3s, exit 0                                                                            |
| Playwright critical workflows pass (incl. RBAC & artifact SHA-256)             | **PASS**            | `1 passed (9.7s, PW_EXIT=0)`; 6 real screenshots verified                                           |
| Security checks have no unresolved critical/high findings                      | **PASS (local)**    | `pnpm audit`: 0 vulns; `pip-audit`: 0 vulns; 0 secrets in 174 tracked files. Trivy pending on CI.   |
| Documentation accurate & updated                                               | **PASS**            | Architecture, ADRs, API OpenAPI, DB schema, EDA inventory, changelog, test/security/release reports |
| Live PostgreSQL 16 migrations + immutable trigger                              | **PENDING**         | Docker/PostgreSQL not installed on host; configured in `.github/workflows/backend.yml`              |
| Live Redis 7 & Celery worker delivery                                          | **PENDING**         | Redis not installed on host; configured in `docker-compose.yml` & CI                                |
| Live MinIO S3 upload & download                                                | **PENDING**         | MinIO not installed on host; configured in `docker-compose.yml`                                     |
| Docker execution isolation (`--network none`, `--read-only`, `--cap-drop ALL`) | **PENDING**         | Docker daemon not installed on host; implemented & reviewed in `container_manager.py`               |
| Trivy container/filesystem scan & GitHub Actions CI pass                       | **PENDING**         | Runs automatically after push to GitHub                                                             |
| Remote `main` & `develop` branches verified                                    | **See Final Reply** | Verified via `git ls-remote origin` after push                                                      |

## 2. Why `v0.1.0-m1` Is Held (Not Tagged Yet)

Per release engineering policy, a tag must never certify unverified capabilities. While **every application-level, browser E2E, visual screenshot, static security, and dependency audit gate passed cleanly** after fixing critical npm advisories and the Tailwind v4 `@source` bug, the following still require a Docker-enabled runner / GitHub Actions execution:

1. `docker compose up --build` (all 7 services + all 5 Dockerfiles)
2. Alembic migrations + `trg_design_revisions_immutable` SQL trigger on live **PostgreSQL 16**
3. End-to-end **Redis 7 + Celery** task dispatch & WebSocket Pub/Sub fan-out
4. Live **MinIO** S3 upload/download & bucket initialization
5. Real container-isolated reference job execution (`isolation_mode="docker"`)
6. **Trivy** container/filesystem scan + immutable base image `@sha256:` digest pinning

## 3. Artifacts & Companion Reports

- [CHANGELOG.md](CHANGELOG.md)
- [M1_TEST_REPORT.md](M1_TEST_REPORT.md)
- [M1_SECURITY_REPORT.md](M1_SECURITY_REPORT.md)
- [docs/engineering/OPEN_SOURCE_EDA_INVENTORY.md](docs/engineering/OPEN_SOURCE_EDA_INVENTORY.md)
- Screenshots: `docs/engineering/screenshots/01-login.png` .. `06-synthesis-planned.png`

## 4. Path to Tagging `v0.1.0-m1`

1. Inspect GitHub Actions results on `develop` across all 4 workflows (`Frontend CI`, `Backend CI`, `Infrastructure CI`, `Security CI`).
2. On a Docker-enabled machine, run `docker compose up --build`, execute `tests/e2e/m1_smoke.spec.ts`, verify PostgreSQL trigger blocks `UPDATE`/`DELETE` on a `SEALED` revision, verify MinIO object storage and Redis/Celery worker task delivery, and run one container-isolated reference job.
3. Pin base image `@sha256:` digests in Dockerfiles.
4. Open a PR `develop → main`, merge after green checks, and create annotated tag `v0.1.0-m1`.
5. Only then begin **M2 — RTL Design Studio, Simulation & Synthesis Core**.
