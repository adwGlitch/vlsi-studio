# VLSI Studio — M1 Test Report

**Target Release:** `v0.1.0-m1` (Release Candidate — tag NOT created; awaiting human PR approval)  
**Verified Code Commit:** `3e191718c5863e3e7274035bab53637388bb17a8`  
**Test Date:** 2026-12-31  
**Environments:**

- **GitHub Actions `ubuntu-latest`:** Docker Engine, Docker Compose, PostgreSQL `16-alpine`, Redis `7.4-alpine`, distroless `chainguard/minio`, Node `22`, Python `3.11`, Chromium via Playwright `1.66.1`, Trivy (`v0.36.0`).
- **Local Windows host (PowerShell 5.1):** Node `v26.13.0`, pnpm `10.33.0`, Python `3.11.9` (`.venv`) — Docker/PostgreSQL/Redis/MinIO/Trivy not installed locally.

## 1. GitHub Actions CI Matrix (`3e191718c5863e3e7274035bab53637388bb17a8`)

| Workflow          | Run ID & Link                                                                    | Conclusion | Verified Steps                                                                                                                                                                                                                                                                                                         |
| ----------------- | -------------------------------------------------------------------------------- | ---------- | ---------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Frontend CI       | [52914751017](https://github.com/adwGlitch/vlsi-studio/actions/runs/52914751017) | **PASS**   | Frozen install, Prettier format check, ESLint (`--max-warnings 0`), TypeScript typecheck, Vitest `5.1.2`, Next.js `15.5.31` Linux standalone build                                                                                                                                                                     |
| Backend CI        | [52914751002](https://github.com/adwGlitch/vlsi-studio/actions/runs/52914751002) | **PASS**   | Pinned runtime+dev lock installs (`redis==6.4.0`), Chainguard MinIO startup, Alembic `upgrade head → downgrade base → upgrade head` + PG 16 immutability trigger, live Redis 7 + MinIO S3 SHA-256, Ruff, Pyright, Pytest                                                                                               |
| Infrastructure CI | [52914751092](https://github.com/adwGlitch/vlsi-studio/actions/runs/52914751092) | **PASS**   | `docker compose config --quiet`, standalone worker builds, full 7-service Compose stack + Redis `NOAUTH`, live Celery+Redis+PG+MinIO pipeline + `DELETE /projects` `409` + lowercase `x-content-sha256`, hardened Docker `reference-worker` `HostConfig` + execution, Playwright E2E + artifact upload, clean teardown |
| Security CI       | [52914751026](https://github.com/adwGlitch/vlsi-studio/actions/runs/52914751026) | **PASS**   | `pnpm audit --audit-level=high`, `pip-audit --strict` (API & agent), Trivy `fs` (`vuln,secret,misconfig`), all 5 Docker builds, Trivy `image` scan + enforcement across `api`, `worker`, `reference-task`, `self-hosted-agent`, `web`                                                                                  |

_(Non-blocking warnings across all 4 workflows: GitHub Actions Node.js 20 action deprecation notices forcing Node.js 24 execution.)_

## 2. Local Regression Results

| Suite / Check                                    | Tool                                               | Result            | Notes                                                                                  |
| ------------------------------------------------ | -------------------------------------------------- | ----------------- | -------------------------------------------------------------------------------------- |
| Backend, worker, agent, integration & security   | `.venv\Scripts\python.exe -m pytest -q`            | **PASS (15/15)**  | 16.45s on `redis==6.4.0` & `packaging==26.3`; 1 upstream `StarletteDeprecationWarning` |
| Python lint (entire repo incl. `scripts/`)       | `.venv\Scripts\ruff.exe check .`                   | **PASS (exit 0)** | Fixed E501 on `scripts/run_local_api.py:1`                                             |
| Python static typing                             | `.venv\Scripts\pyright.exe`                        | **PASS (exit 0)** | `0 errors, 0 warnings, 0 informations`                                                 |
| Python dependency audit                          | `pip-audit -r apps/api/requirements.lock --strict` | **PASS (exit 0)** | `No known vulnerabilities found` (post `redis==6.4.0` / `packaging==26.3`)             |
| TypeScript monorepo typecheck                    | `pnpm typecheck`                                   | **PASS (exit 0)** | Clean across `shared-types`, `ui`, `api-client`, `apps/web`                            |
| Frontend ESLint                                  | `pnpm --filter @vlsi-studio/web lint`              | **PASS (exit 0)** | `eslint . --max-warnings 0`                                                            |
| Frontend unit tests                              | `pnpm --filter @vlsi-studio/web test`              | **PASS (2/2)**    | Vitest `5.1.2` (`modules.test.ts`, 25ms)                                               |
| Formatting (entire repo)                         | `pnpm format:check`                                | **PASS (exit 0)** | `All matched files use Prettier code style!`                                           |
| Compose & workflow YAML                          | Python `yaml.safe_load`                            | **PASS**          | `docker-compose.yml`, `infrastructure.yml`, `security.yml` valid                       |
| Local Playwright E2E (previous run on `e6c85b3`) | Playwright `1.66.1`, Chromium `161`                | **PASS (1/1)**    | `16.3s` (`PW_EXIT=0`); superseded for Compose parity by live CI run `52914751092`      |

## 3. Passed vs Not-Run / Deferred Verification

- **PASSED on live Linux/Docker runners:** PostgreSQL 16 migrations & `trg_design_revisions_immutable` (`UPDATE` and `DELETE` rejected on `SEALED`), Redis 7 `NOAUTH` mandatory auth, Celery `5.7.0` + `kombu==5.7.0` + `redis==6.4.0` dispatch & completion, Chainguard MinIO S3 upload/download/SHA-256, `DELETE /projects/{id}` → `409` on sealed history, lowercase `x-content-sha256` header check, Docker-isolated `reference-worker` runtime `HostConfig` restrictions + `isolation_mode="docker"`, Trivy `fs` + 5 `image` scans, Playwright E2E against Compose stack.
- **NOT RUN (deferred to M2 / out of M1 scope):**
  - Running `cloud-worker` in Compose with sibling Docker container isolation (Compose runs `restricted_local`; Docker isolation is verified in CI Step 7 directly via `docker create`/`docker start`).
  - Running the full `self-hosted-agent` daemon end-to-end against Compose API (`ContainerManager.run_reference_container()` is unit-tested and reviewed, while CI Step 7 executes equivalent `docker create` flags directly).
  - Real EDA tool execution (Yosys, OpenROAD, Icarus, Verilator, SymbiYosys, KLayout, Magic) — planned for M2–M6.

## 4. Playwright Browser Screenshots

- **Live Docker Compose CI artifact:** `playwright-e2e-artifacts` (id `18309186457`, `1,038,452` bytes) on [Infrastructure CI run 52914751092](https://github.com/adwGlitch/vlsi-studio/actions/runs/52914751092).
- **Local repository evidence (`docs/engineering/screenshots/`, 11 files from local standalone verification):**
  - `01-login.png`, `02-dashboard.png`, `02b-dashboard-populated.png`, `03-project-revisions-monaco.png`, `04-project-jobs-logs.png`, `04b-artifact-inspect-modal.png`, `05-settings.png` _(captured prior to async org member/audit fetch completion)_, `06-synthesis-planned.png`, `07-mobile-dashboard.png`, `08-mobile-drawer.png`, `09-mobile-project.png` _(captured while `"Loading project workbench..."` was still fetching)_.
  - Tailwind v4 `@source "../../../../packages/ui/src";` fix resolved monorepo UI package styling across all views.
