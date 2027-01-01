# Worker Execution Architecture (Hybrid Cloud + Self-Hosted)

## Design Goals

- Never execute untrusted user-supplied shell commands.
- Never require public inbound ports on institutional or customer compute machines.
- Keep private/NDA PDK data strictly local to authorized self-hosted execution nodes.
- Guarantee deterministic inputs (sealed revision SHA-256 manifest) and verified outputs (artifact SHA-256 checksum).

## Two Execution Modes

### 1. Cloud Reference Worker (`workers/cloud-worker` + `workers/reference-worker`)

- Consumes `vlsi.jobs.execute_reference` Celery tasks over Redis.
- Validates job revision sealing and allowlisted task name (`manifest_digest`).
- Executes inside an isolated disposable workspace (or hardened Docker container).
- Streams structured events and uploads `reference-report.json` with SHA-256 verification.

### 2. Self-Hosted Worker Agent (`workers/self-hosted-agent`)

- Provisioned by an organization `ADMIN`/`OWNER` via `POST /api/v1/workers/provision`, which returns a one-time `wk_...` token (stored only as a SHA-256 hash in `workers.api_key_hash`).
- Outbound-only HTTPS/HTTP lifecycle:
  1. `POST /api/v1/workers/register` — reports CPU, RAM, disk, platform, `inbound_ports_opened: false`, detected EDA tools, and locally available PDKs.
  2. `POST /api/v1/workers/heartbeat` — periodic health & resource telemetry.
  3. `POST /api/v1/workers/jobs/claim` — atomically claims the oldest eligible `QUEUED` job scoped to the worker's organization (`204 No Content` when idle).
  4. `GET /api/v1/workers/jobs/{id}/files/{file_id}` — fetches immutable revision inputs verified against SHA-256.
  5. Executes predefined `manifest_digest` task inside a hardened container (`network_mode=none`, `read_only=True`, `cap_drop=["ALL"]`, `no-new-privileges`, `pids_limit=64`, `mem_limit=256m`, `nano_cpus=500_000_000`) or explicit `restricted_local` dev mode.
  6. `POST /api/v1/workers/jobs/{id}/events` — appends sanitized logs.
  7. `POST /api/v1/workers/jobs/{id}/artifacts` — uploads output artifact.
  8. `POST /api/v1/workers/jobs/{id}/status` — transitions job to `RUNNING`, `SUCCESS`, or `FAILED` only (workers cannot forge `QUEUED`, `CANCELLED`, or `TIMEOUT`).

## Single-Owner Claiming & Queue Filtering

- Both `claim_next_job` and `execute_reference_job_inline` share `_atomic_claim_job`, issuing a conditional SQL `UPDATE eda_jobs ... WHERE id=:id AND status='QUEUED' AND worker_id IS NULL` with worker-type eligibility and `SELF_HOSTED` org scoping.
- `claim_next_job` filters `status`, `worker_id IS NULL`, `target_worker_type`, and `SELF_HOSTED` `organization_id` directly in SQL before `LIMIT` (`LIMIT 1` with `FOR UPDATE OF eda_jobs SKIP LOCKED` on PostgreSQL; `LIMIT 20` on SQLite), ordered deterministically by `queued_at ASC, id ASC`.
- `execute_reference_job_inline` carries ABA-safe fencing tokens `(worker_id, retry_count, claimed_at)` checked under `FOR UPDATE` before transitioning to `RUNNING` and before appending logs, storing artifacts, or writing terminal status.

## Crash Recovery, Automatic Scheduling & Timeouts

- **Tenant-scoped manual recovery (`POST /api/v1/workers/recover`):** Restricted to the caller's `OWNER`/`ADMIN` organizations (`?organization_id=` validated against `admin_org_ids`, rejecting unauthorized/unknown org IDs with `403`). Passes `include_global_workers=False` so tenant admins can never mark platform/cloud workers offline or touch another org's jobs. Emits one `worker.recover` audit log per affected organization and re-enqueues requeued unpinned/`CLOUD` jobs to Celery after `db.commit()`.
- **Automatic scheduled recovery (`celery-beat` → `vlsi.jobs.recover_stale`):**
  - Runs as a dedicated least-privilege `celery-beat` service in `docker-compose.yml` (Redis broker/env only, no DB/S3 credentials; writable `--schedule=/tmp/celerybeat-schedule`).
  - Default interval: `VLSI_RECOVERY_INTERVAL_SECONDS=30` (min `5`); task expiry `max(interval - 1, 5)s` prevents tick pile-up.
  - Distributed Redis lock: `vlsi:recovery:lock` (`NX EX`, default TTL `VLSI_RECOVERY_LOCK_TTL_SECONDS=25`, min `5`), released strictly via owner-checked Lua script.
  - **Transaction isolation:** Transaction 1 runs global `recover_stale_jobs_and_workers(organization_ids=None, include_global_workers=True)` and commits immediately (releasing PG `FOR UPDATE` row locks before any S3 I/O), then re-enqueues requeued unpinned/`CLOUD` jobs (`SELF_HOSTED` jobs stay `QUEUED` for polling agents). Transaction 2 runs `replay_pending_storage_cleanups` under its own Redis lock (`vlsi:storage_cleanup:lock`, TTL `120s`).
  - **Observability:** Writes heartbeat JSON to `vlsi:recovery:last_run` (TTL `max(interval * 6, 86400)s`) only while still holding the lock; exposed via `GET /api/v1/health/recovery` (`ok` / `stale` / `unknown` / `unavailable` / `local_eager_mode`) and Prometheus gauge `vlsi_recovery_last_run_timestamp_seconds`.
- **Timeout & retry semantics:**
  - Workers exceeding `VLSI_WORKER_HEARTBEAT_TIMEOUT_SECONDS` (default `90s`) are marked `OFFLINE`.
  - Jobs in `CLAIMED`/`RUNNING` exceeding `timeout_seconds` transition to `TIMEOUT`.
  - Jobs with expired leases (`VLSI_JOB_LEASE_SECONDS=120s`) transition back to `QUEUED` (`retry_count += 1`, resetting `claimed_at` and `started_at` so retry gets a fresh timeout) when `retry_count < max_retries`, otherwise `FAILED` (`error_code=WORKER_LOST`).
