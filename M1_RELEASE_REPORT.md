# VLSI Studio — M1 Release Report (`v0.1.0-m1` Release Candidate)

**Repository:** https://github.com/adwGlitch/vlsi-studio.git  
**PR #1 (`develop` → `main`):** https://github.com/adwGlitch/vlsi-studio/pull/1 (`open`, unmerged)  
**Date:** 2026-12-31  
**Verified Code Commit (`develop`):** `cbab4953134b2dd12ff9ceaf3686ae269ece9b9e` (**8/8 GitHub Actions runs `completed/success` — 4 `push` + 4 `pull_request`**)  
**Base (`main` / `origin/main`):** `517a2c612c117057c73cbdc6cbd992a43822d61b`  
**Release Tag (`v0.1.0-m1`):** **NOT CREATED** (awaiting explicit human merge and tag approval)  
**Release Status:** **`RELEASE READY — AWAITING HUMAN MERGE APPROVAL`**

> [!NOTE]
> The Markdown-only documentation commit updating this report, [M1_TEST_REPORT.md](M1_TEST_REPORT.md), [M1_SECURITY_REPORT.md](M1_SECURITY_REPORT.md), and [CHANGELOG.md](CHANGELOG.md) follows verified code commit `cbab4953134b2dd12ff9ceaf3686ae269ece9b9e`. No merge or tag has been performed.

## 1. Codex PR #1 Findings Resolved (`b72bd02` → `cbab495`)

| Severity | Finding                                                | Root Cause                                                                                                                                      | Technical Resolution                                                                                                                                                                                                                                                                                                                                    | Verification                                                                                                                                    |
| -------- | ------------------------------------------------------ | ----------------------------------------------------------------------------------------------------------------------------------------------- | ------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------------- | ----------------------------------------------------------------------------------------------------------------------------------------------- |
| **P1**   | Serialize file uploads with revision sealing           | `upload_revision_file` checked `OPEN` before async read/`put_bytes`, then inserted `SourceFile` without row locking                             | Consistent parent→child lock order (`projects` `FOR SHARE` → `design_revisions` `FOR UPDATE` + `populate_existing=True`) in `files.py` and `revisions.py`; snapshot released before I/O; rollback + orphan blob deletion on error; `409 DUPLICATE_FILE_PATH` scoped to `uq_source_file_rev_path`; `projects` `FOR UPDATE` in `delete_project`           | 8 integration tests + 3 live PostgreSQL 16 `pg_locks` concurrency tests in `tests/integration/test_revision_upload_seal_race.py` (**PASS**)     |
| **P2**   | Require single owner before executing claimed jobs     | Unpinned jobs were enqueued to Celery and claimable by self-hosted workers; `execute_reference_job_inline` ran even on `CLAIMED`/`RUNNING` jobs | Single atomic `_atomic_claim_job` (`UPDATE ... WHERE id=:id AND status='QUEUED' AND worker_id IS NULL` + `target_worker_type` + `SELF_HOSTED` org check); ABA-safe fencing tokens (`retry_count`, `claimed_at`) verified under `_lock_job` at `RUNNING` transition and final write-back; row locking in `cancel_job` & `recover_stale_jobs_and_workers` | 9 integration tests (incl. ABA `worker_id=None` retry) + 1 live PostgreSQL 16 race test in `tests/integration/test_job_ownership.py` (**PASS**) |
| **P2**   | Filter worker eligibility before limiting candidates   | `claim_next_job` fetched `.limit(20)` queued rows and filtered `target_worker_type` in Python, starving eligible jobs                           | Moved `worker_id IS NULL`, `_target_worker_type_clause`, and `SELF_HOSTED` org scope into SQL `WHERE` before `LIMIT` (selecting scalar `EdaJob.id` only); `ORDER BY queued_at ASC, id ASC`; `LIMIT 1` with `FOR UPDATE OF eda_jobs SKIP LOCKED` on PostgreSQL (`LIMIT 20` on SQLite)                                                                    | 8 integration tests (incl. 25 ineligible jobs ahead, invalid types, org isolation) + 1 live PostgreSQL 16 `SKIP LOCKED` test (**PASS**)         |
| **P2**   | Refresh expired sessions during bootstrap (`/auth/me`) | `VlsiApiClient.request` excluded all `/auth/*` paths, rejecting `AppShell` `Promise.all` on expired access cookie                               | Normalized path (collapsing `//` and dot-segments) and allowed refresh for non-`/auth/` paths plus exact `/auth/me`; excluded login/register/refresh/logout; wrapped `fetchImpl` in `Promise.resolve().then(...)` so sync throws cannot stick `refreshPromise`; row-locked `AuthSession` `FOR UPDATE` in `auth.py`                                      | 9 Vitest regression tests in `apps/web/src/test/api-client.test.ts` (**11/11 web tests PASS**)                                                  |

## 2. All 8 GitHub Actions Workflows (`cbab4953134b2dd12ff9ceaf3686ae269ece9b9e`)

