# VLSI Studio — M1 Test Report

**Target Release:** `v0.1.0-m1` (Release Candidate — tag NOT created; PR #1 open & unmerged)  
**Verified Code Commit:** `cbab4953134b2dd12ff9ceaf3686ae269ece9b9e`  
**Test Date:** 2026-12-31

## 1. GitHub Actions Matrix — 8/8 PASS (`cbab4953134b2dd12ff9ceaf3686ae269ece9b9e`)

| Workflow          | Event          | Run ID & Link                                                                    | Conclusion | Verified Scope                                                                                                                                                                                                       |
| ----------------- | -------------- | -------------------------------------------------------------------------------- | ---------- | -------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- |
| Backend CI        | `push`         | [52924978701](https://github.com/adwGlitch/vlsi-studio/actions/runs/52924978701) | **PASS**   | Lockfile installs (`redis==6.4.0`), Chainguard MinIO, Alembic + PG 16 trigger, live Redis/MinIO SHA-256, Ruff, Pyright, `nonpg` (41 tests), **live PG 16 `postgres` (5 tests)**, `perf`                              |
| Backend CI        | `pull_request` | [52924982825](https://github.com/adwGlitch/vlsi-studio/actions/runs/52924982825) | **PASS**   | Same full backend + live PostgreSQL 16 concurrency suite on PR #1                                                                                                                                                    |
| Frontend CI       | `push`         | [52924978994](https://github.com/adwGlitch/vlsi-studio/actions/runs/52924978994) | **PASS**   | Frozen install, Prettier, ESLint, TypeScript typecheck, Vitest (**11/11**, incl. 9 auth-refresh tests), Next.js `15.5.31` standalone build                                                                           |
| Frontend CI       | `pull_request` | [52924982810](https://github.com/adwGlitch/vlsi-studio/actions/runs/52924982810) | **PASS**   | Same full frontend suite on PR #1                                                                                                                                                                                    |
| Infrastructure CI | `push`         | [52924978722](https://github.com/adwGlitch/vlsi-studio/actions/runs/52924978722) | **PASS**   | Compose 7-service stack + Redis `NOAUTH`, live Celery+Redis+PG+MinIO pipeline + `DELETE /projects` `409` + lowercase `x-content-sha256`, Docker-isolated `reference-worker`, Playwright E2E (artifact `18312144730`) |
| Infrastructure CI | `pull_request` | [52924982812](https://github.com/adwGlitch/vlsi-studio/actions/runs/52924982812) | **PASS**   | Same full Compose + isolation + Playwright suite on PR #1 (artifact `18313412899`)                                                                                                                                   |
| Security CI       | `push`         | [52924978709](https://github.com/adwGlitch/vlsi-studio/actions/runs/52924978709) | **PASS**   | `pnpm audit --audit-level=high`, `pip-audit --strict` (API & agent), Trivy `fs` (`vuln,secret,misconfig`), Trivy `image` scan across all 5 images (zero `.trivyignore`)                                              |
| Security CI       | `pull_request` | [52924982808](https://github.com/adwGlitch/vlsi-studio/actions/runs/52924982808) | **PASS**   | Same full security suite on PR #1                                                                                                                                                                                    |

## 2. Local Regression Results (Pre-Push on Hardening Changes)

| Suite / Check                                  | Command                                                                 | Result                   | Notes                                                                      |
| ---------------------------------------------- | ----------------------------------------------------------------------- | ------------------------ | -------------------------------------------------------------------------- |
| Backend, worker, agent, integration & security | `.venv\Scripts\python.exe -m pytest -v`                                 | **41 passed, 5 skipped** | 30.02s; 5 `@pytest.mark.postgres` skipped locally & **passed on PG 16 CI** |
| Ruff lint (entire repo)                        | `.venv\Scripts\ruff.exe check .`                                        | **PASS (exit 0)**        | Zero errors                                                                |
| Ruff format                                    | `.venv\Scripts\ruff.exe format --check apps workers core engines tests` | **PASS (89/89)**         | Clean after formatting 4 files                                             |
| Pyright                                        | `.venv\Scripts\pyright.exe`                                             | **PASS (exit 0)**        | `0 errors, 0 warnings, 0 informations`                                     |
| Python audits                                  | `pip-audit --strict` (`api` & `self-hosted-agent` lockfiles)            | **PASS (exit 0)**        | `No known vulnerabilities found`                                           |
| Node audit                                     | `pnpm audit --audit-level=high`                                         | **PASS (exit 0)**        | `No known vulnerabilities found`                                           |
| TypeScript monorepo check                      | `pnpm typecheck`                                                        | **PASS (exit 0)**        | `shared-types`, `ui`, `api-client`, `apps/web`                             |
| Frontend ESLint                                | `pnpm --filter @vlsi-studio/web lint`                                   | **PASS (exit 0)**        | `eslint . --max-warnings 0`                                                |
| Frontend Vitest                                | `pnpm --filter @vlsi-studio/web test`                                   | **PASS (11/11)**         | `modules.test.ts` (2), `api-client.test.ts` (9)                            |
| Next.js production build                       | `pnpm --filter @vlsi-studio/web build`                                  | **PASS (exit 0)**        | Compiled in 5.9s; 8 routes                                                 |
| Prettier format                                | `pnpm format:check`                                                     | **PASS (exit 0)**        | Clean across repo                                                          |

## 3. New Regression Suites Added for Codex PR #1 Findings

1. **`tests/integration/test_revision_upload_seal_race.py` (8 integration + 3 live PG 16 concurrency):**
   - Upload before seal included in manifest; seal before upload returns `409` with no blob.
   - Deterministic race during `put_bytes` returns `409 REVISION_IMMUTABLE` and deletes orphaned blob.
   - Concurrent distinct + duplicate uploads manifest integrity and orphan cleanup.
   - Failed commit & `uq_source_file_rev_path` `IntegrityError` vs unrelated FK `IntegrityError` (re-raised, blob deleted).
   - `delete_object` failure never masks `409`.
   - **Live PG 16 (`pg_locks` + `pg_blocking_pids`):** upload blocks on seal lock then returns `409` (blob deleted); seal blocks on upload lock then includes file; barrier-released concurrent distinct + duplicate uploads + seal invariant.
2. **`tests/integration/test_job_ownership.py` (9 integration + 1 live PG 16 concurrency):**
   - Celery claims first → worker returns `None`; worker claims first (`CLAIMED`/`RUNNING`) → Celery no-ops.
   - Celery refuses `SELF_HOSTED`-pinned job.
   - Repeated sequential & concurrent dispatch executes once with 1 artifact.
   - Concurrent two-worker claim yields strictly 1 winner.
   - Stale worker wakeup and **stale Celery `worker_id=None` ABA** wakeup cannot overwrite reclaimed job.
   - Legitimate retry after lease expiry completes with 1 artifact.
   - **Live PG 16:** concurrent `claim_next_job` vs `execute_reference_job_inline` yields strictly 1 owner and 1 artifact.
3. **`tests/integration/test_worker_queue_filtering.py` (7 integration + 1 live PG 16 `SKIP LOCKED`):**
   - 25 older `CLOUD` jobs ahead of `SELF_HOSTED` job (and symmetric 25 `SELF_HOSTED` ahead of `CLOUD`).
   - Unpinned (`None`, missing key, `""`) eligibility; cross-org isolation; `worker_id IS NOT NULL` skipped in SQL.
   - Invalid/non-string `target_worker_type` (`"GPU"`, `"   "`, `0`, `False`, `True`, `["CLOUD"]`, `{"a": 1}`) cannot starve.
   - Deterministic `queued_at ASC, id ASC` ordering; concurrent workers claim distinct jobs.
   - **Live PG 16:** concurrent two-session `SKIP LOCKED` + `LIMIT 1` claims 2 distinct `SELF_HOSTED` jobs behind 25 `CLOUD` jobs.
4. **`apps/web/src/test/api-client.test.ts` (9 Vitest tests):**
   - Expired access + valid refresh on `me()`; `AppShell` `Promise.all` bootstrap deduplicates to 1 `POST /auth/refresh`.
   - Expired refresh rejects cleanly; persistent `401` after `204` refresh throws after 1 retry (no loop).
   - Login/register/logout/`/auth/me/extra`/`/auth/login?next=/auth/me`/`/auth/refresh`/`//auth/login`/`/./auth/login`/`//auth/refresh` never recursively refresh.
   - Network rejection & sync throw in `fetchImpl` fail cleanly without sticking `refreshPromise`; path normalization; concurrent 3-way `401` deduplication; login/logout unchanged.

## 4. Notable Diagnostic Finding During Live PG 16 Validation

Initial `Backend CI` runs failed on `test_pg_seal_blocks_on_upload_lock_then_includes_file` because `_wait_for_pg_lock_waiter` checked `pg_stat_activity.query LIKE '%design_revisions%'`, which can show empty or stale statement text under `psycopg3` prepared/extended protocol. Inspection of `pg_locks` confirmed PID `145` (`seal_future`) genuinely held `RowShareLock` on `design_revisions` and waited on `transactionid` blocked by PID `143` (`upload_future`). Switching `_wait_for_pg_lock_waiter` to query `pg_locks` + `pg_blocking_pids` directly turned all 8/8 workflows green.
