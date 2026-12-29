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
  8. `POST /api/v1/workers/jobs/{id}/status` — transitions job to `SUCCESS` or `FAILED`.

## Crash Recovery & Timeouts

- `recover_stale_jobs_and_workers` marks workers `OFFLINE` when heartbeat exceeds `VLSI_WORKER_HEARTBEAT_TIMEOUT_SECONDS`.
- Jobs in `CLAIMED`/`RUNNING` exceeding `timeout_seconds` transition to `TIMEOUT`.
- Jobs with expired leases transition to `QUEUED` (`retry_count += 1`) when `retry_count < max_retries`, otherwise `FAILED` (`error_code=WORKER_LOST`).