| Workflow          | Event          | Run ID & Link                                                                    | Conclusion |
| ----------------- | -------------- | -------------------------------------------------------------------------------- | ---------- |
| Backend CI        | `push`         | [52924978701](https://github.com/adwGlitch/vlsi-studio/actions/runs/52924978701) | **PASS**   |
| Backend CI        | `pull_request` | [52924982825](https://github.com/adwGlitch/vlsi-studio/actions/runs/52924982825) | **PASS**   |
| Frontend CI       | `push`         | [52924978994](https://github.com/adwGlitch/vlsi-studio/actions/runs/52924978994) | **PASS**   |
| Frontend CI       | `pull_request` | [52924982810](https://github.com/adwGlitch/vlsi-studio/actions/runs/52924982810) | **PASS**   |
| Infrastructure CI | `push`         | [52924978722](https://github.com/adwGlitch/vlsi-studio/actions/runs/52924978722) | **PASS**   |
| Infrastructure CI | `pull_request` | [52924982812](https://github.com/adwGlitch/vlsi-studio/actions/runs/52924982812) | **PASS**   |
| Security CI       | `push`         | [52924978709](https://github.com/adwGlitch/vlsi-studio/actions/runs/52924978709) | **PASS**   |
| Security CI       | `pull_request` | [52924982808](https://github.com/adwGlitch/vlsi-studio/actions/runs/52924982808) | **PASS**   |

_Infrastructure CI Playwright screenshot artifacts:_ `push` id `18312144730` (`1,044,719` bytes), `pull_request` id `18313412899` (`1,090,579` bytes).

## 3. Earlier M1 Gates Verified

- Full 7-service Docker Compose stack (`postgres:16-alpine`, `redis:7.4-alpine` with mandatory `requirepass` + empty-password guard + `NOAUTH` test, distroless `chainguard/minio`, `minio-init`, FastAPI `api` with Alembic & `/health/ready`, Celery `cloud-worker` with `redis==6.4.0`/`kombu==5.7.0`, stripped Next.js `web`).
- PostgreSQL 16 `trg_design_revisions_immutable` rejects `UPDATE`/`DELETE` on `SEALED` rows; `DELETE /projects/{id}` returns `409`.
- Hardened Docker-isolated `reference-worker` (`User=10001:10001`, `NetworkMode=none`, `ReadonlyRootfs=true`, `CapDrop=["ALL"]`, `no-new-privileges`, `PidsLimit=64`, `Memory=MemorySwap=256 MiB`, `NanoCpus=500000000`).
- Trivy `fs` (`vuln,secret,misconfig`) + all 5 image scans (`api`, `worker`, `reference-task`, `self-hosted-agent`, `web`) with zero `.trivyignore` suppression and verified immutable `@sha256:` digests.

## 4. Independent Review Notes & Remaining Known Limitations

An independent security & architecture review (`Agent 5`) raised `REQUEST_CHANGES` on the initial patch, flagging H1 (AB-BA deadlock vs `delete_project`), H2 (catch-all `IntegrityError`), M1 (`S3StorageBackend.delete_object` silent failures), M3 (`SELF_HOSTED` org check in `_atomic_claim_job`), M4 (`cancel_job` / `recover_stale_jobs_and_workers` locking), M5 (scalar capture before commit), LOW #1 (`//auth/*` normalization), `auth.py` refresh row lock, and test flakiness risks — **all fixed and verified in `cbab495`**.

Remaining explicitly deferred items (non-blocking M2 / pre-production backlog; not claimed implemented in M1):

- No real EDA execution engines yet (Yosys, OpenROAD, Icarus, Verilator, SymbiYosys, KLayout, Magic, SKY130 are planned M2–M6 boundaries); no hardware or fabrication claims.
- Self-hosted worker HTTP endpoints (`apps/api/app/routes/workers.py`) lack a claim fencing token for `W1 → retry → W1` HTTP-level ABA races (inline/Celery path is fenced).
- `refresh()` now locks `AuthSession` `FOR UPDATE`, but does not yet implement full replay-family revocation or avoid clearing a concurrent winner's cookie.
- Pre-commit WebSocket emission inside `append_job_event` (post-commit outbox deferred to M2).
- `upload_revision_file` performs sync storage/DB lock wait inside `async def` (threadpool offloading deferred to M2).
- `fetchFileContent` and `fetchArtifactContent` in `packages/api-client` bypass `request()` auto-refresh; `logout()` vs in-flight refresh race not yet guarded by generation counter.
- Compose `cloud-worker` runs `restricted_local` (Docker isolation verified separately in CI Step 7); `explicit target_worker_type="CLOUD"` dispatch is not yet wired to Celery.
- `validate_production_safety()` extensions (`staging`, `s3_use_ssl=False`, `s3_access_key="minioadmin"`, `localhost` CORS/hosts, Redis dev password, `restricted_local`), `/metrics` auth, prod OpenAPI gating, moving `pip_audit`/`pip_api` to dev lock, pinning remaining `@v4` GitHub Action tags, and `corepack@latest` in `web.Dockerfile` build stages.
- Automated Codex review receipt on PR #1 currently reflects prior commit `b72bd02`; owner may trigger `@codex review` on `cbab495` / final HEAD if desired.

## 5. Commit Progression (`b72bd02` → `cbab495`)

- `57b95d9` → `ef5f9e0`: all 4 Codex findings + Agent 5 review fixes + 26 new regression tests + live PG 16 CI step
- `464afd6` → `5740478`: separate `nonpg`/`postgres`/`perf` pytest runs + failure summary annotations
- `16fbd39` → `2f93999`: `pg_stat_activity` diagnostic snapshot
- `1f6f3e0` → `8f54a04`: full `pg_locks` / `pg_blocking_pids` diagnostic
- `f50a762` → `beaeb81`: `RUF005` style fix
- `c602018` → `cbab495`: query `pg_locks` + `pg_blocking_pids` directly in `_wait_for_pg_lock_waiter` (**8/8 CI green**)
