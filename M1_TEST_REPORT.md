# VLSI Studio — M1 Test Report

**Target Release:** `v0.1.0-m1` (Release Candidate — tag deferred pending live infra/CI verification)  
**Test Date:** 2026-12-29  
**Host Environment:** Windows 11/10 (PowerShell 5.1), Node `v26.13.0`, pnpm `10.33.0`, Python `3.11.9` (`.venv`)

## Summary Matrix

| Suite / Check | Tool | Result | Details |
| --- | --- | --- | --- |
| Backend, worker, agent, integration & security | `pytest -v` | **PASS (15/15)** | 15.05s on isolated SQLite, SHA-256-sharded local storage, memory event bus. Includes Alembic `upgrade head → downgrade base → upgrade head` from zero. |
| API latency baseline | `pytest tests/performance/test_api_baseline.py` | **PASS (1/1)** | Health endpoint average latency `< 100 ms` across 25 sequential calls. |
| Python lint & formatting | `ruff check` / `ruff format` | **PASS (exit 0)** | Zero errors across `apps`, `workers`, `core`, `engines`, `tests`. |
| Python static typing | `pyright` | **PASS (exit 0)** | `0 errors, 0 warnings, 0 informations` against `.venv`. |
| TypeScript monorepo check | `pnpm typecheck` | **PASS (exit 0)** | Clean across `shared-types`, `ui`, `api-client`, `apps/web` (post Zod `4.6.7` upgrade). |
| Frontend ESLint | `pnpm --filter @vlsi-studio/web lint` | **PASS (exit 0)** | `eslint . --max-warnings 0` (ESLint `9.39.5` + `eslint-config-next@15.5.31`). |
| Frontend unit tests | `vitest run` (`v5.1.2`) | **PASS (2/2)** | Verifies all 12 nav modules, 9 planned boundaries, and Zod RBAC/job schemas. |
| Next.js production build | `next build` (`15.5.31`) | **PASS (exit 0)** | Compiled in 5.3s; 8 routes generated; Tailwind v4 `@source` fix verified. |
| Full E2E browser suite | Playwright (`1.66.1`, Chromium 161) | **PASS (1/1, 9.7s)** | Exit 0 (`PW_EXIT=0`). Covers redirect → register → `localStorage` check → logout → login → dashboard → project create → revision create → RTL file upload → seal (`SEALED` + SHA-256) → submit `REFERENCE` job → live logs (`[QUEUED]`, `[STARTED]`, `[COMPLETED]`) → artifact download + SHA-256 & JSON verification → settings (`HTTP-only Cookie`, `SKY130`) → `/synthesis` honesty check → second user cross-tenant `403` API & UI rejection. |
| Compose & workflow YAML validation | Python `yaml.safe_load` | **PASS** | All 7 Compose services, Dockerfile paths, mounted init scripts, and 4 GitHub Actions YAML files parsed cleanly. |
| Live Docker Compose / PostgreSQL 16 / Redis 7 / MinIO | Docker Engine | **NOT RUN (Blocked)** | Docker, PostgreSQL, Redis, and MinIO are not installed on this Windows host. |
| Live PostgreSQL `trg_design_revisions_immutable` trigger | PostgreSQL 16 | **NOT RUN (Blocked)** | Tested ORM-level immutability guard locally; SQL trigger requires live PostgreSQL runner / CI. |
| Isolated Docker container reference execution | Docker Engine | **NOT RUN (Blocked)** | Reference task executed locally under explicit `isolation_mode="restricted_local"`. Container isolation flags are implemented and code-reviewed only. |
| GitHub Actions CI workflows | GitHub Actions | **PENDING** | Verified locally via static YAML parse; remote workflow execution follows push to `develop`/`main`. |

## Captured Playwright Screenshots

All 6 real headless Chromium screenshots were captured from the live Next.js `15.5.31` + FastAPI server pair and visually inspected:

- `docs/engineering/screenshots/01-login.png` — Login view with HTTP-only cookie notice
- `docs/engineering/screenshots/02-dashboard.png` — Dark IDE dashboard with KPI tiles, 7-state job summary, empty states, `LIVE STREAM` indicator, and 12-item sidebar
- `docs/engineering/screenshots/03-project-revisions-monaco.png` — Sealed revision `#1 rev-001-baseline` with SHA-256 manifest hash and syntax-highlighted SystemVerilog in read-only Monaco Editor
- `docs/engineering/screenshots/04-project-jobs-logs.png` — Reference job `SUCCESS`, structured event log stream (`#01`–`#09`), and downloadable `reference-report.json` artifact
- `docs/engineering/screenshots/05-settings.png` — Account & Session (`HTTP-ONLY COOKIE`), Control Plane Health (`OK`/`READY`), Organization RBAC, Worker provisioning, `SkyWater SKY130 HD`, and live Audit Log
- `docs/engineering/screenshots/06-synthesis-planned.png` — Honest M2–M3 planned workbench view showing Yosys (`ISC`) adapter metadata

## Visual Bug Found & Fixed via Screenshot Inspection
Initial screenshots revealed `@vlsi-studio/ui` utility classes were unstyled because Tailwind CSS v4 did not scan outside `apps/web`. Adding `@source "../../../../packages/ui/src";` in `apps/web/src/app/globals.css` resolved button fills, status pills, and badge colors completely.
