# ADR-003: Asynchronous Job Execution & Lifecycle State Machine

- **Status:** Accepted
- **Date:** 2026-12-29

## Decision

All compute tasks run asynchronously outside HTTP request threads via an explicit persisted state machine (`QUEUED → CLAIMED → RUNNING → SUCCESS | FAILED | CANCELLED | TIMEOUT`) backed by Redis/Celery for cloud workers and outbound polling for self-hosted agents.

- Every transition is validated by `app.services.state_machine.validate_job_transition`; terminal states accept zero outgoing transitions.
- Jobs accept an optional `(project_id, idempotency_key)` to prevent duplicate submission.
- Leases expire automatically; crashed workers are marked `OFFLINE` and retryable jobs return to `QUEUED` up to `max_retries`.
- Arbitrary shell commands are forbidden; M1 executes only allowlisted `REFERENCE` (`manifest_digest`) tasks.

## Consequences

- Predictable recovery from worker crashes and network partitions.
- Auditable ordered `job_events` stream supporting real-time WebSocket replay.
